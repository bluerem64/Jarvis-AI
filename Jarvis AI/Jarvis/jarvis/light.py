"""The one light in the bar. Its shape, not only its colour, says what Jarvis is doing.

Listening: the whole rim is lit and colours travel along it, with a flowing wave that follows the person's voice.
Speaking: the rim is dark, and a warm, mirrored voiceprint follows his own.
Working: a single point of light runs around the rim.
"""

import math
import time

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor, QImage, QLinearGradient, QPainter, QPen, QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from .glass import SHADOW, soft_shape
from .look import DISPLAY, Look, Spring, fade, font


def _colors(start: QPointF, end: QPointF, colors: list[QColor], turn: float, ends: bool = False) -> QLinearGradient:
    """The colours in a loop, `turn` of the way round. With `ends`, they fade away at both ends."""
    gradient = QLinearGradient(start, end)
    gradient.setSpread(QLinearGradient.Spread.RepeatSpread)
    steps = 16
    for i in range(steps + 1):
        at = (i / steps + turn) % 1 * len(colors)
        a, b, part = colors[int(at) % len(colors)], colors[(int(at) + 1) % len(colors)], at % 1
        alpha = min(1.0, 5 * min(i, steps - i) / steps) if ends else 1.0
        gradient.setColorAt(i / steps, QColor.fromRgbF(
            *(x + (y - x) * part for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])), alpha))
    return gradient


def _columns(p: QPainter, area: QRectF, start: float) -> np.ndarray:
    """From `start` to 1, one step for every pixel across."""
    return np.linspace(start, 1, max(2, round(area.width() * p.device().devicePixelRatio())), dtype=np.float32)


