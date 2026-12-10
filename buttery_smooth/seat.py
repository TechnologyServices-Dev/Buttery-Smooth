# SPDX-License-Identifier: GPL-3.0-or-later
"""Who is at the screen: the active session on seat0 (spec §4.9).

Uses libsystemd's public sd-login C API through ctypes (standard library;
libsystemd0 is part of every Ubuntu install): sd_seat_get_active() for the
active user, and an sd_login_monitor whose fd becomes readable when it may
have changed, so the service's epoll loop learns of logins, logouts and
user switches without polling. (The files under /run/systemd/seats/ are
explicitly private to systemd and must not be parsed.)
"""

from __future__ import annotations

import ctypes
import os

SEAT = b"seat0"


class SeatWatcher:
    def __init__(self, seat: bytes = SEAT):
        try:
            lib = ctypes.CDLL("libsystemd.so.0", use_errno=True)
        except OSError as e:
            raise OSError(f"libsystemd not available: {e}") from None
        lib.sd_seat_get_active.argtypes = [ctypes.c_char_p, ctypes.c_void_p,
                                           ctypes.POINTER(ctypes.c_uint32)]
        lib.sd_seat_get_active.restype = ctypes.c_int
        lib.sd_login_monitor_new.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.sd_login_monitor_new.restype = ctypes.c_int
        for name in ("sd_login_monitor_get_fd", "sd_login_monitor_flush"):
            getattr(lib, name).argtypes = [ctypes.c_void_p]
            getattr(lib, name).restype = ctypes.c_int
        lib.sd_login_monitor_unref.argtypes = [ctypes.c_void_p]
        lib.sd_login_monitor_unref.restype = ctypes.c_void_p
        self._lib = lib
        self._seat = seat

        monitor = ctypes.c_void_p()
        r = lib.sd_login_monitor_new(b"seat", ctypes.byref(monitor))
        if r < 0:
            raise OSError(-r, f"sd_login_monitor_new: {os.strerror(-r)}")
        self._monitor = monitor
        self._fd = lib.sd_login_monitor_get_fd(monitor)
        if self._fd < 0:
            self.close()
            raise OSError(-self._fd, "sd_login_monitor_get_fd failed")

    def fileno(self) -> int:
        return self._fd

    def active_uid(self) -> int | None:
        """UID of the active session's user on the seat, or None (nobody, or
        between sessions). The login screen counts as its own user (gdm)."""
        uid = ctypes.c_uint32()
        r = self._lib.sd_seat_get_active(self._seat, None, ctypes.byref(uid))
        return uid.value if r >= 0 else None

    def drain(self) -> None:
        """Acknowledge a wake-up; call after the fd became readable."""
        if self._monitor:
            self._lib.sd_login_monitor_flush(self._monitor)

    def close(self) -> None:
        if self._monitor:
            self._lib.sd_login_monitor_unref(self._monitor)
            self._monitor = None
