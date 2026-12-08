# SPDX-License-Identifier: GPL-3.0-or-later
"""Extension output: the output socket and its line protocol (spec §4.7.1).

The service only sends velocity changes; the GNOME Shell extension turns
them into frame-synced finger scrolling. Everything here is non-blocking: a
slow or stuck extension is dropped, never waited for.

    service → extension:  "hello 1", then "start" / "v <vx> <vy>" / "stop"
    extension → service:  "output 1"   (ready; until then it doesn't count)
                          "end <reason>"  (GNOME Shell UI took the pointer:
                                           please end scroll mode)
"""

from __future__ import annotations

import errno
import logging
import math
import os
import selectors
import socket
import struct
from pathlib import Path
from typing import Callable

log = logging.getLogger("buttery_smooth")

PROTOCOL_VERSION = 1
SOCKET_PATH = Path("/run/buttery-smooth/output.sock")
MAX_LINE = 256            # longer lines from a client are a protocol error
_PEERCRED = struct.Struct("3i")  # struct ucred: pid, uid, gid

Velocity = tuple[float, float]


# ---- protocol (pure) ------------------------------------------------------

def hello_line() -> bytes:
    return f"hello {PROTOCOL_VERSION}\n".encode()


def start_line() -> bytes:
    return b"start\n"


def stop_line() -> bytes:
    return b"stop\n"


def velocity_line(vx: float, vy: float) -> bytes:
    def fmt(v: float) -> str:
        text = f"{v:.3f}"
        return "0" if float(text) == 0 else text   # never "-0.000"
    return f"v {fmt(vx)} {fmt(vy)}\n".encode()


def parse_end(line: str) -> str | None:
    """The reason in an extension's 'end <reason>' line, or None for other lines."""
    word, _, reason = line.partition(" ")
    if word != "end":
        return None
    return reason.strip() or "no reason given"


def client_is_ready(line: str) -> bool:
    """True for the extension's 'output <version>' line with a version we speak."""
    parts = line.split()
    return len(parts) == 2 and parts[0] == "output" and parts[1] == str(PROTOCOL_VERSION)


class VelocityThrottle:
    """When to send velocity: only on change, at most once per `interval`
    seconds, and the latest value always gets through (spec §4.7.1).

    update() returns (value_to_send_now or None, seconds_to_wait or None).
    When it asks to wait, call update() again with the current value after
    that long.
    """

    def __init__(self, interval: float):
        self.interval = interval
        self.reset()

    def reset(self, sent: Velocity = (0.0, 0.0)) -> None:
        self.sent = sent          # what the extension currently has
        self.last = -math.inf     # when it was sent

    def update(self, value: Velocity, now: float) -> tuple[Velocity | None, float | None]:
        if value == self.sent:
            return None, None
        due = self.last + self.interval
        if now >= due:
            self.sent = value
            self.last = now
            return value, None
        return None, due - now


# ---- socket server --------------------------------------------------------

class Client:
    def __init__(self, sock: socket.socket, uid: int, pid: int):
        self.sock = sock
        self.uid = uid
        self.pid = pid
        self.ready = False
        self.inbuf = b""

    def __repr__(self) -> str:
        return f"extension (pid {self.pid}, uid {self.uid})"


