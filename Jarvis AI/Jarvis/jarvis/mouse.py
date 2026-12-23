"""The light around the mouse while Jarvis holds it, in nine styles.

    style = STYLES["halo"](color)               # a QColor, or None for the style's own colors
    style.paint(p, Pointer.now(), t, trail)     # p's origin is the point that clicks

Windows draws the pointer itself on top. Pictures are drawn once and kept, so a frame is only a few small copies.
"""
import ctypes
import math
import random
import time
from ctypes import wintypes as w

import numpy as np
from PIL import Image, ImageFilter
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QConicalGradient, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient,
)

WHITE, BLUE = QColor("white"), QColor("#1C7DFF")
SIRI = ("#FF4F9A", "#B45CFF", "#4C6BFF", "#2CC8FF", "#5EE6D0", "#FF4F9A")
SPECTRUM = ("#FF3B5C", "#FF8A00", "#12B76A", "#00A3FF", "#8B5CFF", "#FF3B5C")

user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
user32.GetIconInfo.argtypes = [w.HANDLE, ctypes.c_void_p]
user32.DrawIconEx.argtypes = [
    w.HDC, ctypes.c_int, ctypes.c_int, w.HANDLE, ctypes.c_int, ctypes.c_int, w.UINT, w.HANDLE, w.UINT]
gdi32.CreateCompatibleDC.restype, gdi32.CreateCompatibleDC.argtypes = w.HDC, [w.HDC]
gdi32.CreateDIBSection.restype = w.HBITMAP
gdi32.CreateDIBSection.argtypes = [w.HDC, ctypes.c_void_p, w.UINT, ctypes.c_void_p, w.HANDLE, w.DWORD]
gdi32.SelectObject.restype, gdi32.SelectObject.argtypes = w.HANDLE, [w.HDC, w.HANDLE]
gdi32.DeleteObject.argtypes, gdi32.DeleteDC.argtypes = [w.HANDLE], [w.HDC]
gdi32.GetObjectW.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p]


class _CursorInfo(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("handle", w.HANDLE), ("at", w.POINT)]


class _IconInfo(ctypes.Structure):
    _fields_ = [("icon", w.BOOL), ("x", w.DWORD), ("y", w.DWORD), ("mask", w.HBITMAP), ("color", w.HBITMAP)]


# --- the pointer ------------------------------------------------------------------


class Pointer:
    """The shape of a Windows pointer, the point in it that clicks, and the middle of what one sees of it."""

    _known: dict[int, tuple["Pointer", float]] = {}

    def __init__(self, handle: int, scale: float = 1.0) -> None:
        self.scale = scale  # pixels of its picture per logical pixel
        self.seen, hot = _read(handle)
        rows, columns = np.nonzero(self.seen > 60)
        if not rows.size:  # no picture to go by: light up around a dot where it clicks
            y, x = np.mgrid[:33, :33] - 16
            self.seen, hot = np.where(np.hypot(x, y) < 5, 255, 0).astype(np.uint8), (16, 16)
            rows, columns = np.nonzero(self.seen)
        self.key = hash((self.seen.tobytes(), self.seen.shape, hot, scale))
        self.hot = QPointF(*hot) / scale
        self.middle = QPointF(columns.min() + columns.max() + 1, rows.min() + rows.max() + 1) / (2 * scale) - self.hot

    @classmethod
    def now(cls) -> "Pointer | None":
        """What Windows shows at this moment. None if it shows no pointer, as in some full-screen games."""
        info = _CursorInfo(size=ctypes.sizeof(_CursorInfo))
        if not user32.GetCursorInfo(ctypes.byref(info)) or not info.flags & 1 or not info.handle:
            return None
        pointer, read_at = cls._known.get(info.handle, (None, 0.0))
        if not pointer or time.monotonic() - read_at > 10:  # programs come and go, and Windows reuses the numbers
            pointer = cls(info.handle, user32.GetDpiForSystem() / 96 or 1.0)
            cls._known.pop(info.handle, None)
            cls._known[info.handle] = pointer, time.monotonic()
            if len(cls._known) > 32:
                del cls._known[next(iter(cls._known))]
        return pointer


