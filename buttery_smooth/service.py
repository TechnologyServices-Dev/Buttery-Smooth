# SPDX-License-Identifier: GPL-3.0-or-later
"""The service's event loop (spec §4.2, §4.7, §4.11).

Single-threaded and event-driven: one epoll selector watches every mouse,
the output socket and its connections, two timerfds (the wheel-fallback
emission timer and the one-shot velocity-send timer, each armed only when
needed), the udev hotplug monitor and a signal wake-up socket. When the
mouse is still, nothing wakes the process.

There is one scroll mode for the whole system (spec §4.4). When it starts,
the output is chosen: the GNOME Shell extension if one is connected for
the allowed user, else the wheel fallback through the owner mouse's twin.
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
from .output import (
    Client, OutputServer, VelocityThrottle, parse_end, start_line, stop_line, velocity_line,
)
from .state import Change

log = logging.getLogger("buttery_smooth")

VELOCITY_LOG_HZ = 10  # dry run or -v: how often to log velocity while scrolling
_SENT_INDEX = {REL_WHEEL_HI_RES: 0, REL_WHEEL: 1, REL_HWHEEL_HI_RES: 2, REL_HWHEEL: 3}

EXTENSION = "extension"
WHEEL = "wheel"


def event_name(etype: int, code: int) -> str:
    from evdev import ecodes
    names = ecodes.bytype.get(etype, {}).get(code, f"{etype}:{code}")
    return names[0] if isinstance(names, (list, tuple)) else names


def new_timer() -> int:
    return os.timerfd_create(time.CLOCK_MONOTONIC, flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)


def read_timer(fd: int) -> int:
    try:
        return int.from_bytes(os.read(fd, 8), sys.byteorder)
    except BlockingIOError:
        return 0


def output_uid() -> int:
    """The user whose extension may receive output. Phase 1 runs under sudo,
    so that's the user who ran sudo (spec §4.7.1)."""
    sudo_uid = os.environ.get("SUDO_UID", "")
    return int(sudo_uid) if sudo_uid.isdigit() else os.getuid()


class Mouse:
    """One real mouse: its device and its virtual twin."""

    def __init__(self, info: MouseInfo, grab: bool):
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
        except BaseException:
            self.device.close()
            raise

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
        if events and self.uinput is not None and self.grabbed:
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
        for step in (self._ungrab, self._destroy_virtual, self.device.close):
            try:
                step()
            except Exception as e:  # keep releasing the rest
                if not (isinstance(e, OSError) and vdev.is_gone(e)):
                    log.warning("%s: cleanup step failed: %s", self.info.devnode, e)


