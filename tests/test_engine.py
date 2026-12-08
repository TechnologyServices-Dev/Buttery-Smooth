# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buttery_smooth.codes import (
    BTN_LEFT, BTN_MIDDLE, BTN_RIGHT, EV_KEY, EV_MSC, EV_REL, EV_SYN, MSC_SCAN,
    REL_HWHEEL_HI_RES, REL_WHEEL, REL_WHEEL_HI_RES, REL_X, REL_Y, SYN_DROPPED, SYN_REPORT,
)
from buttery_smooth.config import AxisConfig, Config
from buttery_smooth.emitter import PX_PER_NOTCH
from buttery_smooth.engine import SYN, Engine, StateChange
from buttery_smooth.state import Change

S = (EV_SYN, SYN_REPORT, 0)


def press(btn, scan=None):
    pre = [(EV_MSC, MSC_SCAN, scan)] if scan is not None else []
    return pre + [(EV_KEY, btn, 1), S]


def release(btn):
    return [(EV_KEY, btn, 0), S]


def move(dx, dy):
    return [(EV_REL, REL_X, dx), (EV_REL, REL_Y, dy), S]


def wheel(notches=1):
    return [(EV_REL, REL_WHEEL_HI_RES, 120 * notches), (EV_REL, REL_WHEEL, notches), S]


A, B = "mouse-a", "mouse-b"
AXIS = AxisConfig(dead_zone=10, range=100, max_speed=12 * PX_PER_NOTCH, exponent=1)  # 12 notches/s