def _read(handle: int) -> tuple[np.ndarray, tuple[int, int]]:
    """How solid each pixel of a pointer is, 0 to 255, and the point that clicks. All 0 if it can't be read."""
    icon, size = _IconInfo(), np.zeros(8, np.int32)
    if not user32.GetIconInfo(handle, ctypes.byref(icon)):
        return np.zeros((1, 1), np.uint8), (0, 0)
    gdi32.GetObjectW(icon.color or icon.mask, 32, size.ctypes.data)
    wide, high = int(size[1]), abs(int(size[2])) // (1 if icon.color else 2)  # two masks above each other
    for bitmap in (icon.mask, icon.color):
        if bitmap:
            gdi32.DeleteObject(bitmap)
    dark, light = _drawn(handle, wide, high, 0), _drawn(handle, wide, high, 255)
    if dark is None or light is None:
        return np.zeros((1, 1), np.uint8), (0, 0)
    turned = (light < dark - 8).all(-1)  # the text pointer turns its background around
    return np.where(turned, 255, 255 - (light - dark).clip(0, 255).max(-1)).astype(np.uint8), (icon.x, icon.y)


def _drawn(handle: int, wide: int, high: int, back: int) -> np.ndarray | None:
    header = np.array([40, wide, -high, 1 | 32 << 16, 0, 0, 0, 0, 0, 0], np.int32)
    bits, dc = ctypes.c_void_p(), gdi32.CreateCompatibleDC(None)
    bitmap = gdi32.CreateDIBSection(dc, header.ctypes.data, 0, ctypes.byref(bits), None, 0)
    out = None
    if bitmap and bits:
        old = gdi32.SelectObject(dc, bitmap)
        view = np.ctypeslib.as_array(ctypes.cast(bits, ctypes.POINTER(ctypes.c_uint8)), (high, wide, 4))
        view[:] = back
        user32.DrawIconEx(dc, 0, 0, handle, wide, high, 0, None, 3)
        gdi32.GdiFlush()
        out = view[:, :, :3].astype(np.int16)
        gdi32.SelectObject(dc, old)
    if bitmap:
        gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(dc)
    return out


# --- light ------------------------------------------------------------------------


def tone(color: QColor | str, alpha: float) -> QColor:
    color = QColor(color)
    color.setAlphaF(max(0.0, min(1.0, alpha)))
    return color


