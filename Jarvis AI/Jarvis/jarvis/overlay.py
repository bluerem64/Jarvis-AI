"""Click-through drawing on top of the screen: teaching marks and Jarvis's cursor ring."""

import math
import time
from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetricsF, QGuiApplication, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import win
from .glass import Backdrop, draw_pane, draw_shadow, spot_on
from .look import ACCENT, BRIGHT, DARK, Look, Spring, animations_on, ease_out, fade, font, smooth  # noqa: F401 (app.py takes ACCENT from here)
from .mouse import STYLES, Pointer

FLAGS = (
    Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | Qt.WindowType.Tool
    | Qt.WindowType.WindowTransparentForInput
    | Qt.WindowType.WindowDoesNotAcceptFocus
)
GLOW = QColor("#1C8CFF")
DRAWING = 0.34  # seconds to draw a mark
# A white-hot line in a blue glow with a dark edge: one of the three stands out on any background.
STROKES = ((QColor(5, 14, 26, 46), 13), (fade(GLOW, 0.24), 10), (fade(GLOW, 0.8), 5.4), (QColor("white"), 2.6))


def make_glass(widget: QWidget) -> None:
    widget.setWindowFlags(FLAGS)
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


def screen_for(monitor: win.Monitor):
    """The Qt screen for a Win32 display. Both report the same top-left corner."""
    for screen in QGuiApplication.screens():
        corner = screen.geometry().topLeft()
        if (corner.x(), corner.y()) == (monitor.left, monitor.top):
            return screen
    return QGuiApplication.primaryScreen()


def stroke(p: QPainter, path: QPainterPath, part: float = 1.0, scale: float = 1.0) -> None:
    """Draws the first `part` of a path, as light."""
    p.setBrush(Qt.BrushStyle.NoBrush)
    for color, width in STROKES:
        pen = QPen(color, width * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        if part < 1:
            length = path.length() / pen.widthF()
            pen.setDashPattern([max(0.01, length * part), length * 2 + 1])
        p.setPen(pen)
        p.drawPath(path)


class Marks(QWidget):
    """Circles, boxes, arrows and notes that point things out."""

    def __init__(self) -> None:
        super().__init__()
        make_glass(self)
        self.marks: list[dict] = []
        self.shot = (1, 1)
        self.hide_timer = QTimer(self, singleShot=True, timeout=self.clear)
        self._born = 0.0
        self._labels: list[tuple[QRectF, str, QImage, Look]] = []
        self._drawing = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer, timeout=self._draw_on)

    def show_marks(self, marks: list[dict], monitor: win.Monitor, shot: tuple[int, int]) -> None:
        self.marks, self.shot = marks, shot
        if not marks:
            self.clear()
            return
        screen = screen_for(monitor)
        self.setGeometry(screen.geometry())
        win.hide_from_capture(int(self.winId()))  # before looking: old marks must not show through the new glass
        self._labels = self._make_labels(screen)
        self._born = time.monotonic() if animations_on() else 0.0
        self.show()
        win.hide_from_capture(int(self.winId()))
        self.raise_()
        self.update()
        if self._born:
            self._drawing.start()
        self.hide_timer.start(45_000)

    def clear(self) -> None:
        self.marks, self._labels = [], []
        self._drawing.stop()
        self.hide()

    def _draw_on(self) -> None:
        if time.monotonic() - self._born > DRAWING * 1.6:
            self._drawing.stop()
        self.update()

    # --- shapes -------------------------------------------------------------------

    def _shape(self, m: dict) -> tuple[list[QPainterPath], QRectF, bool]:
        """What to draw, where its label belongs, and whether that is above it."""
        sx, sy = self.width() / self.shot[0], self.height() / self.shot[1]
        at = QPointF(m["x"] * sx, m["y"] * sy)
        other = QPointF(m.get("x2", m["x"]) * sx, m.get("y2", m["y"]) * sy)
        path = QPainterPath()
        if m["kind"] == "circle":
            r = max(16.0, m.get("radius", 28) * sx)
            around = QRectF(at.x() - r, at.y() - r, 2 * r, 2 * r)
            path.arcMoveTo(around, 120)
            path.arcTo(around, 120, -360)
            return [path], around, False
        if m["kind"] == "box":
            rect = QRectF(at, other).normalized()
            path.addRoundedRect(rect, 9, 9)
            return [path], rect, False
        if m["kind"] == "arrow":
            angle = math.atan2(at.y() - other.y(), at.x() - other.x())
            wings = [at - QPointF(math.cos(angle + s) * 17, math.sin(angle + s) * 17) for s in (0.55, -0.55)]
            path.moveTo(other)
            path.lineTo(at)
            head = QPainterPath(wings[0])
            head.lineTo(at)
            head.lineTo(wings[1])
            # The label goes at the tail, on the side the arrow points away from.
            return [path, head], QRectF(other.x() - 8, other.y() - 8, 16, 16), at.y() > other.y()
        return [], QRectF(at.x(), at.y(), 0, 0), False

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        age = (time.monotonic() - self._born) / DRAWING if self._born else 9.0
        for m in self.marks:
            paths = self._shape(m)[0]
            if len(paths) == 1:
                stroke(p, paths[0], ease_out(age))
            elif paths:
                whole = QPainterPath(paths[0])
                if age >= 0.8:
                    whole.addPath(paths[1])  # as one shape, so the glow has no seam at the tip
                stroke(p, whole, 1.0 if age >= 0.8 else max(0.01, ease_out(age / 0.8)))
        p.setOpacity(smooth(age * 1.6 - 0.5))
        for box, text, image, look in self._labels:
            radius = min(17.0, box.height() / 2)
            draw_shadow(p, box, radius)
            draw_pane(p, box, radius, image, look)
            p.setPen(look.text)
            p.setFont(font(15, 600))
            p.drawText(box.adjusted(15, 8, -15, -8), Qt.TextFlag.TextWordWrap, text)

    # --- labels ----------------------------------------------------------------------

    def _make_labels(self, screen) -> list[tuple[QRectF, str, QImage, Look]]:
        labels, backdrop = [], Backdrop()
        for m in self.marks:
            if not m["text"]:
                continue
            _, near, above = self._shape(m)
            box = self._label_box(m["text"], near, above)
            spot = spot_on(screen, box.toRect().translated(self.pos()), 9, 0.2)
            pane = backdrop.look([spot], Look(*DARK))[0]
            if pane.brightness > 0.5:
                pane = backdrop.look([spot], Look(*BRIGHT))[0]
            image = pane.image(box.width(), box.height(), min(17.0, box.height() / 2))
            labels.append((box, m["text"], image, pane.look))
        return labels

    def _label_box(self, text: str, near: QRectF, above: bool) -> QRectF:
        box = QFontMetricsF(font(15, 600)).boundingRect(QRectF(0, 0, 320, 1000), Qt.TextFlag.TextWordWrap, text)
        box = QRectF(0, 0, math.ceil(box.width()) + 32, math.ceil(box.height()) + 16)
        x = min(max(8.0, near.center().x() - box.width() / 2), self.width() - box.width() - 8)
        over, under = near.top() - box.height() - 14, near.bottom() + 14
        if above:
            y = over if over >= 8 else under
        else:
            y = under if under + box.height() <= self.height() - 8 else max(8.0, over)
        box.moveTo(round(x), round(y))
        return box