class EngineTests(unittest.TestCase):
    def engine(self, **kw):
        kw.setdefault("vertical", AXIS)
        kw.setdefault("horizontal", AXIS)
        return Engine(Config(**kw))

    def test_idle_forwards_untouched(self):
        e = self.engine()
        frames = move(3, -2) + press(BTN_LEFT, 0x90001) + release(BTN_LEFT) + wheel()
        self.assertEqual(e.process(A, frames), frames)

    def test_partial_frame_waits_for_syn(self):
        e = self.engine()
        self.assertEqual(e.process(A, [(EV_REL, REL_X, 1)]), [])
        self.assertEqual(e.process(A, [S]), [(EV_REL, REL_X, 1), S])

    def test_syn_dropped_discards_frame(self):
        e = self.engine()
        out = e.process(A, [(EV_REL, REL_X, 1), (EV_SYN, SYN_DROPPED, 0), (EV_REL, REL_Y, 5), S]
                        + move(1, 1))
        self.assertEqual(out, move(1, 1))

    def test_middle_click_toggles_and_is_never_forwarded(self):
        e = self.engine()
        self.assertEqual(e.process(A, press(BTN_MIDDLE, 0x90003)), [])  # scan code dropped too
        self.assertTrue(e.active)
        self.assertEqual(e.process(A, release(BTN_MIDDLE)), [])
        self.assertTrue(e.active)
        self.assertEqual([c.change for c in e.changes], [Change.STARTED])
        self.assertEqual(e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE)), [])
        self.assertFalse(e.active)

    def test_scroll_mode_freezes_cursor_and_accumulates(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        self.assertEqual(e.process(A, move(5, 40) + move(0, 20)), [])
        self.assertEqual((e.offset_x, e.offset_y), (5, 60))

    def test_offset_saturates(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        e.process(A, move(0, 1000))
        self.assertEqual(e.offset_y, 110)
        e.process(A, move(0, -100))      # back by `range` → into the dead zone
        self.assertEqual(e.velocity(), (0.0, 0.0))

    def test_sensitivity_scales_offset(self):
        e = self.engine(sensitivity=0.5)
        e.process(A, press(BTN_MIDDLE))
        e.process(A, move(10, 20))
        self.assertEqual((e.offset_x, e.offset_y), (5, 10))

    def test_offset_resets_on_each_start(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE) + move(50, 50))
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        e.process(A, press(BTN_MIDDLE))
        self.assertEqual((e.offset_x, e.offset_y), (0, 0))

    def test_motion_in_same_frame_after_exit_is_forwarded(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        out = e.process(A, [(EV_KEY, BTN_MIDDLE, 1), (EV_REL, REL_X, 4), S])
        self.assertEqual(out, [(EV_REL, REL_X, 4), S])

    def test_other_button_exits_and_press_and_release_are_swallowed(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        self.assertEqual(e.process(A, press(BTN_LEFT, 0x90001)), [])
        self.assertFalse(e.active)
        self.assertEqual(e.process(A, release(BTN_LEFT)), [])
        # The next click works normally.
        self.assertEqual(e.process(A, press(BTN_LEFT) + release(BTN_LEFT)),
                         press(BTN_LEFT) + release(BTN_LEFT))

    def test_wheel_exits_and_whole_wheel_frame_is_swallowed(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        self.assertEqual(e.process(A, wheel(-1)), [])
        self.assertFalse(e.active)
        self.assertEqual(e.process(A, wheel(1)), wheel(1))

    def test_wheel_while_held_exits_and_middle_release_swallowed(self):
        e = self.engine(activation="both")
        e.process(A, press(BTN_MIDDLE))
        e.process(A, wheel())
        self.assertFalse(e.active)
        self.assertEqual(e.process(A, release(BTN_MIDDLE)), [])
        self.assertFalse(e.active)

    def test_button_held_before_scroll_mode_releases_normally(self):
        e = self.engine()
        e.process(A, press(BTN_LEFT))                    # forwarded (drag starts)
        e.process(A, press(BTN_MIDDLE))
        self.assertEqual(e.process(A, release(BTN_LEFT)), release(BTN_LEFT))
        self.assertTrue(e.active)                     # a release doesn't exit

    def test_hold_mode(self):
        e = self.engine(activation="hold")
        e.process(A, press(BTN_MIDDLE))
        self.assertTrue(e.active)
        e.process(A, release(BTN_MIDDLE))
        self.assertFalse(e.active)

    def test_both_mode_threshold_uses_scaled_offset(self):
        e = self.engine(activation="both", move_threshold=15)
        e.process(A, press(BTN_MIDDLE) + move(0, 30) + release(BTN_MIDDLE))
        self.assertFalse(e.active)
        e.process(A, press(BTN_MIDDLE) + move(0, 5) + release(BTN_MIDDLE))
        self.assertTrue(e.active)

    def test_disabled_forwards_everything_including_middle(self):
        e = self.engine(enabled=False)
        frames = press(BTN_MIDDLE) + move(1, 1) + release(BTN_MIDDLE) + wheel()
        self.assertEqual(e.process(A, frames), frames)
        self.assertFalse(e.active)

    def test_release_after_disable_mid_press_is_swallowed(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE))
        e.set_config(Config(enabled=False))
        self.assertFalse(e.active)
        self.assertEqual(e.process(A, release(BTN_MIDDLE)), [])

    def test_tick_emits_hires_and_legacy(self):
        e = self.engine(rate_hz=120)
        self.assertEqual(e.tick(), [])           # idle: nothing
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE) + move(0, 110))  # 12 notches/s down
        out = []
        for _ in range(120):
            out += e.tick()
        hi = sum(v for t, c, v in out if (t, c) == (EV_REL, REL_WHEEL_HI_RES))
        notches = sum(v for t, c, v in out if (t, c) == (EV_REL, REL_WHEEL))
        self.assertEqual(hi, -12 * 120)
        self.assertEqual(notches, -12)
        self.assertEqual(out[-1], SYN)

    def test_tick_horizontal(self):
        e = self.engine(rate_hz=120)
        e.process(A, press(BTN_MIDDLE) + move(110, 0))
        out = e.tick()
        self.assertIn((EV_REL, REL_HWHEEL_HI_RES, 12), out)

    def test_tick_in_dead_zone_emits_nothing(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + move(3, 3))
        self.assertEqual(e.tick(), [])

    def test_tick_catchup_is_capped(self):
        e = self.engine(rate_hz=100)
        e.process(A, press(BTN_MIDDLE) + move(0, 110))
        out = e.tick(expirations=1000)           # capped to 0.1 s = 10 ticks
        hi = sum(v for t, c, v in out if c == REL_WHEEL_HI_RES and t == EV_REL)
        self.assertEqual(hi, -12 * 120 // 10)

    def test_stop_and_changes(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE))
        e.stop("unplugged")
        self.assertEqual(e.changes, [StateChange(Change.STARTED, "middle press", A),
                                     StateChange(Change.STOPPED, "unplugged", None)])

    def test_exit_reasons_name_the_cause(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE) + press(BTN_LEFT))
        self.assertEqual(e.changes[-1], StateChange(Change.STOPPED, "BTN_LEFT pressed", A))
        e.process(A, release(BTN_LEFT) + press(BTN_MIDDLE) + release(BTN_MIDDLE) + wheel(-1))
        self.assertEqual(e.changes[-1],
                         StateChange(Change.STOPPED, "real mouse wheel: REL_WHEEL_HI_RES=-120", A))

    def test_autorepeat_of_forwarded_key_passes(self):
        e = self.engine()
        e.process(A, press(BTN_RIGHT))
        self.assertEqual(e.process(A, [(EV_KEY, BTN_RIGHT, 2), S]), [(EV_KEY, BTN_RIGHT, 2), S])

    # ---- velocity in page terms ---------------------------------------------

    def test_velocity_is_page_terms_px_per_s(self):
        e = self.engine()
        self.assertEqual(e.velocity(), (0.0, 0.0))      # idle
        e.process(A, press(BTN_MIDDLE) + move(-110, 110))
        self.assertEqual(e.velocity(), (-12 * PX_PER_NOTCH, 12 * PX_PER_NOTCH))
        self.assertEqual(e.wheel_velocities(), (-12.0, -12.0))  # REL_WHEEL<0 = down

    # ---- one scroll mode for all mice (spec §4.4) ----------------------------

    def test_any_mouse_toggles_the_one_scroll_mode(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        self.assertTrue(e.active)
        self.assertEqual(e.owner, A)
        e.process(B, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        self.assertFalse(e.active)
        self.assertIsNone(e.owner)

    def test_motion_from_every_mouse_adds_to_one_offset(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        self.assertEqual(e.process(A, move(0, 30)), [])
        self.assertEqual(e.process(B, move(5, 20)), [])  # B's cursor motion frozen too
        self.assertEqual((e.offset_x, e.offset_y), (5, 50))

    def test_other_mouse_button_or_wheel_exits(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        self.assertEqual(e.process(B, press(BTN_LEFT)), [])
        self.assertFalse(e.active)
        self.assertEqual(e.process(B, release(BTN_LEFT)), [])   # matching release swallowed
        e.process(A, press(BTN_MIDDLE) + release(BTN_MIDDLE))
        self.assertEqual(e.process(B, wheel()), [])
        self.assertFalse(e.active)

    def test_hold_mode_only_owner_release_counts(self):
        e = self.engine(activation="hold")
        e.process(A, press(BTN_MIDDLE))
        self.assertEqual(e.process(B, release(BTN_MIDDLE)), [])  # stray release: ignored
        self.assertTrue(e.active)
        e.process(A, release(BTN_MIDDLE))
        self.assertFalse(e.active)

    def test_removing_other_mouse_keeps_scroll_mode(self):
        e = self.engine()
        e.process(A, press(BTN_MIDDLE))
        e.process(B, move(1, 1))
        e.remove_source(B)
        self.assertTrue(e.active)
        e.remove_source(A, "unplugged")
        self.assertFalse(e.active)
        self.assertEqual(e.changes[-1], StateChange(Change.STOPPED, "unplugged", A))

    def test_pressed_buttons_are_tracked_per_mouse(self):
        e = self.engine()
        e.process(A, press(BTN_LEFT))
        # B never forwarded a left press, so its release is swallowed; A's is forwarded.
        self.assertEqual(e.process(B, release(BTN_LEFT)), [])
        self.assertEqual(e.process(A, release(BTN_LEFT)), release(BTN_LEFT))

    def test_frames_are_assembled_per_mouse(self):
        e = self.engine()
        self.assertEqual(e.process(A, [(EV_REL, REL_X, 1)]), [])
        self.assertEqual(e.process(B, move(2, 2)), move(2, 2))
        self.assertEqual(e.process(A, [S]), [(EV_REL, REL_X, 1), S])


if __name__ == "__main__":
    unittest.main()
