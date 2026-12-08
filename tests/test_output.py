# SPDX-License-Identifier: GPL-3.0-or-later
import os
import selectors
import socket
import tempfile
import unittest
from pathlib import Path

from buttery_smooth.output import (
    OutputServer, VelocityThrottle, client_is_ready, hello_line, parse_end, velocity_line,
)


class ProtocolTests(unittest.TestCase):
    def test_lines(self):
        self.assertEqual(hello_line(), b"hello 1\n")
        self.assertEqual(velocity_line(0.0, 1234.56789), b"v 0 1234.568\n")
        self.assertEqual(velocity_line(-0.0001, -3.5), b"v 0 -3.500\n")   # no "-0.000"

    def test_ready_line(self):
        self.assertTrue(client_is_ready("output 1"))
        for line in ("output 2", "output", "output 1 extra", "hello 1", ""):
            self.assertFalse(client_is_ready(line), line)


class EndLineTests(unittest.TestCase):
    def test_parse_end(self):
        self.assertEqual(parse_end("end Alt+Tab switcher opened"), "Alt+Tab switcher opened")
        self.assertEqual(parse_end("end"), "no reason given")
        for line in ("output 1", "ending", "", "v 0 1"):
            self.assertIsNone(parse_end(line), line)


class ThrottleTests(unittest.TestCase):
    def test_sends_changes_at_most_once_per_interval_and_latest_wins(self):
        t = VelocityThrottle(0.01)
        self.assertEqual(t.update((0.0, 0.0), 0.0), (None, None))      # nothing new
        self.assertEqual(t.update((0.0, 5.0), 1.0), ((0.0, 5.0), None))
        value, wait = t.update((0.0, 6.0), 1.004)                      # too soon
        self.assertIsNone(value)
        self.assertAlmostEqual(wait, 0.006)
        self.assertEqual(t.update((0.0, 7.0), 1.010), ((0.0, 7.0), None))  # latest value
        self.assertEqual(t.update((0.0, 7.0), 2.0), (None, None))      # unchanged: silent

    def test_reset_assumes_extension_is_still(self):
        t = VelocityThrottle(0.01)
        t.update((1.0, 1.0), 0.0)
        t.reset()
        self.assertEqual(t.update((0.0, 0.0), 0.001), (None, None))
        self.assertEqual(t.update((2.0, 0.0), 0.001), ((2.0, 0.0), None))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "run" / "output.sock"
        if len(str(self.path)) > 100:
            self.skipTest("temp path too long for a Unix socket")
        self.sel = selectors.DefaultSelector()
        self.lost = []
        self.lines = []
        self.server = OutputServer(self.sel, os.getuid(), self.lost.append, self.path,
                                   on_line=lambda c, line: self.lines.append(line))
        self.server.open()

    def tearDown(self):
        self.server.close()
        self.sel.close()
        self.tmp.cleanup()

    def pump(self):
        for key, _ in self.sel.select(0.2):
            key.data()

    def connect(self):
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.settimeout(1)
        c.connect(str(self.path))
        self.pump()                       # accept
        self.assertEqual(c.recv(64), b"hello 1\n")
        return c

    def test_socket_is_world_connectable(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o666)

    def test_client_counts_only_after_ready(self):
        c = self.connect()
        self.assertIsNone(self.server.target())
        c.sendall(b"output 1\n")
        self.pump()
        target = self.server.target()
        self.assertIsNotNone(target)
        self.assertTrue(self.server.send(target, velocity_line(0, 10)))
        self.assertEqual(c.recv(64), b"v 0 10.000\n")
        c.close()

    def test_lines_after_ready_reach_the_service(self):
        c = self.connect()
        c.sendall(b"end too early\n")        # before "output 1": not delivered
        c.sendall(b"output 1\nend shell grab\n\nfuture message\n")
        self.pump()
        self.assertEqual(self.lines, ["end shell grab", "future message"])
        c.close()

    def test_most_recent_ready_client_wins(self):
        c1, c2 = self.connect(), self.connect()
        for c in (c1, c2):
            c.sendall(b"output 1\n")
        self.pump()
        self.assertIs(self.server.target(), self.server.clients[-1])
        c1.close()
        c2.close()

    def test_other_uid_gets_nothing(self):
        self.server.allowed_uid = os.getuid() + 1
        c = self.connect()
        c.sendall(b"output 1\n")
        self.pump()
        self.assertIsNone(self.server.target())
        c.close()

    def test_disconnect_is_reported(self):
        c = self.connect()
        c.sendall(b"output 1\n")
        self.pump()
        client = self.server.target()
        c.close()
        self.pump()
        self.assertEqual(self.lost, [client])
        self.assertIsNone(self.server.target())

    def test_client_that_stops_reading_is_dropped(self):
        c = self.connect()
        c.sendall(b"output 1\n")
        self.pump()
        client = self.server.target()
        line = velocity_line(12345.678, 12345.678)
        with self.assertLogs("buttery_smooth", "WARNING"):
            while self.server.send(client, line):   # never read on the client side
                pass
        self.assertEqual(self.lost, [client])
        c.close()

    def test_second_server_refuses_to_start(self):
        other = OutputServer(self.sel, os.getuid(), lambda c: None, self.path)
        with self.assertRaises(RuntimeError):
            other.open()

    def test_stale_socket_is_replaced_and_close_removes_it(self):
        self.server.close()
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(self.path))       # bound but not listening: like after a crash
        stale.close()
        self.server.open()
        self.connect().close()
        self.server.close()
        self.assertFalse(self.path.exists())
        self.server.open()               # tearDown closes it again


if __name__ == "__main__":
    unittest.main()
