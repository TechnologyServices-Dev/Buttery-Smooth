# SPDX-License-Identifier: GPL-3.0-or-later
import os
import unittest

from buttery_smooth.codes import EV_KEY, EV_REL, EV_SYN, REL_HWHEEL, REL_WHEEL, REL_X, REL_Y
from buttery_smooth.devices import MouseInfo, classify, matches
from buttery_smooth.vdev import build_capabilities, read_events, virtual_name, write_events

MOUSE = {"ID_INPUT": "1", "ID_INPUT_MOUSE": "1"}


class ClassifyTests(unittest.TestCase):
    def test_plain_mouse(self):
        self.assertIsNone(classify(MOUSE, "Some Mouse"))

    def test_skips(self):
        for prop in ("ID_INPUT_TOUCHPAD", "ID_INPUT_KEYBOARD", "ID_INPUT_TABLET",
                     "ID_INPUT_JOYSTICK", "ID_INPUT_POINTINGSTICK"):
            with self.subTest(prop=prop):
                self.assertIsNotNone(classify({**MOUSE, prop: "1"}, "x"))

    def test_trackball_is_a_mouse(self):
        self.assertIsNone(classify({**MOUSE, "ID_INPUT_TRACKBALL": "1"}, "x"))

    def test_not_a_mouse(self):
        self.assertIsNotNone(classify({"ID_INPUT_KEYBOARD": "1"}, "kbd"))

    def test_own_virtual_device(self):
        self.assertIsNotNone(classify(MOUSE, virtual_name("Some Mouse")))


class MatchTests(unittest.TestCase):
    info = MouseInfo("/dev/input/event4", "Compx 2.4G Receiver Mouse", 0x25A7, 0xFA61)

    def test_empty_matches_all(self):
        self.assertTrue(matches([], self.info))

    def test_by_name_path_and_id(self):
        for sel in ("Compx 2.4G Receiver Mouse", "/dev/input/event4", "25a7:fa61", "25A7:FA61"):
            with self.subTest(sel=sel):
                self.assertTrue(matches([sel], self.info))

    def test_no_partial_name(self):
        self.assertFalse(matches(["Compx"], self.info))


class VdevTests(unittest.TestCase):
    def test_capabilities_add_wheels_drop_syn(self):
        caps = build_capabilities({EV_SYN: [0, 1, 2], EV_KEY: [272, 273, 274],
                                   EV_REL: [REL_X, REL_Y, REL_WHEEL]})
        self.assertNotIn(EV_SYN, caps)
        self.assertEqual(caps[EV_KEY], [272, 273, 274])
        self.assertEqual(caps[EV_REL], [0, 1, 6, 8, 11, 12])

    def test_capabilities_without_rel(self):
        self.assertIn(REL_HWHEEL, build_capabilities({EV_KEY: [272]})[EV_REL])

    def test_virtual_name_fits_uinput_limit(self):
        self.assertLess(len(virtual_name("x" * 200).encode()), 80)

    def test_raw_event_roundtrip(self):
        r, w = os.pipe()
        os.set_blocking(r, False)
        try:
            events = [(EV_REL, REL_X, -5), (EV_REL, REL_Y, 7), (EV_SYN, 0, 0)]
            write_events(w, events)
            self.assertEqual(read_events(r), events)
            self.assertEqual(read_events(r), [])   # nothing pending: no blocking
        finally:
            os.close(r)
            os.close(w)


if __name__ == "__main__":
    unittest.main()