def mix(a: QColor, b: QColor, part: float) -> QColor:
    return QColor.fromRgbF(*(x + (y - x) * part for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


def core_and_glow(color: QColor) -> tuple[QColor, QColor]:
    """A line and the light around it, one bright and one deep, so that any background shows one of them."""
    r, g, b = (c ** 2.2 for c in color.getRgbF()[:3])
    bright = 0.21 * r + 0.72 * g + 0.07 * b
    if bright > 0.4:
        return QColor(color), mix(color, QColor("#04101F"), 0.68)
    if bright < 0.04:
        return QColor(color), mix(color, WHITE, 0.72)
    return mix(color, WHITE, 0.85), QColor(color)


def ring(p: QPainter, color: QColor, alpha: float, r: float, spread: float) -> None:
    """Light that is strongest at `r` and fades to both sides."""
    end = r + 3 * spread
    light = QRadialGradient(QPointF(0, 0), end)
    for i in range(41):
        near = math.exp(-((i / 40 * end - r) / spread) ** 2 / 2) * min(1, (40 - i) / 4)
        light.setColorAt(i / 40, tone(color, alpha * near))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(light)
    p.drawEllipse(QPointF(0, 0), end, end)


def dot(p: QPainter, r: float, stops) -> None:
    light = QRadialGradient(QPointF(0, 0), r)
    for at, color, alpha in stops:
        light.setColorAt(at, tone(color, alpha))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(light)
    p.drawEllipse(QPointF(0, 0), r, r)


def line(p: QPainter, path: QPainterPath, brush, width: float) -> None:
    p.setPen(QPen(QBrush(brush), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)


# --- styles -----------------------------------------------------------------------


class Style:
    name = note = ""
    reach = 48  # how far from the clicking point it draws
    alive, fps = False, 0  # whether it also moves while the pointer rests, and how often it then has to be painted
    lingers = 0.0  # seconds it still changes after the pointer has stopped
    own = WHITE, BLUE

    def __init__(self, color: QColor | None = None) -> None:
        self.color = color
        self.core, self.glow = core_and_glow(color) if color else self.own
        self._kept: dict = {}
        self._ratio = 0.0

    def paint(self, p: QPainter, pointer: Pointer, t: float, trail=()) -> None:
        """`trail`: where the pointer was, newest first, relative to where it is now."""
        raise NotImplementedError

    def picture(self, p: QPainter, key, make) -> QImage:
        """What `make(pixels per logical pixel)` returns, made the first time only."""
        ratio = round(p.transform().m11() * p.device().devicePixelRatio(), 3)
        if ratio != self._ratio or len(self._kept) > 128:
            self._kept.clear()
            self._ratio = ratio
        if key not in self._kept:
            self._kept[key] = make(ratio)
            self._kept[key].setDevicePixelRatio(ratio)
        return self._kept[key]

    def drawn(self, p: QPainter, key, half: float, draw) -> QImage:
        """What `draw` paints within `half` of its origin."""
        def make(ratio: float) -> QImage:
            side = math.ceil(2 * half * ratio)
            image = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(0)
            q = QPainter(image)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            q.scale(ratio, ratio)
            q.translate(half, half)
            draw(q)
            q.end()
            return image
        return self.picture(p, key, make)

    @staticmethod
    def put(p: QPainter, at: QPointF, image: QImage, scale: float = 1.0, alpha: float = 1.0) -> None:
        size = image.deviceIndependentSize() * scale
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setOpacity(alpha)
        p.drawImage(QRectF(at.x() - size.width() / 2, at.y() - size.height() / 2, size.width(), size.height()), image)
        p.setOpacity(1)


class Halo(Style):
    name, note = "Halo", "A hair-thin ring of light"

    def paint(self, p, pointer, t, trail=()):
        def draw(q):
            ring(q, self.glow, 0.30, 20, 5)
            ring(q, self.glow, 0.75, 20, 1.5)
            circle = QPainterPath()
            circle.addEllipse(QPointF(0, 0), 20, 20)
            line(q, circle, self.core, 1.3)
        self.put(p, pointer.middle, self.drawn(p, 0, 38, draw))


class Comet(Style):
    name, note = "Comet", "Soft light with a tail when it moves"
    reach, lingers = 110, 0.4
    TAIL, GAP = 78, 7

    def paint(self, p, pointer, t, trail=()):
        def draw(q):
            near, far = mix(self.core, self.glow, 0.25), mix(self.core, self.glow, 0.7)
            if not self.color:
                near, far = QColor("#C4ECFF"), QColor("#4FB0FF")
            dot(q, 27, ((0, self.core, .5), (.28, near, .5), (.5, far, .55), (.72, self.glow, .38), (.88, self.glow, .1),
                        (1, self.glow, 0)))
        image = self.drawn(p, 0, 28, draw)
        for at, left in reversed(list(self._tail(trail))):
            self.put(p, pointer.middle + at, image, 0.25 + 0.7 * left, 0.34 * left)
        self.put(p, pointer.middle, image)

    def _tail(self, trail):
        """Points at equal distances along the trail, and how much of the tail is left there."""
        last, length = QPointF(0, 0), 0
        for x, y in trail:
            step = math.hypot(x - last.x(), y - last.y())
            for k in range(1, int(step // self.GAP) + 1):
                length += self.GAP
                if length > self.TAIL:
                    return
                yield last + (QPointF(x, y) - last) * (self.GAP * k / step), 1 - length / (self.TAIL + 2)
            if step >= self.GAP:  # smaller steps add up first
                last = QPointF(x, y)


class Shaped(Style):
    """Light in the shape of the pointer itself."""
    PAD = 18

    def spread(self, pointer: Pointer, ratio: float, blur: float, gain: float) -> np.ndarray:
        pad = round(self.PAD * ratio)
        high, wide = (max(1, round(side * ratio / pointer.scale)) for side in pointer.seen.shape)
        mask = Image.new("L", (wide + 2 * pad, high + 2 * pad))
        mask.paste(Image.fromarray(pointer.seen).resize((wide, high), Image.Resampling.BICUBIC), (pad, pad))
        return np.clip(np.asarray(mask.filter(ImageFilter.GaussianBlur(blur * ratio)), np.float32) / 255 * gain, 0, 1)

    @staticmethod
    def layered(layers) -> QImage:
        """(strength of each pixel, color) from the lowest layer to the highest."""
        out = np.zeros((*layers[0][0].shape, 4), np.float32)
        for part, color in layers:
            part = part[..., None]
            out = out * (1 - part) + part * np.array([color.blueF(), color.greenF(), color.redF(), 1], np.float32)
        high, wide = out.shape[:2]
        data = (out * 255).astype(np.uint8).tobytes()
        return QImage(data, wide, high, wide * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()

    def corner(self, pointer: Pointer) -> QPointF:
        return -pointer.hot - QPointF(self.PAD, self.PAD)


class Aura(Shaped):
    name, note, alive, fps = "Aura", "The pointer itself lights up", True, 15
    own = QColor("#D8F3FF"), BLUE

    def paint(self, p, pointer, t, trail=()):
        image = self.picture(p, pointer.key, lambda ratio: self.layered((
            (self.spread(pointer, ratio, 5.5, 2.3) * 0.75, self.glow),
            (self.spread(pointer, ratio, 3, 3.4) * 0.9, self.glow),
            (self.spread(pointer, ratio, 1.5, 7), self.core),
        )))
        p.setOpacity(0.86 + 0.14 * math.sin(t * math.tau / 2.4))
        p.drawImage(self.corner(pointer), image)
        p.setOpacity(1)


class Flow(Style):
    name, note, alive, fps = "Flow", "Siri's colors around a soft, living edge", True, 24
    LOOP = 4  # seconds

    def __init__(self, color=None):
        super().__init__(color)
        shades = [mix(self.glow, self.core, part) for part in (0, .4, .1, .5, .2, 0)]
        self._shades = shades if color else [QColor(c) for c in SIRI]

    def paint(self, p, pointer, t, trail=()):
        step = int(t * self.fps) % (self.LOOP * self.fps)
        self.put(p, pointer.middle, self.drawn(p, step, 32, lambda q: self._draw(q, step / self.LOOP / self.fps)))

    def _draw(self, q, part):
        turn, path = part * math.tau, QPainterPath()
        for i in range(72):
            a = i / 72 * math.tau
            r = 21 + 1.5 * math.sin(2 * a + turn) + 1.1 * math.sin(3 * a - 2 * turn)
            (path.lineTo if i else path.moveTo)(r * math.cos(a), r * math.sin(a))
        path.closeSubpath()
        for width, alpha in (*((14 - k, .045 + k * .0045) for k in range(11)), (3, .8)):
            colors = QConicalGradient(QPointF(0, 0), part * 360)
            for i, color in enumerate(self._shades):
                colors.setColorAt(i / (len(self._shades) - 1), tone(color, alpha))
            line(q, path, colors, width)
        line(q, path, tone(self.core, .8), 0.9)


class Prism(Shaped):
    name, note, alive, fps = "Prism", "The pointer's outline in shifting colors", True, 20

    def __init__(self, color=None):
        super().__init__(color)
        shades = [mix(self.glow, self.core, part) for part in (0, .7, .15, .85, .3, 0)]
        self._shades = shades if color else [QColor(c) for c in SPECTRUM]

    def paint(self, p, pointer, t, trail=()):
        mask = self.picture(p, pointer.key, lambda ratio: self.layered((
            (self.spread(pointer, ratio, 4, 2.6) * 0.6, WHITE), (self.spread(pointer, ratio, 1.7, 9), WHITE))))
        if self.color:  # its shades need an edge that stands out
            p.drawImage(self.corner(pointer), self.picture(p, (pointer.key, "edge"), lambda ratio: self.layered((
                (self.spread(pointer, ratio, 2.6, 5) * 0.55, self.glow),))))
        turn = QPointF(34, 34) * (t / 3 % 1)
        colors = QLinearGradient(-turn, QPointF(34, 34) - turn)
        colors.setSpread(QLinearGradient.Spread.RepeatSpread)
        for i, color in enumerate(self._shades):
            colors.setColorAt(i / (len(self._shades) - 1), color)
        lit = QImage(mask)
        q = QPainter(lit)
        q.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        q.fillRect(QRectF(QPointF(0, 0), mask.deviceIndependentSize()), colors)
        q.end()
        p.drawImage(self.corner(pointer), lit)


class Moon(Style):
    name, note, alive, fps = "Moon", "A point of light that circles the pointer", True, 40
    STEPS = 88

    def paint(self, p, pointer, t, trail=()):
        step = int(t * self.fps) % self.STEPS
        self.put(p, pointer.middle, self.drawn(p, step, 36, lambda q: self._draw(q, step / self.STEPS * math.tau)))

    def _draw(self, q, turn):
        q.rotate(-24)
        path = QPainterPath()
        path.addEllipse(QPointF(0, 0), 26, 14)
        line(q, path, tone(self.glow, .38), 2.6)
        line(q, path, tone(self.core, .6), 0.8)
        for k in range(44, -1, -1):  # the tail first
            a, left = turn - k * 0.036, 1 - k / 45
            r = (5.2 + 4.2 * (0.5 + 0.5 * math.sin(a))) * (0.35 + 0.65 * left)  # larger where it passes in front
            q.setOpacity(0.3 * left if k else 1)
            q.save()
            q.translate(26 * math.cos(a), 14 * math.sin(a))
            dot(q, r, ((0, self.core, 1), (.28, self.core, 1), (.42, self.glow, .85), (.62, self.glow, .35),
                       (1, self.glow, 0)))
            q.restore()


class Pulse(Style):
    name, note, alive, fps = "Pulse", "Rings that spread like ripples", True, 30
    LOOP, STEPS = 2.4, 72

    def paint(self, p, pointer, t, trail=()):
        step = int(t / self.LOOP * self.STEPS) % (self.STEPS // 2)  # the second ring follows half a round later
        self.put(p, pointer.middle, self.drawn(p, step, 34, lambda q: self._draw(q, step / self.STEPS)))

    def _draw(self, q, part):
        for part in (part + 0.5, part):
            r = 4 + 23 * (1 - (1 - part) ** 1.7)
            alpha = min(1, part * 8) * (1 - part) ** 0.8
            ring(q, self.glow, 0.35 * alpha, r, 2.6)
            ring(q, self.glow, 0.9 * alpha, r, 1.3)
            circle = QPainterPath()
            circle.addEllipse(QPointF(0, 0), r, r)
            line(q, circle, tone(self.core, alpha), 1.3)


class Fire(Style):
    name, note, alive, fps = "Fire", "Warm sparks that rise and fade", True, 24
    own = QColor("#FFE9A8"), QColor("#FF4A0A")
    LOOP, SPARKS = 3, 34

    def paint(self, p, pointer, t, trail=()):
        step = int(t * self.fps) % (self.LOOP * self.fps)
        self.put(p, pointer.middle, self.drawn(p, step, 38, lambda q: self._draw(q, step / self.fps)))

    def _draw(self, q, t):
        flicker = 1 + 0.05 * math.sin(t * math.tau) + 0.04 * math.sin(t * math.tau * 5 / 3)
        q.save()
        q.scale(0.86, 1.05 * flicker)  # taller than wide, like a flame
        dot(q, 24, ((0, mix(self.core, self.glow, .4), .55), (.4, self.glow, .42), (.7, self.glow, .15), (1, self.glow, 0)))
        q.restore()
        chance = random.Random(5)
        for k in range(self.SPARKS):
            x, life = chance.uniform(-14, 14), chance.choice((1, 1.5))
            size, sway = chance.uniform(2.2, 4.2), chance.uniform(0, 6)
            age = (t / life + k / self.SPARKS) % 1
            q.save()
            q.setOpacity(min(1, age * 7, (1 - age) * 2.2))
            q.translate(x * (1 - 0.45 * age) + 3 * math.sin(sway + age * 5), 13 - 46 * age)
            q.scale(0.62 - 0.25 * age, 1.9 - 0.9 * age)
            hot = mix(self.core, self.glow, age * 0.8)
            dot(q, size, ((0, hot, 1), (.25, hot, 1), (.55, mix(hot, self.glow, .8), .75), (1, self.glow, 0)))
            q.restore()


class Storm(Style):
    name, note, alive, fps = "Storm", "A thread of lightning", True, 12
    own = WHITE, QColor("#5A3DFF")
    SHAPES = 24

    def paint(self, p, pointer, t, trail=()):
        shape = int(t * self.fps) * 7 % self.SHAPES
        self.put(p, pointer.middle, self.drawn(p, shape, 34, lambda q: self._draw(q, random.Random(shape))))

    def _draw(self, q, chance):
        bolts, start = QPainterPath(), chance.uniform(0, 360)
        for bolt in range(2):
            a, r = math.radians(start + 180 * bolt), 21.0
            bolts.moveTo(r * math.cos(a), r * math.sin(a))
            for k in range(13):
                a += math.radians(chance.uniform(8, 15))
                r = 21 + chance.uniform(-3.4, 3.4)
                here = QPointF(r * math.cos(a), r * math.sin(a))
                bolts.lineTo(here)
                if k in (4, 9):  # a small branch outward
                    bolts.lineTo(here * chance.uniform(1.2, 1.35) + QPointF(chance.uniform(-3, 3), chance.uniform(-3, 3)))
                    bolts.moveTo(here)
        for width, alpha in ((9, .08), (6.5, .14), (4.4, .3), (2.8, .85)):
            line(q, bolts, tone(self.glow, alpha), width)
        line(q, bolts, self.core, 1.1)


STYLES: dict[str, type[Style]] = {
    style.name.lower(): style for style in (Halo, Aura, Comet, Flow, Pulse, Moon, Prism, Fire, Storm)
}
