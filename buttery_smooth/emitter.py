# SPDX-License-Identifier: GPL-3.0-or-later
"""Wheel-fallback emission accumulator for one wheel axis (spec §4.7.2).

Pure module. Each tick turns a velocity (notches/s) into whole hi-res units,
keeping the fraction for the next tick, and counts legacy notches each time
the emitted hi-res total crosses ±120.
"""

from __future__ import annotations

import math

from .codes import HI_RES_PER_NOTCH

_EPSILON = 1e-6  # hi-res units

# Converts the px/s velocity to wheel notches/s, so the fallback scrolls
# about as fast as the extension output. Only the speed: every hi-res event
# is still as small as the protocol allows.
PX_PER_NOTCH = 50.0


class AxisEmitter:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.fraction = 0.0   # hi-res units not yet emitted, |fraction| < 1
        self.legacy = 0       # hi-res units emitted but not yet counted as a notch

    def step(self, velocity: float, rate_hz: float, ticks: int = 1) -> tuple[int, int]:
        """Advance by `ticks` timer periods. Returns (hi_res_units, legacy_notches)."""
        self.fraction += velocity * HI_RES_PER_NOTCH * ticks / rate_hz
        # Truncate toward zero, with a tiny tolerance so float drift (0.9999999…)
        # doesn't lose a unit over many ticks.
        hi_res = int(math.copysign(abs(self.fraction) + _EPSILON, self.fraction))
        if hi_res == 0:
            return 0, 0
        self.fraction -= hi_res

        if (self.legacy > 0 > hi_res) or (self.legacy < 0 < hi_res):
            self.legacy = 0  # direction flipped
        self.legacy += hi_res
        notches = int(self.legacy / HI_RES_PER_NOTCH)
        self.legacy -= notches * HI_RES_PER_NOTCH
        return hi_res, notches
