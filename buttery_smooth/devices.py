# SPDX-License-Identifier: GPL-3.0-or-later
"""Finding mice through udev (spec §4.2).

`classify` and `matches` are pure. The rest is a thin layer over pyudev:
reading udev properties needs no special rights, so --list-devices works
without sudo.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

VIRTUAL_PREFIX = "Buttery-Smooth:"

# A node with ID_INPUT_MOUSE=1 is still skipped if it has any of these.
SKIP_PROPS = (
    ("ID_INPUT_TOUCHPAD", "touchpad"),
    ("ID_INPUT_KEYBOARD", "also a keyboard (grabbing it would grab keys)"),
    ("ID_INPUT_TABLET", "tablet"),
    ("ID_INPUT_JOYSTICK", "joystick"),
    ("ID_INPUT_POINTINGSTICK", "pointing stick"),
)


@dataclass(frozen=True)
class MouseInfo:
    devnode: str           # /dev/input/eventN
    name: str
    vendor: int
    product: int
    skip_reason: str | None = None   # None = usable

    @property
    def usb_id(self) -> str:
        return f"{self.vendor:04x}:{self.product:04x}"

    def describe(self) -> str:
        return f"{self.devnode}  {self.usb_id}  {self.name!r}"


def classify(props: Mapping[str, str], name: str) -> str | None:
    """Why this mouse node must not be grabbed, or None if it may be."""
    if props.get("ID_INPUT_MOUSE") != "1":
        return "not a mouse"
    if name.startswith(VIRTUAL_PREFIX):
        return "our own virtual device"
    for prop, reason in SKIP_PROPS:
        if props.get(prop) == "1":
            return reason
    return None


def matches(selectors: Iterable[str], info: MouseInfo) -> bool:
    """True if the selector list allows this mouse (empty list = all mice).

    An entry matches the exact name, the event node path, or vvvv:pppp.
    """
    sel = list(selectors)
    if not sel:
        return True
    for s in sel:
        if s == info.name or s == info.devnode or s.lower() == info.usb_id:
            return True
    return False


# ---- pyudev layer ---------------------------------------------------------

def _hex_attr(parent, key: str) -> int:
    try:
        return int(parent.attributes.asstring(key), 16)
    except (KeyError, ValueError, AttributeError):
        return 0


def info_from_udev(dev) -> MouseInfo | None:
    """MouseInfo for an input event node tagged as a mouse; None otherwise."""
    node = dev.device_node
    if not node or not dev.sys_name.startswith("event"):
        return None
    props = dev.properties
    if props.get("ID_INPUT_MOUSE") != "1":
        return None
    parent = dev.parent
    try:
        name = parent.attributes.asstring("name") if parent is not None else ""
    except KeyError:
        name = ""
    return MouseInfo(
        devnode=node,
        name=name,
        vendor=_hex_attr(parent, "id/vendor"),
        product=_hex_attr(parent, "id/product"),
        skip_reason=classify(props, name),
    )


def scan(context) -> list[MouseInfo]:
    """All input event nodes udev tags as mice, usable or not."""
    found = []
    for dev in context.list_devices(subsystem="input"):
        info = info_from_udev(dev)
        if info is not None:
            found.append(info)
    return sorted(found, key=lambda i: i.devnode)


class HotplugMonitor:
    """udev netlink monitor for input devices; register fileno() with the selector."""

    def __init__(self, context):
        import pyudev
        self._monitor = pyudev.Monitor.from_netlink(context)
        self._monitor.filter_by("input")
        self._monitor.start()

    def fileno(self) -> int:
        return self._monitor.fileno()

    def drain(self) -> list[tuple[str, str, MouseInfo | None]]:
        """Pending (action, devnode, info) events; info is None for removals."""
        out = []
        while True:
            dev = self._monitor.poll(timeout=0)
            if dev is None:
                return out
            node = dev.device_node
            if not node or not dev.sys_name.startswith("event"):
                continue
            if dev.action == "remove":
                out.append(("remove", node, None))
            elif dev.action == "add":
                info = info_from_udev(dev)
                if info is not None:
                    out.append(("add", node, info))
