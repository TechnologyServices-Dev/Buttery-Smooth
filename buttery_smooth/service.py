# SPDX-License-Identifier: GPL-3.0-or-later
"""The service's event loop (spec §4.2, §4.7, §4.11).

Single-threaded and event-driven: one epoll selector watches every mouse,
each mouse's emission timer (a timerfd that is armed only while scroll mode
is on), the udev hotplug monitor and a signal wake-up socket. When the mouse
is still, nothing wakes the process.
"""

from __future__ import annotations

import logging
import os
import selectors
import signal
import socket
import sys
import time
from dataclasses import replace
from pathlib import Path

from . import vdev
from .codes import (
    EV_KEY, EV_REL, EV_SYN, REL_HWHEEL, REL_HWHEEL_HI_RES, REL_WHEEL, REL_WHEEL_HI_RES,
    WHEEL_CODES,
)
from .config import Config, ConfigError, load
from .devices import HotplugMonitor, MouseInfo, matches, scan
from .engine import Engine
from .state import Change

log = logging.getLogger("buttery_smooth")

VELOCITY_LOG_HZ = 10  # dry run or -v: how often to log velocity while scrolling
_SENT_INDEX = {REL_WHEEL_HI_RES: 0, REL_WHEEL: 1, REL_HWHEEL_HI_RES: 2, REL_HWHEEL: 3}


def event_name(etype: int, code: int) -> str:
    from evdev import ecodes
    names = ecodes.bytype.get(etype, {}).get(code, f"{etype}:{code}")
    return names[0] if isinstance(names, (list, tuple)) else names


class Mouse:
    """One real mouse: its device, engine, emission timer and virtual twin."""

    def __init__(self, info: MouseInfo, cfg: Config, grab: bool):
        from evdev import InputDevice
        self.info = info
        self.device = InputDevice(info.devnode)
        self.uinput = None
        self.grabbed = False
        self.waiting_logged = False
        try:
            if grab:
                # Create the twin before grabbing: if this fails, nothing is grabbed.
                self.uinput = vdev.create_virtual(self.device)
                # UInput keeps a reader open on its own device; we never read it.
                if self.uinput.device is not None:
                    self.uinput.device.close()
                    self.uinput.device = None
            self.timer = os.timerfd_create(time.CLOCK_MONOTONIC,
                                           flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)
        except BaseException:
            if self.uinput is not None:
                self.uinput.close()
            self.device.close()
            raise
        self.engine = Engine(cfg)
        self.timer_armed = False
        # Velocity log accumulators.
        self.ticks = 0
        self.sent = [0, 0, 0, 0]  # wheel hi-res, wheel notches, hwheel hi-res, hwheel notches

    def arm_timer(self, rate_hz: int) -> None:
        period = 1.0 / rate_hz
        os.timerfd_settime(self.timer, initial=period, interval=period)
        self.timer_armed = True
        self.ticks = 0
        self.sent = [0, 0, 0, 0]

    def disarm_timer(self) -> None:
        os.timerfd_settime(self.timer, initial=0, interval=0)
        self.timer_armed = False

    def try_grab(self) -> bool:
        """Grab once no button is held, so GNOME never sees a press without its release."""
        if self.device.active_keys():
            return False
        # Events already queued were seen by GNOME too; don't forward them twice.
        while vdev.read_events(self.device.fd):
            pass
        self.device.grab()
        self.grabbed = True
        return True

    def write(self, events: list) -> None:
        if self.uinput is not None and self.grabbed:
            vdev.write_events(self.uinput.fd, events)

    def _ungrab(self) -> None:
        if self.grabbed:
            self.grabbed = False
            self.device.ungrab()

    def _destroy_virtual(self) -> None:
        if self.uinput is not None:
            ui, self.uinput = self.uinput, None
            ui.close()

    def close(self) -> None:
        # Order matters: give the real mouse back to GNOME first, then remove the twin.
        steps = (lambda: self.engine.stop("mouse released"), self._ungrab, self._destroy_virtual,
                 lambda: os.close(self.timer), self.device.close)
        for step in steps:
            try:
                step()
            except Exception as e:  # keep releasing the rest
                if not (isinstance(e, OSError) and vdev.is_gone(e)):
                    log.warning("%s: cleanup step failed: %s", self.info.devnode, e)


