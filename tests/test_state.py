# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buttery_smooth.state import Change, Phase, ScrollState


class ToggleTests(unittest.TestCase):
    def test_press_starts_next_press_stops(self):
        s = ScrollState("toggle")
        self.assertEqual(s.middle_press(), Change.STARTED)
        self.assertTrue(s.active)
        self.assertIsNone(s.middle_release())
        self.assertEqual(s.phase, Phase.LATCHED)
        self.assertEqual(s.middle_press(), Change.STOPPED)
        self.assertIsNone(s.middle_release())
        self.assertFalse(s.active)

    def test_moving_while_held_still_latches(self):
        s = ScrollState("toggle", move_threshold=15)
        s.middle_press()
        s.note_offset(200, 0)
        s.middle_release()
        self.assertTrue(s.active)


class HoldTests(unittest.TestCase):
    def test_only_while_held(self):
        s = ScrollState("hold")
        self.assertEqual(s.middle_press(), Change.STARTED)
        self.assertEqual(s.middle_release(), Change.STOPPED)
        self.assertFalse(s.active)


class BothTests(unittest.TestCase):
    def test_click_without_moving_latches(self):
        s = ScrollState("both", move_threshold=15)
        s.middle_press()
        s.note_offset(10, 10)   # hypot ≈ 14.1, not farther than 15
        self.assertIsNone(s.middle_release())
        self.assertTrue(s.active)
        self.assertEqual(s.middle_press(), Change.STOPPED)

    def test_moving_far_while_held_is_momentary(self):
        s = ScrollState("both", move_threshold=15)
        s.middle_press()
        s.note_offset(12, 12)   # ≈ 17 > 15
        s.note_offset(0, 0)     # coming back doesn't undo it
        self.assertEqual(s.middle_release(), Change.STOPPED)

    def test_threshold_resets_each_activation(self):
        s = ScrollState("both", move_threshold=15)
        s.middle_press(); s.note_offset(50, 0); s.middle_release()
        s.middle_press(); s.middle_release()
        self.assertTrue(s.active)

    def test_motion_after_latching_does_not_count(self):
        s = ScrollState("both", move_threshold=15)
        s.middle_press(); s.middle_release()
        s.note_offset(100, 100)
        self.assertTrue(s.active)


class ExitTests(unittest.TestCase):
    def test_other_button_wheel_and_stop_exit_from_any_mode(self):
        for mode in ("toggle", "hold", "both"):
            for exit_name in ("other_button_press", "wheel", "stop"):
                with self.subTest(mode=mode, exit=exit_name):
                    s = ScrollState(mode)
                    s.middle_press()
                    self.assertEqual(getattr(s, exit_name)(), Change.STOPPED)
                    self.assertFalse(s.active)
                    # The still-held middle button's release must not restart anything.
                    self.assertIsNone(s.middle_release())
                    self.assertFalse(s.active)

    def test_exits_are_noops_when_idle(self):
        s = ScrollState()
        self.assertIsNone(s.other_button_press())
        self.assertIsNone(s.wheel())
        self.assertIsNone(s.stop())
        self.assertIsNone(s.middle_release())


if __name__ == "__main__":
    unittest.main()
