# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buttery_smooth.config import AxisConfig, Config
from buttery_smooth.curve import axis_velocity, saturate, page_velocity

AXIS = AxisConfig(dead_zone=10, range=100, max_speed=40, exponent=2)


class AxisVelocityTests(unittest.TestCase):
    def test_dead_zone_is_zero(self):
        for off in (0, 5, 10, -10):
            self.assertEqual(axis_velocity(off, AXIS), 0.0)

    def test_quadratic(self):
        self.assertAlmostEqual(axis_velocity(60, AXIS), 40 * 0.5 ** 2)
        self.assertAlmostEqual(axis_velocity(-60, AXIS), -40 * 0.5 ** 2)

    def test_full_range_reaches_max_and_clamps(self):
        self.assertAlmostEqual(axis_velocity(110, AXIS), 40)
        self.assertAlmostEqual(axis_velocity(5000, AXIS), 40)
        self.assertAlmostEqual(axis_velocity(-5000, AXIS), -40)

    def test_linear(self):
        lin = AxisConfig(dead_zone=10, range=100, max_speed=40, exponent=1)
        self.assertAlmostEqual(axis_velocity(35, lin), 10)

    def test_flat_is_constant_beyond_dead_zone(self):
        flat = AxisConfig(dead_zone=10, range=100, max_speed=40, exponent=0)
        self.assertEqual(axis_velocity(10, flat), 0)
        self.assertAlmostEqual(axis_velocity(10.5, flat), 40)
        self.assertAlmostEqual(axis_velocity(-80, flat), -40)

    def test_disabled_axis(self):
        off = AxisConfig(enabled=False)
        self.assertEqual(axis_velocity(200, off), 0)

    def test_saturate(self):
        self.assertEqual(saturate(500, 110), 110)
        self.assertEqual(saturate(-500, 110), -110)
        self.assertEqual(saturate(3, 110), 3)


class DirectionTests(unittest.TestCase):
    def setUp(self):
        self.base = Config(vertical=AXIS, horizontal=AXIS)

    def test_same_direction_defaults(self):
        # Mouse down (REL_Y > 0) → page scrolls down → vy positive (page terms).
        self.assertEqual(page_velocity(0, 110, self.base), (0, 40))
        # Mouse right → scroll right → vx positive; up/left negative.
        self.assertEqual(page_velocity(110, 0, self.base), (40, 0))
        self.assertEqual(page_velocity(-110, -110, self.base), (-40, -40))

    def test_invert_each_axis(self):
        inv = AxisConfig(dead_zone=10, range=100, max_speed=40, exponent=2, invert=True)
        cfg = Config(link_axes=False, vertical=inv, horizontal=AXIS)
        self.assertEqual(page_velocity(110, 110, cfg), (40, -40))
        cfg = Config(link_axes=False, vertical=AXIS, horizontal=inv)
        self.assertEqual(page_velocity(110, 110, cfg), (-40, 40))

    def test_no_negative_zero(self):
        inv = AxisConfig(invert=True)
        vx, vy = page_velocity(0, 0, Config(vertical=inv))
        self.assertEqual(str(vx) + str(vy), "0.00.0")

    def test_link_axes_uses_vertical_settings(self):
        slow = AxisConfig(dead_zone=10, range=100, max_speed=5, exponent=1)
        cfg = Config(link_axes=True, vertical=slow, horizontal=AXIS)
        vx, _ = page_velocity(110, 0, cfg)
        self.assertAlmostEqual(vx, 5)

    def test_axis_snap(self):
        cfg = Config(axis_snap=True, vertical=AXIS, horizontal=AXIS)
        vx, vy = page_velocity(100, 40, cfg)   # x dominates (≥ 2×)
        self.assertNotEqual(vx, 0)
        self.assertEqual(vy, 0)
        vx, vy = page_velocity(-30, -90, cfg)  # y dominates
        self.assertEqual(vx, 0)
        self.assertNotEqual(vy, 0)
        vx, vy = page_velocity(80, 60, cfg)    # neither: diagonal
        self.assertNotEqual(vx, 0)
        self.assertNotEqual(vy, 0)

    def test_no_snap_keeps_both(self):
        vx, vy = page_velocity(100, 40, self.base)
        self.assertNotEqual(vx, 0)
        self.assertNotEqual(vy, 0)

    def test_slowest_speed_starts_near_zero(self):
        # Default curve: just outside the dead zone the speed is far below 1 px/s.
        vx, vy = page_velocity(0, 11, Config())
        self.assertGreater(vy, 0)
        self.assertLess(vy, 0.01)

if __name__ == "__main__":
    unittest.main()