class CursorRing(QWidget):
    """The light around the pointer while Jarvis is in control, in the style the person picked (mouse.py)."""

    def __init__(self, style: str = "halo", color: str = "") -> None:
        super().__init__()
        make_glass(self)
        self._busy = False
        self._trying = 0.0  # until when it also shows without that, for the person to see a style
        self._seen = Spring(rate=20, close=0.01)
        self._at: tuple[int, int] | None = None
        self._trail: deque[tuple[float, int, int]] = deque()  # when it was where, newest first
        self._pointer: Pointer | None = None
        self._since = self._followed = self._painted = 0.0
        self.timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer, timeout=self._follow)
        self.wear(style, color)

    def wear(self, style: str, color: str) -> None:
        """From now on."""
        self._worn = STYLES[style](QColor(color) if color else None)
        self._put_on(self._worn)

    def try_on(self, style: str, color: str, seconds: float = 5.0) -> None:
        """For a moment, also while Jarvis does nothing."""
        self._put_on(STYLES[style](QColor(color) if color else None))
        self._trying = time.monotonic() + seconds
        self._begin()

    def set_active(self, active: bool) -> None:
        self._busy = active
        if active:
            self._begin()

    def _put_on(self, light) -> None:
        self.light = light
        self.resize(2 * light.reach, 2 * light.reach)
        self._at = None  # the size has changed, so it has to move
        self.update()

    def _begin(self) -> None:
        if self.timer.isActive():
            return
        self._moving = animations_on()
        self._since = self._followed = time.monotonic()
        self._follow()
        self.show()
        win.hide_from_capture(int(self.winId()))
        self.timer.start()

    def _follow(self) -> None:
        now, trying = time.monotonic(), time.monotonic() < self._trying
        if self._busy and not trying and self.light is not self._worn:
            self._put_on(self._worn)
        self._seen.target = float(self._busy or trying)
        if not self._moving:
            self._seen.jump(self._seen.target)
        self._seen.step(min(now - self._followed, 0.05))
        self._followed = now
        self.setWindowOpacity(self._seen.value)
        if not (self._seen.value or self._seen.target):
            self.timer.stop()
            self.hide()
            return

        at, pointer, light = win.cursor(), Pointer.now(), self.light
        if at != self._at:
            self._at = at
            self._move_to(*at)
            if self._moving:
                self._trail.appendleft((now, *at))
        lingering = bool(self._trail)
        while self._trail and now - self._trail[-1][0] >= light.lingers:
            self._trail.pop()
        due = light.alive and self._moving and now - self._painted > 1 / light.fps - 0.004
        if pointer is not self._pointer or due or light.lingers and lingering:
            self._pointer = pointer
            self.update()

    def _move_to(self, x: int, y: int) -> None:
        for monitor in win.monitors():
            if monitor.contains(x, y):
                screen = screen_for(monitor)
                corner, ratio = screen.geometry().topLeft(), screen.devicePixelRatio()
                self.move(round(corner.x() + (x - monitor.left) / ratio) - self.light.reach,
                          round(corner.y() + (y - monitor.top) / ratio) - self.light.reach)

    def paintEvent(self, _event) -> None:
        self._painted = time.monotonic()
        if self._pointer is None:  # Windows shows none either, as in some games
            return
        p, ratio = QPainter(self), self.devicePixelRatio()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(self.light.reach, self.light.reach)
        trail = [((x - self._at[0]) / ratio, (y - self._at[1]) / ratio) for _, x, y in self._trail] if self._at else []
        self.light.paint(p, self._pointer, self._painted - self._since if self._moving else 1.1, trail)
