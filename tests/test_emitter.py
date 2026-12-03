# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buttery_smooth.emitter import AxisEmitter


def run(em, velocity, rate, seconds):
    hi = notches = 0
    for _ in range(round(rate * seconds)):
        h, n = em.step(velocity, rate)
        hi += h
        notches += n
    return hi, notches


class EmitterTests(unittest.TestCase):
    def test_one_notch_per_second_is_exact_at_any_rate(self):
        for rate in (60, 120, 144, 250, 500):
            with self.subTest(rate=rate):
                hi, n = run(AxisEmitter(), 1.0, rate, 10)
                self.assertEqual(hi, 1200)
                self.assertEqual(n, 10)

    def test_slow_speed_keeps_fraction(self):
        # 0.1 notch/s at 500 Hz = 0.024 hi-res units per tick.
        hi, n = run(AxisEmitter(), 0.1, 500, 10)
        self.assertEqual(hi, 120)
        self.assertEqual(n, 1)

    def test_negative(self):
        hi, n = run(AxisEmitter(), -3.0, 120, 2)
        self.assertEqual(hi, -720)
        self.assertEqual(n, -6)

    def test_legacy_notch_on_crossing(self):
        em = AxisEmitter()
        self.assertEqual(em.step(119, 120), (119, 0))
        self.assertEqual(em.step(1, 120), (1, 1))
        self.assertEqual(em.legacy, 0)

    def test_direction_flip_resets_legacy_remainder(self):
        em = AxisEmitter()
        em.step(100, 120)                 # +100 pending toward a notch
        self.assertEqual(em.step(-20, 120), (-20, 0))
        self.assertEqual(em.legacy, -20)  # the +100 was discarded
        self.assertEqual(em.step(-100, 120), (-100, -1))

    def test_catchup_ticks(self):
        em = AxisEmitter()
        self.assertEqual(em.step(1.0, 120, ticks=120), (120, 1))

    def test_zero_velocity_emits_nothing(self):
        self.assertEqual(run(AxisEmitter(), 0.0, 120, 1), (0, 0))

    def test_reset(self):
        em = AxisEmitter()
        em.step(0.5, 120)
        em.step(100, 120)
        em.reset()
        self.assertEqual((em.fraction, em.legacy), (0.0, 0))


if __name__ == "__main__":
    unittest.main()
