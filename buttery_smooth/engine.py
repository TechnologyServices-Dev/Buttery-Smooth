# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-mouse event engine (spec §4.2, §4.4–§4.7).

Pure module: events are plain (type, code, value) tuples. The service feeds
it what the real mouse sent and writes back what it returns to the virtual
mouse. It works one frame (up to SYN_REPORT) at a time, so every decision
about a frame is made with the whole frame in hand.

Forwarding rules:
- Idle (or feature disabled): everything is forwarded untouched.
- A button release is forwarded only if its press was forwarded, so a
  swallowed press always swallows its matching release too.
- Feature enabled: middle-button presses drive the state machine and are
  never forwarded.
- Scroll mode: REL_X/REL_Y go into the offset instead of being forwarded.
  Any other button press, or the mouse's own wheel, ends scroll mode and is
  swallowed (the whole wheel part of that frame).
"""

from __future__ import annotations

from typing import Iterable

from . import curve
from .codes import (
    BTN_MIDDLE, EV_KEY, EV_MSC, EV_REL, EV_SYN, MSC_SCAN, REL_HWHEEL,
    REL_HWHEEL_HI_RES, REL_WHEEL, REL_WHEEL_HI_RES, REL_X, REL_Y, SYN_DROPPED,
    SYN_REPORT, WHEEL_CODES, REL_NAMES, key_name,
)
from .config import Config
from .emitter import AxisEmitter
from .state import Change, ScrollState

Event = tuple[int, int, int]
SYN: Event = (EV_SYN, SYN_REPORT, 0)

MAX_CATCHUP_SECONDS = 0.1  # missed timer ticks are made up for, but only this much


class Engine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state = ScrollState(cfg.activation, cfg.move_threshold)
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.h_emit = AxisEmitter()
        self.v_emit = AxisEmitter()
        self._pressed: set[int] = set()   # buttons whose press was forwarded
        self._frame: list[Event] = []
        self._dropping = False            # after SYN_DROPPED, until next SYN_REPORT
        # State changes since the caller last cleared it, each with a human-readable reason.
        self.changes: list[tuple[Change, str]] = []

    # ---- public API -------------------------------------------------------

    @property
    def active(self) -> bool:
        return self.state.active

    def process(self, events: Iterable[Event]) -> list[Event]:
        """Feed raw events; returns the events to write (complete frames only)."""
        out: list[Event] = []
        for ev in events:
            etype, code, _ = ev
            if etype == EV_SYN:
                if code == SYN_REPORT:
                    if not self._dropping:
                        self._process_frame(self._frame, out)
                    self._frame = []
                    self._dropping = False
                elif code == SYN_DROPPED:
                    # The kernel buffer overflowed: discard the partial frame.
                    self._frame = []
                    self._dropping = True
                continue
            if not self._dropping:
                self._frame.append(ev)
        return out

    def tick(self, expirations: int = 1) -> list[Event]:
        """One emission timer tick (spec §4.7). Returns wheel events + SYN, or []."""
        if not self.active:
            return []
        rate = self.cfg.rate_hz
        ticks = max(1, min(expirations, int(rate * MAX_CATCHUP_SECONDS)))
        hwheel_v, wheel_v = self.velocities()
        wh, wn = self.v_emit.step(wheel_v, rate, ticks)
        hh, hn = self.h_emit.step(hwheel_v, rate, ticks)
        out: list[Event] = []
        if wh:
            out.append((EV_REL, REL_WHEEL_HI_RES, wh))
        if wn:
            out.append((EV_REL, REL_WHEEL, wn))
        if hh:
            out.append((EV_REL, REL_HWHEEL_HI_RES, hh))
        if hn:
            out.append((EV_REL, REL_HWHEEL, hn))
        if out:
            out.append(SYN)
        return out

    def velocities(self) -> tuple[float, float]:
        """Current (hwheel, wheel) velocity in notches/s with REL_* signs."""
        return curve.wheel_velocities(self.offset_x, self.offset_y, self.cfg)

    def stop(self, reason: str = "stopped") -> None:
        """End scroll mode from outside (disable, reload, unplug, shutdown)."""
        self._note(self.state.stop(), reason)

    def set_config(self, cfg: Config) -> None:
        self.stop("config reloaded")
        self.cfg = cfg
        self.state.activation = cfg.activation
        self.state.move_threshold = cfg.move_threshold

    # ---- internals --------------------------------------------------------

    def _note(self, change: Change | None, reason: str) -> None:
        if change is Change.STARTED:
            self.offset_x = self.offset_y = 0.0
            self.h_emit.reset()
            self.v_emit.reset()
        if change is not None:
            self.changes.append((change, reason))

    def _process_frame(self, frame: list[Event], out: list[Event]) -> None:
        enabled = self.cfg.enabled
        kept: list[Event] = []
        scans: list[int] = []        # indexes of MSC_SCAN events in `kept`
        forwarded_key = False
        swallow_wheel = False

        for ev in frame:
            etype, code, value = ev

            if etype == EV_KEY:
                if value == 1:  # press
                    if enabled and code == BTN_MIDDLE:
                        self._note(self.state.middle_press(), "middle press")
                        continue
                    if enabled and self.active:
                        self._note(self.state.other_button_press(),
                                   f"{key_name(code)} pressed")
                        continue
                    self._pressed.add(code)
                else:  # release (0) or autorepeat (2)
                    if code not in self._pressed:
                        if enabled and code == BTN_MIDDLE and value == 0:
                            self._note(self.state.middle_release(),
                                       f"middle released ({self.state.activation} mode)")
                        continue
                    if value == 0:
                        self._pressed.discard(code)
                kept.append(ev)
                forwarded_key = True
                continue

            if etype == EV_REL and enabled:
                if code == REL_X or code == REL_Y:
                    if self.active:
                        self._add_motion(code, value)
                        continue
                elif code in WHEEL_CODES:
                    if self.active:
                        self._note(self.state.wheel(),
                                   f"real mouse wheel: {REL_NAMES.get(code, code)}={value}")
                        swallow_wheel = True
                    if swallow_wheel:
                        continue

            if etype == EV_MSC and code == MSC_SCAN:
                scans.append(len(kept))
            kept.append(ev)

        if scans and not forwarded_key:
            # Scan codes only describe key events; drop them with their keys.
            kept = [ev for i, ev in enumerate(kept) if i not in scans]
        if kept:
            out.extend(kept)
            out.append(SYN)

    def _add_motion(self, code: int, value: int) -> None:
        delta = value * self.cfg.sensitivity
        if code == REL_X:
            limit = self.cfg.effective_horizontal.limit
            self.offset_x = curve.saturate(self.offset_x + delta, limit)
        else:
            limit = self.cfg.effective_vertical.limit
            self.offset_y = curve.saturate(self.offset_y + delta, limit)
        self.state.note_offset(self.offset_x, self.offset_y)

