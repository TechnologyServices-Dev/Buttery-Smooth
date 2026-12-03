# SPDX-License-Identifier: GPL-3.0-or-later
"""Scroll mode state machine (spec §4.4).

Pure module. It only decides when scroll mode is on; which events are
forwarded or swallowed is the engine's job.
"""

from __future__ import annotations

import enum
import math


class Phase(enum.Enum):
    IDLE = "idle"
    HELD = "held"        # scroll mode on, activating middle press still held
    LATCHED = "latched"  # scroll mode on, middle released, waiting for the exit


class Change(enum.Enum):
    STARTED = "started"
    STOPPED = "stopped"


class ScrollState:
    def __init__(self, activation: str = "toggle", move_threshold: float = 15.0):
        self.activation = activation
        self.move_threshold = move_threshold
        self.phase = Phase.IDLE
        self._moved_far = False

    @property
    def active(self) -> bool:
        return self.phase is not Phase.IDLE

    def _start(self) -> Change:
        self.phase = Phase.HELD
        self._moved_far = False
        return Change.STARTED

    def _stop(self) -> Change | None:
        if self.phase is Phase.IDLE:
            return None
        self.phase = Phase.IDLE
        return Change.STOPPED

    def middle_press(self) -> Change | None:
        if self.phase is Phase.IDLE:
            return self._start()
        # A press while on (latched, or a stray second press while held) exits.
        return self._stop()

    def middle_release(self) -> Change | None:
        if self.phase is not Phase.HELD:
            return None
        if self.activation == "hold" or (self.activation == "both" and self._moved_far):
            return self._stop()
        self.phase = Phase.LATCHED
        return None

    def note_offset(self, offset_x: float, offset_y: float) -> None:
        """Track the farthest distance from the origin while the button is held."""
        if self.phase is Phase.HELD and not self._moved_far:
            if math.hypot(offset_x, offset_y) > self.move_threshold:
                self._moved_far = True

    def other_button_press(self) -> Change | None:
        return self._stop()

    def wheel(self) -> Change | None:
        """The mouse's own wheel exits scroll mode, as on Windows."""
        return self._stop()

    def stop(self) -> Change | None:
        """External exit: feature disabled, config reload, device removed, shutdown."""
        return self._stop()