class OutputServer:
    """Listens on the output socket and keeps every connection.

    Output goes only to the most recent ready connection of `allowed_uid`
    (spec §4.7.1); others stay connected and receive nothing. Registers its
    own fds with the service's selector; `on_lost(client)` is called whenever
    a connection goes away, and `on_line(client, line)` for each line a ready
    client sends after "output 1".
    """

    def __init__(self, sel: selectors.BaseSelector, allowed_uid: int,
                 on_lost: Callable[[Client], None], path: Path = SOCKET_PATH,
                 on_line: Callable[[Client, str], None] | None = None):
        self.sel = sel
        self.allowed_uid = allowed_uid
        self.on_lost = on_lost
        self.on_line = on_line
        self.path = path
        self.listener: socket.socket | None = None
        self.clients: list[Client] = []   # oldest first

    # -- lifecycle --

    def open(self) -> None:
        if self._someone_listening():
            raise RuntimeError(f"{self.path}: another service is already running")
        self.path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        # Bind and listen under a temporary name, then rename into place: the
        # extension watches for the name with inotify, and the socket must
        # already accept connections when it appears. The rename also
        # replaces a stale socket left by a crash.
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK
                             | socket.SOCK_CLOEXEC)
        try:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
            sock.bind(str(tmp))
            os.chmod(tmp, 0o666)   # anyone may connect; the UID check decides
            sock.listen(8)
            os.rename(tmp, self.path)
        except BaseException:
            sock.close()
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
            raise
        self.listener = sock
        self.sel.register(sock, selectors.EVENT_READ, self._on_accept)

    def close(self) -> None:
        for client in list(self.clients):
            self._drop(client, notify=False)
        if self.listener is not None:
            self.sel.unregister(self.listener)
            self.listener.close()
            self.listener = None
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass

    def _someone_listening(self) -> bool:
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        try:
            probe.connect(str(self.path))
            return True
        except OSError:
            return False
        finally:
            probe.close()

    # -- output --

    def target(self) -> Client | None:
        """The connection that would get output now."""
        for client in reversed(self.clients):
            if client.ready and client.uid == self.allowed_uid:
                return client
        return None

    def send(self, client: Client, data: bytes) -> bool:
        """Send one message. Any failure, including a full buffer, drops the
        client (spec §4.7.1) and returns False."""
        if client not in self.clients:
            return False
        try:
            sent = client.sock.send(data)
        except (BlockingIOError, InterruptedError):
            sent = 0
        except OSError as e:
            log.info("%s: send failed: %s", client, e.strerror or e)
            self._drop(client)
            return False
        if sent != len(data):
            log.warning("%s: not keeping up; disconnecting it", client)
            self._drop(client)
            return False
        return True

    # -- event handlers --

    def _on_accept(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except (BlockingIOError, InterruptedError):
                return
            except OSError as e:
                if e.errno in (errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM):
                    log.warning("output socket: accept failed: %s", e.strerror)
                    return
                raise
            sock.setblocking(False)
            pid, uid, _gid = _PEERCRED.unpack(
                sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEERCRED.size))
            client = Client(sock, uid, pid)
            self.clients.append(client)
            self.sel.register(sock, selectors.EVENT_READ, lambda c=client: self._on_readable(c))
            if uid == self.allowed_uid:
                log.info("%s connected", client)
            else:
                log.info("%s connected; not the active user (uid %d), so it gets no output",
                         client, self.allowed_uid)
            try:
                sock.send(hello_line())
            except OSError:
                self._drop(client)

    def _on_readable(self, client: Client) -> None:
        try:
            data = client.sock.recv(4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            log.info("%s disconnected", client)
            self._drop(client)
            return
        client.inbuf += data
        *lines, client.inbuf = client.inbuf.split(b"\n")
        if len(client.inbuf) > MAX_LINE:
            log.warning("%s: protocol error (line too long); disconnecting it", client)
            self._drop(client)
            return
        for raw in lines:
            line = raw.decode("utf-8", "replace").strip()
            if not client.ready:
                if client_is_ready(line):
                    client.ready = True
                    log.info("%s ready", client)
            elif line and self.on_line is not None:
                self.on_line(client, line)   # the service ignores lines it doesn't know
            if client not in self.clients:
                return   # the callback dropped it

    def _drop(self, client: Client, notify: bool = True) -> None:
        if client not in self.clients:
            return
        self.clients.remove(client)
        try:
            self.sel.unregister(client.sock)
        except (KeyError, ValueError):
            pass
        client.sock.close()
        if notify:
            self.on_lost(client)
