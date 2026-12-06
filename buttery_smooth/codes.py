# SPDX-License-Identifier: GPL-3.0-or-later
"""Linux input event codes used by the service (from <linux/input-event-codes.h>).

Kept here as plain integers so the pure modules and their tests do not need
python-evdev. These values are kernel ABI and never change.
"""

EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02
EV_ABS = 0x03
EV_MSC = 0x04

SYN_REPORT = 0
SYN_DROPPED = 3

REL_X = 0x00
REL_Y = 0x01
REL_HWHEEL = 0x06
REL_WHEEL = 0x08
REL_WHEEL_HI_RES = 0x0B
REL_HWHEEL_HI_RES = 0x0C

WHEEL_CODES = frozenset({REL_WHEEL, REL_WHEEL_HI_RES, REL_HWHEEL, REL_HWHEEL_HI_RES})

MSC_SCAN = 0x04

BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
BTN_SIDE = 0x113
BTN_EXTRA = 0x114

NAMES = {
    BTN_LEFT: "BTN_LEFT", BTN_RIGHT: "BTN_RIGHT", BTN_MIDDLE: "BTN_MIDDLE",
    BTN_SIDE: "BTN_SIDE", BTN_EXTRA: "BTN_EXTRA",
}
REL_NAMES = {
    REL_WHEEL: "REL_WHEEL", REL_WHEEL_HI_RES: "REL_WHEEL_HI_RES",
    REL_HWHEEL: "REL_HWHEEL", REL_HWHEEL_HI_RES: "REL_HWHEEL_HI_RES",
}


def key_name(code: int) -> str:
    return NAMES.get(code, f"key {code:#x}")


# One wheel notch in hi-res units (kernel convention).
HI_RES_PER_NOTCH = 120