class Service:
    def __init__(self, cfg: Config, config_path: Path | None, device_override: str | None,
                 dry_run: bool, timeout: float | None, passthrough: bool = False,
                 verbose: int = 0, wheel_only: bool = False):
        self.cfg = cfg
        self.config_path = config_path
        self.device_override = device_override
        self.dry_run = dry_run
        self.passthrough = passthrough and not dry_run
        self.wheel_only = wheel_only
        self.timeout = timeout
        self.mice: dict[str, Mouse] = {}
        self.sel = selectors.DefaultSelector()
        self.quit = False
        self.show_velocity = dry_run or verbose >= 1   # ~10 lines/s while scrolling
        self.trace = verbose >= 2                      # every input event

        self.engine = Engine(self._engine_cfg())
        self.server: OutputServer | None = None
        self.mode: str | None = None          # output of the current scroll mode
        self.out_client: Client | None = None
        self.throttle = VelocityThrottle(1.0 / cfg.rate_hz)
        self.wheel_timer = -1
        self.push_timer = -1
        self.push_armed = False
        # Velocity log state.
        self.ticks = 0
        self.sent = [0, 0, 0, 0]  # wheel hi-res, wheel notches, hwheel hi-res, hwheel notches
        self.last_vlog = 0.0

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
        mouse = Mouse(info, grab=not self.dry_run)
        self.mice[info.devnode] = mouse
        self.sel.register(mouse.device.fd, selectors.EVENT_READ, lambda m=mouse: self._on_mouse(m))
        if self.dry_run:
            log.info("watching %s (dry run: not grabbed)", info.describe())
        else:
            self._try_grab(mouse)

    def _mode_text(self) -> str:
        if self.passthrough:
            return "passthrough: forwarding everything"
        if not self.cfg.enabled:
            return "autoscroll disabled in config: forwarding everything"
        out = (f"wheel {self.cfg.rate_hz} Hz" if self.server is None
               else f"extension if connected, else wheel {self.cfg.rate_hz} Hz")
        return f"autoscroll: {self.cfg.activation}, output: {out}"

    def _try_grab(self, mouse: Mouse) -> None:
        if mouse.try_grab():
            log.info("grabbed %s -> virtual %r (%s)", mouse.info.describe(),
                     vdev.virtual_name(mouse.info.name), self._mode_text())
        elif not mouse.waiting_logged:
            mouse.waiting_logged = True
            log.info("%s: a button is held; will grab once all buttons are released",
                     mouse.info.devnode)

    def _remove_mouse(self, devnode: str, why: str) -> None:
        mouse = self.mice.pop(devnode, None)
        if mouse is None:
            return
        try:
            self.sel.unregister(mouse.device.fd)
        except (KeyError, ValueError):
            pass
        # Ends scroll mode only if this mouse started it.
        self.engine.remove_source(devnode, f"{devnode} {why}")
        self._report_changes()
        mouse.close()
        log.info("released %s (%s)", mouse.info.describe(), why)

    def _sync_devices(self, context) -> None:
        wanted = {i.devnode: i for i in scan(context) if self._wanted(i)}
        for devnode in list(self.mice):
            if devnode not in wanted:
                self._remove_mouse(devnode, "no longer selected")
        for info in wanted.values():
            self._add_mouse(info)

    # ---- input ------------------------------------------------------------

    def _on_mouse(self, mouse: Mouse) -> None:
        devnode = mouse.info.devnode
        try:
            events = vdev.read_events(mouse.device.fd)
            if not self.dry_run and not mouse.grabbed:
                # Not grabbed yet: GNOME got these events directly. Retry the grab.
                self._try_grab(mouse)
                return
            self._log_input(mouse, events)
            out = self.engine.process(devnode, events)
            mouse.write(out)  # dry run: computed but never written
        except OSError as e:
            if vdev.is_gone(e):
                self._remove_mouse(devnode, "unplugged")
                return
            raise
        self._report_changes()
        if self.mode == EXTENSION:
            self._push_velocity()

    # ---- scroll mode and output -------------------------------------------

    def _report_changes(self) -> None:
        for ch in self.engine.changes:
            if ch.change is Change.STARTED:
                self._begin_output()
                log.info("scroll mode ON  (%s) %s -> %s", self.cfg.activation, ch.src,
                         f"extension: {self.out_client}" if self.mode == EXTENSION
                         else "wheel fallback")
            else:
                self._end_output()
                log.info("scroll mode OFF: %s", ch.reason)
        self.engine.changes.clear()

    def _begin_output(self) -> None:
        self.mode = WHEEL
        client = self.server.target() if self.server is not None else None
        if client is not None and self.server.send(client, start_line()):
            self.mode = EXTENSION
            self.out_client = client
            self.throttle.reset()
            self.last_vlog = 0.0
        else:
            self._arm_wheel()

    def _end_output(self) -> None:
        if self.mode == EXTENSION:
            self._disarm_push()
            client, self.out_client = self.out_client, None
            self.mode = None
            if client is not None:
                self.server.send(client, stop_line())
        elif self.mode == WHEEL:
            self._disarm_wheel()
        self.mode = None

    def _on_output_lost(self, client: Client) -> None:
        if self.mode == EXTENSION and client is self.out_client:
            log.warning("lost the extension mid-scroll; switching to the wheel fallback")
            self._disarm_push()
            self.out_client = None
            self.mode = WHEEL
            self.engine.reset_emitters()
            self._arm_wheel()

    def _on_output_line(self, client: Client, line: str) -> None:
        """A message from an extension. 'end <reason>': GNOME Shell opened UI
        that takes the pointer (Alt+Tab, overview, menu, lock screen), so
        scroll mode ends, as on Windows (spec §4.4)."""
        reason = parse_end(line)
        if reason is None or client is not self.out_client or not self.engine.active:
            return
        self.engine.stop(f"extension: {reason}")
        self._report_changes()

    def _push_velocity(self) -> None:
        """Send the current velocity to the extension if it changed (spec §4.7.1)."""
        if self.mode != EXTENSION:
            return
        now = time.monotonic()
        value, wait = self.throttle.update(self.engine.velocity(), now)
        if value is not None:
            if not self.server.send(self.out_client, velocity_line(*value)):
                return   # _on_output_lost already switched to the wheel fallback
            if self.show_velocity and now - self.last_vlog >= 1.0 / VELOCITY_LOG_HZ:
                self.last_vlog = now
                log.info("scroll offset=(%+5.0f,%+5.0f)  v=(%+8.1f,%+8.1f) px/s -> extension",
                         self.engine.offset_x, self.engine.offset_y, *value)
        if wait is not None and not self.push_armed:
            os.timerfd_settime(self.push_timer, initial=max(wait, 1e-6), interval=0)
            self.push_armed = True

    def _on_push_timer(self) -> None:
        read_timer(self.push_timer)
        self.push_armed = False
        self._push_velocity()

    def _disarm_push(self) -> None:
        if self.push_armed:
            os.timerfd_settime(self.push_timer, initial=0, interval=0)
            self.push_armed = False

    def _arm_wheel(self) -> None:
        period = 1.0 / self.cfg.rate_hz
        os.timerfd_settime(self.wheel_timer, initial=period, interval=period)
        self.ticks = 0
        self.sent = [0, 0, 0, 0]

    def _disarm_wheel(self) -> None:
        os.timerfd_settime(self.wheel_timer, initial=0, interval=0)

    def _on_wheel_timer(self) -> None:
        expirations = read_timer(self.wheel_timer)
        if not expirations or self.mode != WHEEL:
            return
        out = self.engine.tick(expirations)
        owner = self.mice.get(self.engine.owner)
        if owner is not None:
            try:
                owner.write(out)
            except OSError as e:
                if vdev.is_gone(e):
                    self._remove_mouse(owner.info.devnode, "virtual device gone")
                    return
                raise
        if not self.show_velocity:
            return
        for etype, code, value in out:
            if etype == EV_REL:
                self.sent[_SENT_INDEX[code]] += value
        self.ticks += 1
        if self.ticks % max(1, self.cfg.rate_hz // VELOCITY_LOG_HZ) == 0:
            self._log_wheel_velocity()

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

    def _log_wheel_velocity(self) -> None:
        e = self.engine
        vx, vy = e.velocity()
        wh, wn, hh, hn = self.sent
        log.info("scroll offset=(%+5.0f,%+5.0f)  v=(%+8.1f,%+8.1f) px/s  "
                 "%s(wheel,hwheel): hi-res=(%+d,%+d) notches=(%+d,%+d)",
                 e.offset_x, e.offset_y, vx, vy,
                 "would send" if self.dry_run else "sent", wh, hh, wn, hn)
        self.sent = [0, 0, 0, 0]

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
        self.engine.set_config(self._engine_cfg())
        self._report_changes()
        self.throttle.interval = 1.0 / cfg.rate_hz
        self._sync_devices(context)
        log.info("SIGHUP: reloaded %s", self.config_path)

    # ---- main loop --------------------------------------------------------

    def _open_output(self) -> None:
        if self.dry_run or self.passthrough or self.wheel_only:
            return
        uid = output_uid()
        server = OutputServer(self.sel, uid, self._on_output_lost, on_line=self._on_output_line)
        try:
            server.open()
        except (OSError, RuntimeError) as e:
            log.warning("extension output unavailable (%s); using the wheel fallback", e)
            return
        self.server = server
        log.info("output socket %s: waiting for the GNOME Shell extension (uid %d)",
                 server.path, uid)
        if uid == 0:
            log.warning("output socket only accepts uid 0 (not run through sudo?); "
                        "the extension will get no output")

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
            self.wheel_timer = new_timer()
            self.sel.register(self.wheel_timer, selectors.EVENT_READ, self._on_wheel_timer)
            self.push_timer = new_timer()
            self.sel.register(self.push_timer, selectors.EVENT_READ, self._on_push_timer)
            monitor = HotplugMonitor(context)
            self.sel.register(monitor.fileno(), selectors.EVENT_READ,
                              lambda: self._on_hotplug(monitor))
            self._open_output()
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
            self._shutdown(old_wakeup, old_handlers, wake_r, wake_w)

    def _shutdown(self, old_wakeup, old_handlers, wake_r, wake_w) -> None:
        steps = [
            lambda: (self.engine.stop("shutdown"), self._report_changes()),
            *[lambda d=d: self._remove_mouse(d, "shutdown") for d in list(self.mice)],
            lambda: self.server is not None and self.server.close(),
            lambda: signal.set_wakeup_fd(old_wakeup),
            *[lambda s=s, h=h: signal.signal(s, h) for s, h in old_handlers.items()],
            self.sel.close,
            *[lambda fd=fd: fd >= 0 and os.close(fd) for fd in (self.wheel_timer, self.push_timer)],
            wake_r.close,
            wake_w.close,
        ]
        for step in steps:   # release everything, even if one step fails
            try:
                step()
            except Exception as e:
                log.warning("shutdown step failed: %s", e)

    def _on_hotplug(self, monitor: HotplugMonitor) -> None:
        for action, devnode, info in monitor.drain():
            if action == "remove":
                self._remove_mouse(devnode, "unplugged")
            elif info is not None and self._wanted(info):
                log.info("hotplug: %s", info.describe())
                self._add_mouse(info)