class Orb(QWidget):
    """The mark at the left end of the bar: fine arcs around a core. It also carries the voice level."""

    SIZE = 32

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.state = ""
        self.level = 0.0
        self.look: Look | None = None
        self.moving = True

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.setAccessibleName({
                "off": "Ready", "waiting": "Waiting for “Jarvis”", "listening": "Listening", "speaking": "Speaking",
                "asking": "Needs your approval", "notice": "Notice",
            }.get(state, "Working"))
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        look, c = self.look, QPointF(self.SIZE / 2, self.SIZE / 2)
        now = time.monotonic() if self.moving else 0.3
        color = {"listening": look.listen[0], "speaking": look.speak[1], "asking": look.warm}.get(self.state, look.text)

        def arc(radius: float, start: float, length: float, width: float, alpha: float) -> None:
            p.setPen(QPen(fade(color, alpha), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(c.x() - radius, c.y() - radius, 2 * radius, 2 * radius),
                      round(-start * 5760), round(-length * 5760))

        def core(radius: float, glow: float, alpha: float) -> None:
            halo = QRadialGradient(c, glow)
            halo.setColorAt(0, fade(color, 0.5 * alpha))
            halo.setColorAt(1, fade(color, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(c, glow, glow)
            p.setBrush(fade(look.text, alpha))
            p.drawEllipse(c, radius, radius)
            p.setBrush(Qt.BrushStyle.NoBrush)

        if self.state in ("asking", "notice"):
            arc(11, 0, 1, 1.5, 0.95)
            p.setFont(font(16, 600, DISPLAY))
            p.setPen(look.text)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "?" if self.state == "asking" else "!")
        elif self.state == "off":
            arc(9, 0, 1, 1.4, 0.55)
        elif self.state == "waiting":
            breath = 0.5 + 0.5 * math.sin(now * math.tau / 5)
            arc(9, 0, 1, 1.2, 0.34 + 0.12 * breath)
            core(2.4, 8, 0.5 + 0.3 * breath)
        elif self.state == "listening":
            arc(9 + 1.5 * self.level, 0, 1, 1.4, 0.5)
            arc(13, now * 0.12, 0.2, 1.4, 0.9)
            arc(13, now * 0.12 + 0.5, 0.2, 1.4, 0.9)
            core(3.4 + 2.2 * self.level, 13, 1)
        elif self.state == "speaking":
            arc(9, 0, 1, 1.2, 0.4)
            arc(13, 0.25 - 0.09 - 0.12 * self.level, 0.18 + 0.24 * self.level, 1.4, 0.9)
            arc(13, 0.75 - 0.09 - 0.12 * self.level, 0.18 + 0.24 * self.level, 1.4, 0.9)
            core(3 + 2 * self.level, 12, 1)
        else:  # working
            arc(9, 0, 1, 1.2, 0.22)
            arc(9, now * 0.9, 0.3, 1.6, 0.95)
            arc(13, -now * 0.45, 0.16, 1.2, 0.6)
            arc(13, -now * 0.45 + 0.5, 0.16, 1.2, 0.6)
            core(2.4, 8, 0.8)


class Light:
    """Draws the rim, the waves and the runner. The panel owns the clock."""

    def __init__(self) -> None:
        self.listening, self.speaking, self.working = Spring(rate=20), Spring(rate=16), Spring(rate=14)
        self.level = 0.0
        self.calm = False  # a question is waiting: one steady, warm tone instead of colours
        self._size: tuple[float, float, float] | None = None
        self._masks: list[QImage] = []
        self._layer = QImage()
        self._path: list[QPointF] = []
        self._seeds = np.random.default_rng(7).uniform(0, math.tau, 6)

    def step(self, dt: float, level: float) -> tuple[bool, bool]:
        """Whether one state is still giving way to another, and whether there is any light that moves."""
        moving = [s.step(dt) for s in (self.listening, self.speaking, self.working)]
        self.level += (min(1.0, level * 1.25) - self.level) * (1 - math.exp(-dt * (26 if level > self.level else 9)))
        return any(moving), any(moving) or self.on

    @property
    def on(self) -> bool:
        return any(s.target for s in (self.listening, self.speaking, self.working))

    def prepare(self, bar: QRectF, ratio: float) -> None:
        size = bar.width(), bar.height(), ratio
        if size == self._size:
            return
        self._size = size
        r = bar.height() / 2
        self._masks = [
            soft_shape(bar.width(), r * 2, r, SHADOW, ratio, 1.8, ((0.4, 0.95), (2.4, 0.8), (8, 1.0))),
            soft_shape(bar.width(), r * 2, r, SHADOW, ratio, 5, ((9, 1.7),)),
        ]
        self._layer = QImage(self._masks[0].size(), QImage.Format.Format_ARGB32_Premultiplied)
        self._layer.setDevicePixelRatio(ratio)
        self._path = self._perimeter(bar.width(), r)

    @staticmethod
    def _perimeter(width: float, r: float, count: int = 600) -> list[QPointF]:
        """Evenly spaced points along the rim: the top edge, the right end, the bottom edge, the left end."""
        flat, bend = width - 2 * r, math.pi * (r - 0.5)
        points = []
        for i in range(count):
            at = i / count * 2 * (flat + bend)
            side, at = divmod(at, flat + bend)
            x, y = (r + at, 0.5) if at < flat else (
                r + flat + math.sin((at - flat) / (r - 0.5)) * (r - 0.5), r - math.cos((at - flat) / (r - 0.5)) * (r - 0.5))
            points.append(QPointF(width - x, 2 * r - y) if side else QPointF(x, y))
        return points

    def paint(self, p: QPainter, bar: QRectF, waves: QRectF, look: Look, now: float) -> None:
        self.prepare(bar, p.device().devicePixelRatio())
        if self.listening.value > 0.01:
            self._rim(p, bar, look, now, self.listening.value)
            self._flow(p, waves, look, now, self.listening.value)
        if self.speaking.value > 0.01:
            self._print(p, waves, look, now, self.speaking.value)
        if self.working.value > 0.01:
            self._runner(p, bar, look, now, self.working.value)

    def _rim(self, p: QPainter, bar: QRectF, look: Look, now: float, amount: float) -> None:
        colors, turn = ([look.warm, look.text], 0.0) if self.calm else (look.listen, -now * 0.16)
        layer = QPainter(self._layer)
        layer.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        layer.setOpacity(0.6 if self.calm else 0.95 if look.dark else 0.75)
        layer.drawImage(0, 0, self._masks[0])
        layer.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        layer.setOpacity(0.2 + 0.8 * self.level)
        layer.drawImage(0, 0, self._masks[1])
        self._tint(layer, self._layer, _colors(QPointF(0, 0), QPointF(bar.width() * 1.1, bar.height() * 2), colors, turn))
        p.setOpacity(amount)
        p.drawImage(bar.topLeft() - QPointF(SHADOW, SHADOW), self._layer)
        p.setOpacity(1)

    @staticmethod
    def _tint(layer: QPainter, image: QImage, gradient: QLinearGradient) -> None:
        layer.setOpacity(1)
        layer.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        layer.fillRect(QRectF(QPointF(0, 0), image.deviceIndependentSize()), gradient)
        layer.end()

    def _wave(self, p: QPainter, area: QRectF, ribbons: list, colors: list[QColor], turn: float, amount: float) -> None:
        """Ribbons of (upper edge, lower edge, fill, line, line below too), one value per pixel column.

        Worked out as coverage per pixel, which is several times faster here than drawing smooth curves.
        """
        ratio = p.device().devicePixelRatio()
        rows = (np.arange(round(area.height() * ratio), dtype=np.float32) + 0.5)[:, None]
        light = np.zeros((rows.shape[0], ribbons[0][0].size), np.float32)
        for upper, lower, fill, line, below in ribbons:
            inside = np.minimum(rows - np.minimum(upper, lower) * ratio, np.maximum(upper, lower) * ratio - rows)
            cover = np.clip(inside + 0.5, 0, 1) * fill
            for edge in (upper, lower)[:0 if not line else 2 if below else 1]:
                edge = edge * ratio
                steep = np.sqrt(1 + np.gradient(edge) ** 2)
                cover = np.maximum(cover, np.clip(line * ratio / 2 + 0.5 - np.abs(rows - edge) / steep, 0, 1))
            light += cover * (1 - light)
        pixels = np.repeat((light * 255).astype(np.uint8)[:, :, None], 4, 2)
        image = QImage(pixels.data, light.shape[1], light.shape[0], light.shape[1] * 4,
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        self._tint(QPainter(image), image, _colors(QPointF(0, 0), QPointF(area.width(), 0), colors, turn, ends=True))
        p.setOpacity(amount)
        p.drawImage(area.topLeft(), image)
        p.setOpacity(1)

    def _flow(self, p: QPainter, area: QRectF, look: Look, now: float, amount: float) -> None:
        """The person's voice: strands that cross and flow to the right."""
        t, middle = _columns(p, area, 0), area.height() / 2
        reach = np.maximum(np.sin(t * math.pi), 0) ** 1.3 * middle * amount * (0.14 + 1.3 * self.level)
        ribbons = []
        for i, (waves, speed, size) in enumerate(((1.7, 5.2, 1.0), (2.3, -4.2, 0.74), (3.1, 6.8, 0.5))):
            swell = 0.75 + 0.25 * math.sin(now * 1.3 + self._seeds[i])
            ys = reach * size * swell * np.sin(t * waves * math.tau - now * speed + self._seeds[i])
            ys = np.tanh(ys / (middle - 1)) * (middle - 1)  # rounds off what would hit the edge
            ribbons.append((middle - ys, middle + ys * 0.45, 0.42, 1.8 if i == 0 else 1.1, False))
        self._wave(p, area, ribbons, [look.warm, look.text] if self.calm else look.listen, -now * 0.22, amount)

    def _print(self, p: QPainter, area: QRectF, look: Look, now: float, amount: float) -> None:
        """His own voice: one mirrored shape that opens from its middle."""
        t, middle = _columns(p, area, -1), area.height() / 2
        envelope = np.clip(1 - (np.abs(t) / (0.45 + 0.55 * self.level)) ** 2, 0, 1) ** 2
        detail = 0.62 + 0.38 * np.sin(np.abs(t) * 21 - now * 9 + self._seeds[3]) * np.sin(np.abs(t) * 8 - now * 4)
        ys = envelope * detail * (middle - 1) * amount * (0.08 + 0.92 * self.level)
        ribbons = [(middle - ys, middle + ys, 0.26, 1.4, True), (middle - ys / 2, middle + ys / 2, 0.42, 0, False)]
        self._wave(p, area, ribbons, look.speak, 0.1, amount)

    def runner_area(self, bar: QRectF, now: float) -> QRect:
        """The part of the rim the runner is on."""
        count = len(self._path)
        head = int(now * 0.42 % 1 * count)
        spots = [self._path[(head - i) % count] for i in range(0, 157, 12)] if count else []
        xs, ys = [s.x() for s in spots] or [0], [s.y() for s in spots] or [0]
        around = QRectF(QPointF(min(xs), min(ys)), QPointF(max(xs), max(ys))).adjusted(-20, -20, 20, 20)
        return around.translated(bar.topLeft()).toAlignedRect()

    def _runner(self, p: QPainter, bar: QRectF, look: Look, now: float, amount: float) -> None:
        count, tail = len(self._path), 150
        head = int(now * 0.42 % 1 * count)
        p.save()
        p.translate(bar.topLeft())
        pen = QPen(look.text, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
        step = 6
        for i in range(0, tail, step):
            strength = (1 - i / tail) ** 2 * amount
            pen.setColor(fade(look.listen[0] if look.dark else look.listen[1], strength))
            p.setPen(pen)
            p.drawPolyline([self._path[(head - i - k) % count] for k in range(0, step + 1, 2)])
        at = self._path[head]
        for radius, color, alpha in ((18, look.listen[0], 0.42), (4.5, look.text, 0.95)):
            glow = QRadialGradient(at, radius)
            glow.setColorAt(0, fade(color, alpha * amount))
            glow.setColorAt(0.4, fade(color, alpha * 0.4 * amount))
            glow.setColorAt(1, fade(color, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(at, radius, radius)
        p.restore()
