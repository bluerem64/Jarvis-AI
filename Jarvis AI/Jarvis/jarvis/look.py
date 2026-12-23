"""Colour, type and motion shared by everything Jarvis draws."""

import ctypes
import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter

ACCENT = QColor("#6FD3FF")
INK = QColor("#0B1216")
DARK = "#EAF2F5", "#11181D"  # text and tint, over most things
BRIGHT = "#0D1519", "#F6FAFC"  # and over bright pages

ICONS = ["Segoe Fluent Icons", "Segoe MDL2 Assets"]
TEXT = ["Segoe UI Variable Text", "Segoe UI"]
DISPLAY = ["Segoe UI Variable Display", "Segoe UI"]
CODE = ["Cascadia Mono", "Consolas"]

CONTRAST = 4.6  # a hair above WCAG AA, to absorb rounding


def font(size: float, weight: int = 400, families: list[str] = TEXT) -> QFont:
    f = QFont(families)
    f.setPixelSize(round(size))
    f.setWeight(QFont.Weight(weight))
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def animations_on() -> bool:
    """The "Animation effects" switch in Windows' accessibility settings."""
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(on.value)


# --- colour -------------------------------------------------------------------

def mix(a: QColor, b: QColor, amount: float) -> QColor:
    return QColor(*(round(x + (y - x) * amount) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3])))


def fade(color: QColor, alpha: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def luminance(color: QColor) -> float:
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color.getRgbF()[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: QColor, b: QColor) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class Look:
    """The person's two colours, turned into a tint and text that can always be read on it.

    The glass keeps its own brightness on the far side of `limit`, whatever is behind it, so `soft`, the
    faintest text there is, never drops below the contrast it needs.
    """

    def __init__(self, text: str, background: str) -> None:
        self.text, self.tint = QColor(text), QColor(background)
        self.dark = luminance(self.text) >= luminance(self.tint)
        far = QColor("white" if self.dark else "black")
        while True:
            self.soft = mix(self.text, self.tint, 0.1)
            edge = luminance(self.soft) + 0.05
            self.limit = edge / CONTRAST - 0.05 if self.dark else edge * CONTRAST - 0.05
            if (self.limit >= 0.05 if self.dark else self.limit <= 0.72) or self.text == far:
                break
            nearer = mix(self.text, far, 0.12)
            self.text = far if nearer == self.text else nearer
        if self.dark:
            self.listen = [QColor(c) for c in ("#A6ECFF", "#7FB6FF", "#B9A6FF", "#FFC2DC")]
            self.speak = [QColor(c) for c in ("#FFE3B4", "#FFC36B", "#FFF1DA", "#FFD08A")]
            self.warm = QColor("#FFC97A")
        else:
            self.listen = [QColor(c) for c in ("#0090C4", "#2C69F5", "#7B4DF0", "#D9428F")]
            self.speak = [QColor(c) for c in ("#B06A00", "#D08212", "#8C5200", "#C07710")]
            self.warm = QColor("#8C5200")

    def ink(self, alpha: float) -> QColor:
        """The text colour as a wash, for hovers, hairlines and fills on the glass."""
        return fade(self.text, alpha)


# --- motion -------------------------------------------------------------------

def smooth(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def ease_out(t: float) -> float:
    return 1 - (1 - max(0.0, min(1.0, t))) ** 3


class Spring:
    """A value that glides to its target without overshooting. `rate` is how eager it is, per second;
    within `close` it has arrived."""

    def __init__(self, value: float = 0.0, rate: float = 18.0, close: float = 0.004) -> None:
        self.value = self.target = value
        self.speed, self.rate, self.close = 0.0, rate, close

    def jump(self, value: float) -> None:
        self.value, self.target, self.speed = value, value, 0.0

    def step(self, dt: float) -> bool:
        """True while it is still moving."""
        gap, decay = self.value - self.target, math.exp(-self.rate * dt)
        push = self.speed + self.rate * gap
        self.value = self.target + (gap + push * dt) * decay
        self.speed = (self.speed - self.rate * push * dt) * decay
        if abs(self.value - self.target) < self.close and abs(self.speed) < self.close * self.rate:
            self.jump(self.target)
            return False
        return True


# --- drawing --------------------------------------------------------------------

def draw_glyph(p: QPainter, rect: QRectF, glyph: str, size: float, color: QColor) -> None:
    p.setFont(font(size, 400, ICONS))
    p.setPen(color)
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, glyph)

