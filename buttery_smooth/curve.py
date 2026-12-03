# SPDX-License-Identifier: GPL-3.0-or-later
"""Motion → velocity (spec §4.5) and direction (spec §4.6).

Pure module. Velocities are in wheel notches per second.
"""

from __future__ import annotations

import math

from .config import AxisConfig, Config

SNAP_RATIO = 2.0  # axis snap: dominant axis must be at least this many times larger


def saturate(offset: float, limit: float) -> float:
    """Clamp the stored offset to ±limit, so moving back by `range` always slows down."""
    if offset > limit:
        return limit
    if offset < -limit:
        return -limit
    return offset


def axis_velocity(offset: float, axis: AxisConfig) -> float:
    """Signed speed along the mouse-motion direction of one axis (spec §4.5).

    Positive offset gives positive velocity. Does not apply direction or invert.
    """
    if not axis.enabled:
        return 0.0
    d = saturate(offset, axis.limit)
    mag = abs(d)
    if mag <= axis.dead_zone:
        return 0.0
    n = (mag - axis.dead_zone) / axis.range  # (0, 1]
    v = axis.max_speed if axis.exponent == 0 else axis.max_speed * n ** axis.exponent
    return math.copysign(v, d)


def wheel_velocities(offset_x: float, offset_y: float, cfg: Config) -> tuple[float, float]:
    """Return (hwheel, wheel) velocities with the signs of REL_HWHEEL and REL_WHEEL.

    Same-direction default (spec §4.6): mouse down → scroll down, so
    wheel = -v_y; mouse right → scroll right, so hwheel = +v_x. Each axis's
    `invert` flips it. With axis snap, a clearly dominated axis is ignored.
    """
    h_axis = cfg.effective_horizontal
    v_axis = cfg.effective_vertical
    vx = axis_velocity(offset_x, h_axis)
    vy = axis_velocity(offset_y, v_axis)

    if cfg.axis_snap:
        ax, ay = abs(offset_x), abs(offset_y)
        if ax >= SNAP_RATIO * ay:
            vy = 0.0
        elif ay >= SNAP_RATIO * ax:
            vx = 0.0

    hwheel = -vx if h_axis.invert else vx
    wheel = vy if v_axis.invert else -vy
    return hwheel, wheel
