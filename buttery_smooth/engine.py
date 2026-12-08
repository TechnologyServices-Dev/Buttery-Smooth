# SPDX-License-Identifier: GPL-3.0-or-later
"""The event engine: one system-wide scroll mode fed by every mouse
(spec §4.2, §4.4–§4.7).

Pure module: events are plain (type, code, value) tuples, and each mouse is
identified by an opaque `src` key (the service uses the device node). The
service feeds in what a real mouse sent and writes what comes back to that
mouse's virtual twin. Work is done one frame (up to SYN_REPORT) at a time, so
every decision about a frame is made with the whole frame in hand.

Forwarding rules:
- Idle (or feature disabled): everything is forwarded untouched.
- A button release is forwarded only if that mouse forwarded its press, so a
  swallowed press always swallows its matching release too.
- Feature enabled: middle-button presses on any mouse drive the one state
  machine and are never forwarded.
- Scroll mode: REL_X/REL_Y from every mouse go into the one offset instead of
  being forwarded. Any other button press, or any mouse's own wheel, ends
  scroll mode and is swallowed (the whole wheel part of that frame).
- Hold/Both: only the middle release on the mouse that started scroll mode
  (the owner) counts; the wheel fallback is written to the owner's twin.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Hashable, Iterable

from . import curve
from .codes import (
    BTN_MIDDLE, EV_KEY, EV_MSC, EV_REL, EV_SYN, MSC_SCAN, REL_HWHEEL,
    REL_HWHEEL_HI_RES, REL_NAMES, REL_WHEEL, REL_WHEEL_HI_RES, REL_X, REL_Y,
    SYN_DROPPED, SYN_REPORT, WHEEL_CODES, key_name,
)
from .config import Config
from .emitter import PX_PER_NOTCH, AxisEmitter
from .state import Change, ScrollState

Event = tuple[int, int, int]
SYN: Event = (EV_SYN, SYN_REPORT, 0)

MAX_CATCHUP_SECONDS = 0.1  # missed timer ticks are made up for, but only this much


@dataclass
class _Source:
    """Per-mouse bookkeeping; the scroll state itself is shared."""
    frame: list[Event] = field(default_factory=list)
    dropping: bool = False             # after SYN_DROPPED, until next SYN_REPORT
    pressed: set[int] = field(default_factory=set)  # buttons whose press was forwarded


@dataclass(frozen=True)
class StateChange:
    change: Change
    reason: str
    src: Hashable | None   # the mouse that caused it, or None for external causes


class Engine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state = ScrollState(cfg.activation, cfg.move_threshold)
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.owner: Hashable | None = None   # mouse that started the current scroll mode
        self.h_emit = AxisEmitter()
        self.v_emit = AxisEmitter()
        self._sources: dict[Hashable, _Source] = {}
        # State changes since the caller last cleared it.
        self.changes: list[StateChange] = []

    # ---- public API -------------------------------------------------------

    @property
    def active(self) -> bool:
        return self.state.active

    def process(self, src: Hashable, events: Iterable[Event]) -> list[Event]:
        """Feed raw events from one mouse; returns the events to write to its
        twin (complete frames only)."""
        s = self._sources.get(src)
        if s is None:
            s = self._sources[src] = _Source()
        out: list[Event] = []
        for ev in events:
            etype, code, _ = ev
            if etype == EV_SYN:
                if code == SYN_REPORT:
                    if not s.dropping:
                        self._process_frame(src, s, s.frame, out)
                    s.frame = []
                    s.dropping = False
                elif code == SYN_DROPPED:
                    # The kernel buffer overflowed: discard the partial frame.
                    s.frame = []
                    s.dropping = True
                continue
            if not s.dropping:
                s.frame.append(ev)
        return out

    def remove_source(self, src: Hashable, reason: str = "mouse released") -> None:
        """A mouse went away. Ends scroll mode only if it was the owner."""
        self._sources.pop(src, None)
        if self.active and src == self.owner:
            self._note(self.state.stop(), reason, src)

    def tick(self, expirations: int = 1) -> list[Event]:
        """One wheel-fallback timer tick (spec §4.7.2). Returns wheel events +
        SYN for the owner's twin, or []."""
        if not self.active:
            return []
        rate = self.cfg.rate_hz
        ticks = max(1, min(expirations, int(rate * MAX_CATCHUP_SECONDS)))
        wheel_v, hwheel_v = self.wheel_velocities()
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

    def velocity(self) -> tuple[float, float]:
        """Current (vx, vy) in px/s, page terms (+y = down). 0 when idle."""
        if not self.active:
            return 0.0, 0.0
        return curve.page_velocity(self.offset_x, self.offset_y, self.cfg)

    def wheel_velocities(self) -> tuple[float, float]:
        """Current (wheel, hwheel) in notches/s with REL_WHEEL/REL_HWHEEL signs:
        REL_WHEEL positive scrolls up, REL_HWHEEL positive scrolls right."""
        vx, vy = self.velocity()
        return -vy / PX_PER_NOTCH + 0.0, vx / PX_PER_NOTCH

    def reset_emitters(self) -> None:
        """Start the wheel fallback from clean accumulators (e.g. on switching to it)."""
        self.h_emit.reset()
        self.v_emit.reset()

    def stop(self, reason: str = "stopped") -> None:
        """End scroll mode from outside (disable, reload, output change, shutdown)."""
        self._note(self.state.stop(), reason, None)

    def set_config(self, cfg: Config) -> None:
        self.stop("config reloaded")
        self.cfg = cfg
        self.state.activation = cfg.activation
        self.state.move_threshold = cfg.move_threshold

    # ---- internals --------------------------------------------------------

    def _note(self, change: Change | None, reason: str, src: Hashable | None) -> None:
        if change is None:
            return
        if change is Change.STARTED:
            self.offset_x = self.offset_y = 0.0
            self.owner = src
            self.reset_emitters()
        else:
            self.owner = None
        self.changes.append(StateChange(change, reason, src))

    def _process_frame(self, src: Hashable, s: _Source, frame: list[Event],
                       out: list[Event]) -> None:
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
                        self._note(self.state.middle_press(), "middle press", src)
                        continue
                    if enabled and self.active:
                        self._note(self.state.other_button_press(),
                                   f"{key_name(code)} pressed", src)
                        continue
                    s.pressed.add(code)
                else:  # release (0) or autorepeat (2)
                    if code not in s.pressed:
                        if enabled and code == BTN_MIDDLE and value == 0 and src == self.owner:
                            self._note(self.state.middle_release(),
                                       f"middle released ({self.state.activation} mode)", src)
                        continue
                    if value == 0:
                        s.pressed.discard(code)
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
                                   f"real mouse wheel: {REL_NAMES.get(code, code)}={value}", src)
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
