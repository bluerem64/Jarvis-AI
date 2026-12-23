"""The glass must be clear, and the words on it readable, whatever is behind it."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage

from jarvis.glass import PAD, TO_LIGHT, WEIGHTS, Pane, Spot
from jarvis.look import BRIGHT, DARK, Look, luminance

WIDTH, HEIGHT = 640, 200
WORDS = QRectF(40, 60, 260, 24)
EMPTY = slice(60, 140), slice(400, 600)  # rows and columns far from the words and from the rim


def scenes() -> dict[str, np.ndarray]:
    high, wide = HEIGHT + 2 * PAD, WIDTH + 2 * PAD
    stripes = np.zeros((high, wide, 3), np.uint8)
    stripes[:, np.arange(wide) // 40 % 2 == 0] = 255
    noise = np.random.default_rng(1).integers(0, 256, (high // 8 + 1, wide // 8 + 1, 3), np.uint8)
    return {"white": np.full((high, wide, 3), 255, np.uint8), "black": np.zeros((high, wide, 3), np.uint8),
            "stripes": stripes, "colours": noise.repeat(8, 0).repeat(8, 1)[:high, :wide]}


def glass(shot: np.ndarray, look: Look) -> np.ndarray:
    pane = Pane(shot, Spot(0, 0, WIDTH, HEIGHT, 1.0, 6, 0.08), look)
    image = pane.image(WIDTH, HEIGHT, 26, [WORDS]).convertToFormat(QImage.Format.Format_RGB32)
    cells = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4)[:, :, :3]
    return cells.repeat(2, 0).repeat(2, 1)


class GlassTest(unittest.TestCase):
    def test_words_can_be_read_over_anything(self):
        for colors in (DARK, BRIGHT, ("#FFFFFF", "#000000"), ("#FF0000", "#000000"), ("#808080", "#808080"),
                       ("#00FF88", "#FF00FF"), ("#123456", "#FFEEDD")):
            look = Look(*colors)
            text = luminance(QColor(look.soft))
            for name, shot in scenes().items():
                with self.subTest(colors=colors, behind=name):
                    behind = TO_LIGHT[glass(shot, look)[60:84, 40:300]] @ WEIGHTS
                    contrast = (np.maximum(behind, text) + 0.05) / (np.minimum(behind, text) + 0.05)
                    self.assertGreaterEqual(contrast.min(), 4.5)

    def test_clear_where_there_are_no_words(self):
        for colors, behind in ((BRIGHT, "white"), (DARK, "black"), (DARK, "colours"), (BRIGHT, "stripes")):
            with self.subTest(colors=colors, behind=behind):
                shot = scenes()[behind]
                seen = glass(shot, Look(*colors))[EMPTY].astype(float)
                real = shot[PAD:-PAD, PAD:-PAD][EMPTY].astype(float)
                self.assertLess(np.abs(seen.mean((0, 1)) - real.mean((0, 1))).max(), 55)
                if real.std() > 1:  # most of what is there can still be told apart
                    self.assertGreater(seen.std() / real.std(), 0.55)

    def test_dark_screens_keep_their_own_colour_behind_words(self):
        shot = np.full((HEIGHT + 2 * PAD, WIDTH + 2 * PAD, 3), (60, 40, 20), np.uint8)
        seen = glass(shot, Look(*DARK)).astype(int)
        self.assertLess(abs(seen[60:84, 40:300].mean() - seen[EMPTY].mean()), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
