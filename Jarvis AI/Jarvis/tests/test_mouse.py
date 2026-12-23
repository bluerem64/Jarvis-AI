"""The light around the mouse, drawn off the screen."""

import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from jarvis import mouse, overlay, win
from jarvis.mouse import STYLES, Pointer

qt = QApplication.instance() or QApplication([])
load = mouse.user32.LoadCursorW
load.restype, load.argtypes = mouse.w.HANDLE, [mouse.w.HANDLE, mouse.ctypes.c_void_p]
ARROW, TEXT, HAND = (Pointer(load(None, number)) for number in (32512, 32513, 32649))
MOVING = [(-9.0 * k, 4.0 * k) for k in range(8)]


def drawn(style, pointer, background, t=1.1, trail=(), room=0):
    """The pixels around the clicking point, and what they were before."""
    half = style.reach + room
    image = QImage(2 * half, 2 * half, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(background))
    before = np.array(image.constBits(), np.int16).reshape(2 * half, 2 * half, 4)[:, :, :3].copy()
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(half, half)
    style.paint(p, pointer, t, trail)
    p.end()
    return np.array(image.constBits(), np.int16).reshape(2 * half, 2 * half, 4)[:, :, :3], before


class StylesTest(unittest.TestCase):
    def test_the_choice(self):
        self.assertEqual(next(iter(STYLES)), "halo")
        self.assertFalse({"dial", "lens"} & STYLES.keys())
        for key, style in STYLES.items():
            self.assertEqual(key, style.name.lower())
            self.assertTrue(style.note and len(style.note) <= 45)

    def test_visible_everywhere_in_any_color(self):
        for key, style in STYLES.items():
            for color in (None, "#FF0000", "#FFFF00", "#FFFFFF", "#000000", "#808080"):
                light = style(QColor(color) if color else None)
                for background in ("#FFFFFF", "#000000", "#2B4A78", "#808080"):
                    after, before = drawn(light, ARROW, background)
                    clear = (abs(after - before).max(-1) > 40).sum()
                    self.assertGreater(clear, 60, f"{key} in {color} on {background}")

    def test_stays_in_its_window(self):
        for key, style in STYLES.items():
            light = style()
            for pointer in (ARROW, TEXT, HAND):
                for t in (0, 0.4, 1.1, 2.9):
                    after, before = drawn(light, pointer, "#FFFFFF", t, MOVING if style.lingers else (), room=20)
                    outside = abs(after - before).max(-1) > 3
                    outside[20:-20, 20:-20] = False
                    self.assertFalse(outside.any(), f"{key} at {t}")

    def test_centered_on_the_whole_pointer(self):
        """Not on its tip: that looked wrong."""
        for key in ("halo", "comet", "pulse", "flow"):
            for pointer in (ARROW, HAND):
                after, before = drawn(STYLES[key](), pointer, "#FFFFFF")
                rows, columns = np.nonzero(abs(after - before).max(-1) > 25)
                middle = (columns.min() + columns.max() + 1) / 2 - 48, (rows.min() + rows.max() + 1) / 2 - 48
                reach = STYLES[key].reach - 48
                self.assertAlmostEqual(middle[0] - reach, pointer.middle.x(), delta=2.5, msg=key)
                self.assertAlmostEqual(middle[1] - reach, pointer.middle.y(), delta=2.5, msg=key)

    def test_unreadable_pointer(self):
        for style in STYLES.values():
            drawn(style(), Pointer(12345), "#FFFFFF")


class RingTest(unittest.TestCase):
    """The window that carries it. Nothing is shown."""

    def setUp(self):
        self.now, self.at, self.pointer = 100.0, (500, 400), ARROW
        for target, name, stand_in in (
            (overlay.time, "monotonic", lambda: self.now), (win, "cursor", lambda: self.at),
            (overlay.Pointer, "now", lambda: self.pointer), (overlay, "animations_on", lambda: True),
        ):
            self.enterContext(mock.patch.object(target, name, stand_in))
        self.ring = overlay.CursorRing()
        self.ring.setAttribute(overlay.Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(self.ring.timer.stop)

    def run_for(self, seconds):
        """Follows the mouse for a while, and counts how often it is painted."""
        painted = 0
        for _ in range(round(seconds / 0.016)):
            self.now += 0.016
            with mock.patch.object(self.ring, "update") as update:
                self.ring._follow()
            if update.called:
                painted += 1
                self.ring.grab()
        return painted

    def test_comes_and_goes(self):
        self.ring.set_active(True)
        self.run_for(0.5)
        self.assertTrue(self.ring.isVisible() and self.ring.windowOpacity() == 1)
        self.ring.set_active(False)
        self.run_for(0.6)
        self.assertFalse(self.ring.isVisible() or self.ring.timer.isActive())

    def test_sits_on_the_mouse(self):
        self.ring.set_active(True)
        self.at = 700, 300
        self.run_for(0.05)
        middle = self.ring.geometry().center()
        self.assertLessEqual(max(abs(middle.x() - 700), abs(middle.y() - 300)), 1)

    def test_a_style_is_tried_on(self):
        self.ring.try_on("comet", "#FF0000", seconds=2)
        self.run_for(1.5)
        self.assertEqual((self.ring.light.name, self.ring.isVisible(), self.ring.width()), ("Comet", True, 220))
        self.ring.set_active(True)  # Jarvis starts to work meanwhile, in the style he really has on
        self.run_for(1)
        self.assertEqual((self.ring.light.name, self.ring.isVisible(), self.ring.width()), ("Halo", True, 96))
        self.ring.wear("fire", "")
        self.ring.set_active(False)
        self.run_for(1)
        self.assertEqual((self.ring.light.name, self.ring.isVisible()), ("Fire", False))

    def test_paints_no_more_than_needed(self):
        self.ring.set_active(True)
        self.run_for(0.5)
        self.assertEqual(self.run_for(1), 0)  # Halo at rest
        self.ring.wear("storm", "")
        self.assertLess(self.run_for(2), 28)
        self.ring.wear("comet", "")
        self.run_for(1)
        self.assertEqual(self.run_for(1), 0)
        self.at = 520, 400
        self.assertTrue(20 < self.run_for(2) < 32)  # until its tail has caught up

    def test_no_pointer(self):
        self.ring.set_active(True)
        self.pointer = None  # as in some games
        self.assertEqual(self.run_for(0.2), 1)
        self.assertTrue(self.ring.grab().toImage().pixelColor(48, 48).alpha() == 0)


if __name__ == "__main__":
    unittest.main()