class Service:
    def __init__(self, cfg: Config, config_path: Path | None, device_override: str | None,
                 dry_run: bool, timeout: float | None, passthrough: bool = False,
                 verbose: int = 0):
        self.cfg = cfg
        self.config_path = config_path
        self.device_override = device_override
        self.dry_run = dry_run
        self.passthrough = passthrough and not dry_run
        self.timeout = timeout
        self.mice: dict[str, Mouse] = {}
        self.sel = selectors.DefaultSelector()
        self.quit = False
        self.show_velocity = dry_run or verbose >= 1   # ~10 lines/s while scrolling
        self.trace = verbose >= 2                      # every input event

    # ---- device selection -------------------------------------------------

    @property
    def selectors_list(self) -> list[str]:
        return [self.device_override] if self.device_override else list(self.cfg.devices)

    def _wanted(self, info: MouseInfo) -> bool:
        return info.skip_reason is None and matches(self.selectors_list, info)

    def _engine_cfg(self) -> Config:
        # --passthrough: the feature is off, so the engine forwards everything untouched.
        return replace(self.cfg, enabled=False) if self.passthrough else self.cfg

    def _add_mouse(self, info: MouseInfo) -> None:
        if info.devnode in self.mice:
            return
        mouse = Mouse(info, self._engine_cfg(), grab=not self.dry_run)
        self.mice[info.devnode] = mouse
        self.sel.register(mouse.device.fd, selectors.EVENT_READ, lambda m=mouse: self._on_mouse(m))
        self.sel.register(mouse.timer, selectors.EVENT_READ, lambda m=mouse: self._on_timer(m))
        if self.dry_run:
            log.info("watching %s (dry run: not grabbed)", info.describe())
        else:
            self._try_grab(mouse)

    def _try_grab(self, mouse: Mouse) -> None:
        if mouse.try_grab():
            if self.passthrough:
                mode = "passthrough: forwarding everything"
            elif not self.cfg.enabled:
                mode = "autoscroll disabled in config: forwarding everything"
            else:
                mode = f"autoscroll: {self.cfg.activation}, {self.cfg.rate_hz} Hz"
            log.info("grabbed %s -> virtual %r (%s)", mouse.info.describe(),
                     vdev.virtual_name(mouse.info.name), mode)
        elif not mouse.waiting_logged:
            mouse.waiting_logged = True
            log.info("%s: a button is held; will grab once all buttons are released",
                     mouse.info.devnode)

    def _remove_mouse(self, devnode: str, why: str) -> None:
        mouse = self.mice.pop(devnode, None)
        if mouse is None:
            return
        for fd in (mouse.device.fd, mouse.timer):
            try:
                self.sel.unregister(fd)
            except (KeyError, ValueError):
                pass
        mouse.close()
        self._report_changes(mouse)
        log.info("released %s (%s)", mouse.info.describe(), why)

    def _sync_devices(self, context) -> None:
        wanted = {i.devnode: i for i in scan(context) if self._wanted(i)}
        for devnode in list(self.mice):
            if devnode not in wanted:
                self._remove_mouse(devnode, "no longer selected")
        for info in wanted.values():
            self._add_mouse(info)

    # ---- event handlers ---------------------------------------------------

    def _on_mouse(self, mouse: Mouse) -> None:
        try:
            events = vdev.read_events(mouse.device.fd)
            if not self.dry_run and not mouse.grabbed:
                # Not grabbed yet: GNOME got these events directly. Retry the grab.
                self._try_grab(mouse)
                return
            self._log_input(mouse, events)
            out = mouse.engine.process(events)
            mouse.write(out)  # dry run: computed but never written
        except OSError as e:
            if vdev.is_gone(e):
                self._remove_mouse(mouse.info.devnode, "unplugged")
                return
            raise
        self._report_changes(mouse)

    def _on_timer(self, mouse: Mouse) -> None:
        try:
            expirations = int.from_bytes(os.read(mouse.timer, 8), sys.byteorder)
        except BlockingIOError:
            return
        out = mouse.engine.tick(expirations)
        try:
            mouse.write(out)
        except OSError as e:
            if vdev.is_gone(e):
                self._remove_mouse(mouse.info.devnode, "virtual device gone")
                return
            raise
        if not self.show_velocity:
            return
        for etype, code, value in out:
            if etype == EV_REL:
                mouse.sent[_SENT_INDEX[code]] += value
        mouse.ticks += 1
        if mouse.ticks % max(1, self.cfg.rate_hz // VELOCITY_LOG_HZ) == 0:
            self._log_velocity(mouse)

    def _report_changes(self, mouse: Mouse) -> None:
        engine = mouse.engine
        for change, reason in engine.changes:
            if change is Change.STARTED:
                log.info("scroll mode ON  (%s) %s", self.cfg.activation, mouse.info.devnode)
            else:
                log.info("scroll mode OFF %s: %s", mouse.info.devnode, reason)
        engine.changes.clear()
        if engine.active and not mouse.timer_armed:
            mouse.arm_timer(self.cfg.rate_hz)
        elif not engine.active and mouse.timer_armed:
            mouse.disarm_timer()

    # ---- logging ----------------------------------------------------------

    def _log_input(self, mouse: Mouse, events) -> None:
        if not (self.dry_run or self.trace):
            return  # hot path: nothing to log
        for etype, code, value in events:
            if etype == EV_SYN:
                continue
            if self.dry_run and (etype == EV_KEY or (etype == EV_REL and code in WHEEL_CODES)):
                log.info("input %s %s=%d", mouse.info.devnode, event_name(etype, code), value)
            elif self.trace:
                log.debug("input %s %s=%d", mouse.info.devnode, event_name(etype, code), value)

    def _log_velocity(self, mouse: Mouse) -> None:
        e = mouse.engine
        hwheel_v, wheel_v = e.velocities()
        wh, wn, hh, hn = mouse.sent
        log.info("scroll offset=(%+5.0f,%+5.0f)  v(wheel,hwheel)=(%+6.1f,%+6.1f) notches/s  "
                 "%s(wheel,hwheel): hi-res=(%+d,%+d) notches=(%+d,%+d)",
                 e.offset_x, e.offset_y, wheel_v, hwheel_v,
                 "would send" if self.dry_run else "sent", wh, hh, wn, hn)
        mouse.sent = [0, 0, 0, 0]

    # ---- reload and signals -----------------------------------------------

    def _reload(self, context) -> None:
        if self.config_path is None:
            log.info("SIGHUP: no config file in use; keeping built-in defaults")
            return
        try:
            cfg, warnings = load(self.config_path)
        except ConfigError as e:
            log.error("SIGHUP: %s: %s; keeping the previous config", self.config_path, e)
            return
        for w in warnings:
            log.warning("config: %s", w)
        self.cfg = cfg
        for mouse in self.mice.values():
            mouse.engine.set_config(self._engine_cfg())
            self._report_changes(mouse)
        self._sync_devices(context)
        log.info("SIGHUP: reloaded %s", self.config_path)

    # ---- main loop --------------------------------------------------------

    def run(self) -> int:
        import pyudev
        context = pyudev.Context()

        wake_r, wake_w = socket.socketpair()
        wake_r.setblocking(False)
        wake_w.setblocking(False)
        pending: list[int] = []
        old_handlers = {}
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            old_handlers[signum] = signal.signal(signum, lambda s, _f: pending.append(s))
        old_wakeup = signal.set_wakeup_fd(wake_w.fileno(), warn_on_full_buffer=False)

        def on_wake() -> None:
            try:
                while wake_r.recv(64):
                    pass
            except BlockingIOError:
                pass

        try:
            self.sel.register(wake_r, selectors.EVENT_READ, on_wake)
            monitor = HotplugMonitor(context)
            self.sel.register(monitor.fileno(), selectors.EVENT_READ,
                              lambda: self._on_hotplug(monitor))
            self._sync_devices(context)
            if not self.mice:
                log.error("no matching mouse found; see --list-devices")
                return 1

            deadline = None if self.timeout is None else time.monotonic() + self.timeout
            log.info("running; press Ctrl+C to stop%s",
                     f" (auto-exit in {self.timeout:g} s)" if deadline else "")
            while not self.quit:
                wait = None if deadline is None else max(0.0, deadline - time.monotonic())
                for key, _mask in self.sel.select(wait):
                    key.data()
                while pending:
                    signum = pending.pop(0)
                    if signum == signal.SIGHUP:
                        self._reload(context)
                    else:
                        log.info("%s: shutting down", signal.Signals(signum).name)
                        self.quit = True
                if deadline is not None and time.monotonic() >= deadline:
                    log.info("--timeout reached: shutting down")
                    self.quit = True
            return 0
        finally:
            for devnode in list(self.mice):
                self._remove_mouse(devnode, "shutdown")
            signal.set_wakeup_fd(old_wakeup)
            for signum, handler in old_handlers.items():
                signal.signal(signum, handler)
            self.sel.close()
            wake_r.close()
            wake_w.close()

    def _on_hotplug(self, monitor: HotplugMonitor) -> None:
        for action, devnode, info in monitor.drain():
            if action == "remove":
                self._remove_mouse(devnode, "unplugged")
            elif info is not None and self._wanted(info):
                log.info("hotplug: %s", info.describe())
                self._add_mouse(info)
