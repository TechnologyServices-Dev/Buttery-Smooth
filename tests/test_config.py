# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from pathlib import Path

from buttery_smooth.config import AxisConfig, Config, ConfigError, load, loads

REPO = Path(__file__).resolve().parent.parent


class ConfigTests(unittest.TestCase):
    def test_shipped_default_matches_builtin_defaults(self):
        cfg, warnings = load(REPO / "config" / "default.toml")
        self.assertEqual(cfg, Config())
        self.assertEqual(warnings, [])

    def test_empty_file_gives_defaults(self):
        self.assertEqual(loads("")[0], Config())

    def test_partial_axis_table_keeps_other_defaults(self):
        cfg, _ = loads("[vertical]\nmax_speed = 10\n")
        self.assertEqual(cfg.vertical, AxisConfig(max_speed=10.0))

    def test_link_axes_uses_vertical_for_both(self):
        cfg, warnings = loads("link_axes = true\n[vertical]\nrange = 100\n[horizontal]\nrange = 500\n")
        self.assertEqual(cfg.effective_horizontal.range, 100)
        self.assertTrue(any("ignored" in w for w in warnings))

    def test_unlinked_axes_are_separate(self):
        cfg, _ = loads("link_axes = false\n[horizontal]\nrange = 500\n")
        self.assertEqual(cfg.effective_horizontal.range, 500)
        self.assertEqual(cfg.effective_vertical.range, 300)

    def test_limit(self):
        self.assertEqual(AxisConfig(dead_zone=10, range=300).limit, 310)

    def test_rejects(self):
        bad = [
            'activation = "sometimes"',
            "rate_hz = 59", "rate_hz = 501", "rate_hz = 120.5", "rate_hz = true",
            "sensitivity = 0", "enabled = 1", 'devices = "mouse"', 'devices = [1]',
            "max_sped = 3",                       # typo → unknown key
            "[vertical]\nrange = 0", "[vertical]\ndead_zone = -1",
            "[vertical]\nexponent = -0.5", "[vertical]\nmax_speed = \"fast\"",
            "[vertical]\nspeed = 1", "vertical = 3",
            "this is not toml",
        ]
        for text in bad:
            with self.subTest(text=text), self.assertRaises(ConfigError):
                loads(text)

    def test_accepts_rate_bounds(self):
        self.assertEqual(loads("rate_hz = 60")[0].rate_hz, 60)
        self.assertEqual(loads("rate_hz = 500")[0].rate_hz, 500)

    def test_ctrl_option_warns(self):
        _, warnings = loads("pass_through_with_ctrl = true")
        self.assertTrue(any("not implemented" in w for w in warnings))

    def test_missing_file(self):
        with self.assertRaises(ConfigError):
            load(REPO / "does-not-exist.toml")


if __name__ == "__main__":
    unittest.main()
