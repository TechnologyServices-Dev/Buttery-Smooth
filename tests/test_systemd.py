# SPDX-License-Identifier: GPL-3.0-or-later
"""Phase 2: systemd notifications, per-user config, following the active user."""
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from buttery_smooth.config import Config
from buttery_smooth.sdnotify import Notifier
from buttery_smooth.service import Service, user_config_path


class NotifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "notify")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(self.path)
        self.sock.settimeout(1)

    def tearDown(self):
        self.sock.close()
        self.tmp.cleanup()

    def recv(self) -> str:
        return self.sock.recv(4096).decode()

    def test_messages(self):
        n = Notifier({"NOTIFY_SOCKET": self.path})
        self.assertTrue(n.enabled)
        n.ready("1 mouse")
        self.assertEqual(self.recv(), "READY=1\nSTATUS=1 mouse")
        n.ready()
        self.assertEqual(self.recv(), "READY=1")
        n.watchdog()
        self.assertEqual(self.recv(), "WATCHDOG=1")
        n.status("waiting for a mouse")
        self.assertEqual(self.recv(), "STATUS=waiting for a mouse")
        n.stopping()
        self.assertEqual(self.recv(), "STOPPING=1")
        n.close()

    def test_abstract_address(self):
        name = f"buttery-smooth-test-{os.getpid()}"
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.bind("\0" + name)
            s.settimeout(1)
            n = Notifier({"NOTIFY_SOCKET": "@" + name})
            n.watchdog()
            self.assertEqual(s.recv(100), b"WATCHDOG=1")
            n.close()

    def test_outside_systemd_does_nothing(self):
        n = Notifier({})
        self.assertFalse(n.enabled)
        self.assertIsNone(n.watchdog_interval)
        n.ready("x")   # no error
        n.watchdog()

    def test_unreachable_socket_is_not_an_error(self):
        n = Notifier({"NOTIFY_SOCKET": os.path.join(self.tmp.name, "missing")})
        n.ready()
        n.close()

    def test_watchdog_interval_is_half_the_timeout(self):
        self.assertEqual(Notifier({"WATCHDOG_USEC": "3000000"}).watchdog_interval, 1.5)
        mine = str(os.getpid())
        self.assertEqual(Notifier({"WATCHDOG_USEC": "3000000", "WATCHDOG_PID": mine})
                         .watchdog_interval, 1.5)
        # Meant for another process (e.g. a parent shell script): not ours to ping.
        self.assertIsNone(Notifier({"WATCHDOG_USEC": "3000000", "WATCHDOG_PID": "1"})
                          .watchdog_interval)
        self.assertIsNone(Notifier({"WATCHDOG_USEC": "nonsense"}).watchdog_interval)


class UserConfigPathTests(unittest.TestCase):
    def test_only_existing_files(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            self.assertIsNone(user_config_path(state, 1000))
            (state / "users").mkdir()
            (state / "users" / "1000.toml").write_text("")
            self.assertEqual(user_config_path(state, 1000), state / "users" / "1000.toml")
            self.assertIsNone(user_config_path(state, 1001))
            self.assertIsNone(user_config_path(state, None))
            self.assertIsNone(user_config_path(None, 1000))


class FakeServer:
    allowed_uid = -1


class ActiveUserTests(unittest.TestCase):
    """The service follows the active user on seat0 (spec §4.8, §4.9)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.system = root / "config.toml"
        self.system.write_text("[vertical]\nmax_speed = 15000.0\n")
        self.state = root / "state"
        (self.state / "users").mkdir(parents=True)
        self.mine = self.state / "users" / "1000.toml"
        self.mine.write_text("[vertical]\nmax_speed = 5000.0\n")
        with mock.patch.dict(os.environ, {"STATE_DIRECTORY": str(self.state)}):
            self.service = Service(Config(), self.system, None, dry_run=True, timeout=None)
        self.service.server = FakeServer()
        self.addCleanup(self.service.sel.close)

    def tearDown(self):
        self.tmp.cleanup()

    def test_switches_config_and_output_owner(self):
        s = self.service
        with self.assertLogs("buttery_smooth", "INFO"):
            s._set_active_user(1000, initial=True)
        self.assertEqual(s.config_path, self.mine)
        self.assertEqual(s.cfg.vertical.max_speed, 5000.0)
        self.assertEqual(s.server.allowed_uid, 1000)

        with self.assertLogs("buttery_smooth", "INFO"):
            s._set_active_user(1001)          # no settings of their own
        self.assertEqual(s.config_path, self.system)
        self.assertEqual(s.cfg.vertical.max_speed, 15000.0)
        self.assertEqual(s.server.allowed_uid, 1001)

        with self.assertLogs("buttery_smooth", "INFO"):
            s._set_active_user(None)          # login screen, or nobody
        self.assertEqual(s.server.allowed_uid, -1)
        self.assertEqual(s.config_path, self.system)

    def test_sighup_picks_up_newly_saved_user_settings(self):
        s = self.service
        self.mine.unlink()
        with self.assertLogs("buttery_smooth", "INFO"):
            s._set_active_user(1000, initial=True)
        self.assertEqual(s.config_path, self.system)
        self.mine.write_text("[vertical]\nmax_speed = 7000.0\n")
        with self.assertLogs("buttery_smooth", "INFO"), \
                mock.patch.object(s, "_sync_devices"):
            s._reload(context=None)
        self.assertEqual(s.config_path, self.mine)
        self.assertEqual(s.cfg.vertical.max_speed, 7000.0)


if __name__ == "__main__":
    unittest.main()
