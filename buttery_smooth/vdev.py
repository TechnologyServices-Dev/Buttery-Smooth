# SPDX-License-Identifier: GPL-3.0-or-later
"""Raw event I/O and the uinput virtual mouse (spec §4.2).

Events are read and written as packed `struct input_event` arrays: one
read() per batch and one write() per frame, instead of one Python object
and one syscall per event. `build_capabilities` is pure.
"""

from __future__ import annotations

import errno
import os
import struct

from .codes import EV_REL, EV_SYN, REL_HWHEEL, REL_HWHEEL_HI_RES, REL_WHEEL, REL_WHEEL_HI_RES
from .devices import VIRTUAL_PREFIX

EV_FF = 0x15
UINPUT_MAX_NAME_SIZE = 80

# struct input_event on 64-bit Linux: struct timeval (two longs), u16 type, u16 code, s32 value.
_EVENT = struct.Struct("llHHi")
EVENT_SIZE = _EVENT.size
READ_BATCH = 64  # events per read(); the rest stays queued and epoll wakes us again

ADDED_REL = (REL_WHEEL, REL_WHEEL_HI_RES, REL_HWHEEL, REL_HWHEEL_HI_RES)


def build_capabilities(caps: dict[int, list]) -> dict[int, list]:
    """The real mouse's capabilities, minus EV_SYN/EV_FF, plus the four wheel axes."""
    out = {etype: list(codes) for etype, codes in caps.items() if etype not in (EV_SYN, EV_FF)}
    rel = set(out.get(EV_REL, []))
    rel.update(ADDED_REL)
    out[EV_REL] = sorted(rel)
    return out


def virtual_name(real_name: str) -> str:
    name = f"{VIRTUAL_PREFIX} {real_name}"
    return name.encode()[: UINPUT_MAX_NAME_SIZE - 1].decode(errors="ignore")


def create_virtual(device):
    """Create the uinput twin of an evdev.InputDevice."""
    from evdev import UInput

    class WriteOnlyUInput(UInput):
        # After creating the device, UInput opens a reader on its new
        # /dev/input/eventN, retrying for up to 2 s while that fails. We never
        # read our own twin, and the service account deliberately has no
        # access to it (spec §4.3), so skip that. evdev documents `device`
        # as None when the node can't be opened.
        def _find_device(self, fd):
            return None

    info = device.info
    return WriteOnlyUInput(
        events=build_capabilities(device.capabilities()),
        name=virtual_name(device.name),
        vendor=info.vendor,
        product=info.product,
        version=info.version,
        bustype=info.bustype,
        phys="buttery-smooth",
        input_props=device.input_props(),
    )


def read_events(fd: int) -> list[tuple[int, int, int]]:
    """Read up to READ_BATCH events without blocking. Raises OSError(ENODEV) on unplug."""
    try:
        data = os.read(fd, EVENT_SIZE * READ_BATCH)
    except BlockingIOError:
        return []
    return [(t, c, v) for _s, _us, t, c, v in _EVENT.iter_unpack(data)]


def write_events(fd: int, events: list[tuple[int, int, int]]) -> None:
    """Write events in one syscall. uinput ignores the timestamps and sets its own."""
    if events:
        os.write(fd, b"".join(_EVENT.pack(0, 0, t, c, v) for t, c, v in events))


def is_gone(err: OSError) -> bool:
    return err.errno in (errno.ENODEV, errno.ENOENT, errno.EIO)
