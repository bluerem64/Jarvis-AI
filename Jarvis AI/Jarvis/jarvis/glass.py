"""Jarvis's own glass: clear, bent at the rim, and frosted only behind words, so that they can be read.

Windows' acrylic can't be used here: it fills the whole window with square blur, has no refraction, and
turns itself off in battery saver. Jarvis's windows are left out of screen captures, so a capture of the
place where one stands shows exactly what is behind it.
"""

import ctypes
import threading
from ctypes import wintypes as w
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from PySide6.QtCore import QObject, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QTransform

from .look import Look, fade

CELL = 2  # the glass is worked out at half size: it is blurred anyway
PAD = 24  # how far around a pane to look, for what its rim bends into view
REACH, EDGE = 17, 9  # how far around words the frost goes, and how softly it ends
HAZE = 0.26  # the little frost there is everywhere
KNEE = 0.45  # what is further than this from the limit passes through frost unchanged
SHADOW = 22  # room a pane's shadow needs around it

gdi32 = ctypes.WinDLL("gdi32")
gdi32.CreateDCW.restype = gdi32.CreateCompatibleDC.restype = w.HDC
gdi32.CreateDCW.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p]
gdi32.CreateCompatibleDC.argtypes = gdi32.DeleteDC.argtypes = [w.HDC]
gdi32.CreateDIBSection.restype = w.HBITMAP
gdi32.CreateDIBSection.argtypes = [w.HDC, ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]
gdi32.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]
gdi32.SelectObject.restype = w.HGDIOBJ
gdi32.DeleteObject.argtypes = [w.HGDIOBJ]
gdi32.BitBlt.argtypes = [w.HDC, *[ctypes.c_int] * 4, w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD]


def grab(x: int, y: int, width: int, height: int) -> np.ndarray:
    """What is on the screen there, in real pixels, as blue, green, red."""
    header = np.zeros(10, np.int32)
    header[:4] = 40, width, -height, 1 | 32 << 16
    bits = ctypes.c_void_p()
    screen = gdi32.CreateDCW("DISPLAY", None, None, None)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateDIBSection(None, header.ctypes.data, 0, ctypes.byref(bits), None, 0)
    try:
        old = gdi32.SelectObject(memory, bitmap)
        gdi32.BitBlt(memory, 0, 0, width, height, screen, x, y, 0x40CC0020)  # SRCCOPY, layered windows too
        pixels = np.ctypeslib.as_array((ctypes.c_uint8 * (width * height * 4)).from_address(bits.value))
        shot = pixels.reshape(height, width, 4)[:, :, :3].copy()
        gdi32.SelectObject(memory, old)
        return shot
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        gdi32.DeleteDC(screen)


# --- light ------------------------------------------------------------------------

_steps = np.arange(256, dtype=np.float32) / 255
TO_LIGHT = np.where(_steps <= 0.04045, _steps / 12.92, ((_steps + 0.055) / 1.055) ** 2.4).astype(np.float32)
_steps = np.arange(4096, dtype=np.float32) / 4095
FROM_LIGHT = np.where(_steps <= 0.0031308, _steps * 12.92, 1.055 * _steps ** (1 / 2.4) - 0.055)
FROM_LIGHT = np.round(FROM_LIGHT * 255).astype(np.uint8)
WEIGHTS = np.array([0.0722, 0.7152, 0.2126], np.float32)


def tone(pixels: np.ndarray, look: Look, density: float, readable: bool = True) -> np.ndarray:
    """Tints like dyed glass, then folds the brightness under (or over) what text needs, if it is to be readable.

    What is far enough on the right side passes through unchanged; the rest keeps its order, so shapes stay visible.
    """
    light = TO_LIGHT[pixels]
    grey = light @ WEIGHTS
    light = grey[..., None] + (light - grey[..., None]) * 1.12  # blur dulls colour; put it back
    tint = TO_LIGHT[np.array(look.tint.getRgb()[2::-1])]
    light = np.clip(light + (tint - light) * density, 0, 1)
    if readable:
        away, most = (light, look.limit) if look.dark else (1 - light, 1 - look.limit)
        amount = np.maximum(away @ WEIGHTS, 1e-4)
        over, room = np.maximum(amount - KNEE * most, 0), (1 - KNEE) * most
        away = away * ((np.minimum(amount, KNEE * most) + over * room / (over + room)) / amount)[..., None]
        light = away if look.dark else 1 - away
    return FROM_LIGHT[(np.clip(light, 0, 1) * 4095).astype(np.int16)]


# --- one pane -----------------------------------------------------------------------

@lru_cache(maxsize=64)
def _rim(width: int, height: int, radius: float, stride: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For a rounded pane, in cells: which cells the rim covers, where each looks, and how strongly."""
    depth, reach, pad = 15 / CELL, 20 / CELL, PAD // CELL
    y, x = np.mgrid[0:height, 0:width].astype(np.float32) + 0.5
    dx, dy = x - width / 2, y - height / 2
    qx, qy = np.abs(dx) - (width / 2 - radius), np.abs(dy) - (height / 2 - radius)
    corner = (qx > 0) & (qy > 0)
    length = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0))
    inside = radius - np.where(corner, length, np.maximum(qx, qy))
    band = (inside < depth) & (inside > -1.5)
    qx, qy, corner, length, inside = qx[band], qy[band], corner[band], length[band], inside[band]
    nx = np.where(corner, qx / np.maximum(length, 0.01), qx > qy) * np.sign(dx[band])
    ny = np.where(corner, qy / np.maximum(length, 0.01), qx <= qy) * np.sign(dy[band])
    bend = np.clip(1 - inside / depth, 0, 1)
    # A thick, rounded edge: nothing at its foot, then steeper and steeper.
    push = reach * (1 - np.sqrt(1 - np.minimum(bend, 0.999) ** 2))
    sx = np.clip(x[band] + nx * push, -pad, width + pad - 1).astype(np.int32) + pad
    sy = np.clip(y[band] + ny * push, -pad, height + pad - 1).astype(np.int32) + pad
    return np.flatnonzero(band), sy * stride + sx, np.minimum(1, bend * 1.5)[:, None] ** 1.5


_strength = [round(255 * min(1.0, HAZE + (1 - HAZE) * 1.15 * i / 255)) for i in range(256)]


def frost(columns: int, rows: int, words: list[QRectF]) -> Image.Image:
    """How frosted each cell of a pane is: fully around `words`, hardly elsewhere."""
    mask = Image.new("L", (columns, rows), 0)
    draw = ImageDraw.Draw(mask)
    for box in words:
        draw.rounded_rectangle([at / CELL for at in (box.left() - REACH, box.top() - REACH, box.right() + REACH,
                                                     box.bottom() + REACH)], REACH / CELL, fill=255)
    return mask.filter(ImageFilter.GaussianBlur(EDGE / CELL)).point(_strength)


@dataclass(frozen=True)
class Spot:
    """Where a pane is on the screen, in real pixels, and how thick it is."""

    x: int
    y: int
    width: int
    height: int
    ratio: float
    blur: float
    density: float


class Pane:
    """The light that reaches one piece of glass. `image` cuts any size up to the spot's out of it."""

    def __init__(self, shot: np.ndarray, spot: Spot, look: Look) -> None:
        cell = max(1, round(CELL * spot.ratio))
        pad = PAD // CELL
        small = Image.fromarray(shot).reduce(cell)
        blurred = np.asarray(small.filter(ImageFilter.GaussianBlur(spot.blur / CELL)))
        self.spot, self.look = spot, look
        self.frosted = tone(blurred, look, spot.density)[pad:-pad, pad:-pad]
        self.clear = tone(np.asarray(small.filter(ImageFilter.GaussianBlur(0.7))), look, spot.density, readable=False)
        self.brightness = float((TO_LIGHT[blurred[::4, ::4]] @ WEIGHTS).mean())  # of what is behind it

    def image(self, width: float, height: float, radius: float, words: list[QRectF] | None = None) -> QImage:
        """Without `words`, the glass is frosted all over."""
        rows = min(round(height / CELL), self.frosted.shape[0])
        columns = min(round(width / CELL), self.frosted.shape[1])
        pad = PAD // CELL
        out = np.full((rows, columns, 4), 255, np.uint8)
        out[:, :, :3] = self.frosted[:rows, :columns]
        if words is not None:
            clear = np.ascontiguousarray(self.clear[pad:pad + rows, pad:pad + columns])
            frosted = np.ascontiguousarray(self.frosted[:rows, :columns])
            out[:, :, :3] = Image.composite(Image.fromarray(frosted), Image.fromarray(clear), frost(columns, rows, words))
        cells, source, weight = _rim(columns, rows, radius / CELL, self.clear.shape[1])
        flat = out.reshape(-1, 4)
        there = self.clear.reshape(-1, 3)[source].astype(np.float32)
        here = flat[cells, :3].astype(np.float32)
        thick = 1 - (0.05 if self.look.dark else 0.13) * weight ** 2  # an edge takes a little light
        flat[cells, :3] = (here + (there - here) * weight) * thick
        return QImage(out.data, columns, rows, columns * 4, QImage.Format.Format_RGB32).copy()


def spot_on(screen, rect: QRect, blur: float, density: float) -> Spot:
    """`rect` is in Qt's units. Qt and Windows agree on each display's top-left corner."""
    corner, ratio = screen.geometry().topLeft(), screen.devicePixelRatio()
    return Spot(round(corner.x() + (rect.x() - corner.x()) * ratio), round(corner.y() + (rect.y() - corner.y()) * ratio),
                round(rect.width() * ratio), round(rect.height() * ratio), ratio, blur, density)


def capture(spots: list[Spot]) -> list[np.ndarray]:
    """One look at the screen, cut up for the panes."""
    pads = [round(PAD * s.ratio) for s in spots]
    left, top = min(s.x - d for s, d in zip(spots, pads)), min(s.y - d for s, d in zip(spots, pads))
    right = max(s.x + s.width + d for s, d in zip(spots, pads))
    bottom = max(s.y + s.height + d for s, d in zip(spots, pads))
    shot = grab(left, top, right - left, bottom - top)
    return [np.ascontiguousarray(shot[s.y - d - top:s.y + s.height + d - top, s.x - d - left:s.x + s.width + d - left])
            for s, d in zip(spots, pads)]


class Backdrop(QObject):
    """Keeps panes current from a thread of its own. The longer nothing moves behind them, the less it looks."""

    ready = Signal(object)  # list of Pane
    FASTEST, SLOWEST = 0.05, 0.2

    def __init__(self) -> None:
        super().__init__()
        self._wanted: tuple[list[Spot], Look] | None = None
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def look(self, spots: list[Spot], look: Look) -> list[Pane]:
        """Right now, on this thread."""
        return [Pane(shot, spot, look) for shot, spot in zip(capture(spots), spots)]

    def watch(self, spots: list[Spot], look: Look) -> None:
        if self._thread and self._wanted == (spots, look):
            return
        self._wanted = spots, look
        self._wake.set()
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="glass")
            self._thread.start()

    def rest(self) -> None:
        self._wanted, self._thread = None, None
        self._wake.set()

    def _run(self) -> None:
        pause, seen, before = self.FASTEST, None, []
        while self._thread is threading.current_thread():
            wanted = self._wanted
            if wanted:
                shots = capture(wanted[0])
                same = wanted is seen and all(np.array_equal(a, b) for a, b in zip(shots, before))
                if not same:
                    panes = [Pane(shot, spot, wanted[1]) for shot, spot in zip(shots, wanted[0])]
                    try:
                        self.ready.emit(panes)
                    except RuntimeError:
                        return  # the window is gone
                pause = min(pause * 1.4, self.SLOWEST) if same else self.FASTEST
                seen, before = wanted, shots
            if self._wake.wait(pause):
                self._wake.clear()
                pause = self.FASTEST


# --- drawing ---------------------------------------------------------------------------

def outline(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    radius = min(radius, rect.height() / 2, rect.width() / 2)
    path.addRoundedRect(rect, radius, radius)
    return path


def draw_pane(p: QPainter, rect: QRectF, radius: float, image: QImage | None, look: Look) -> None:
    """The glass and the light on its edge, which comes from the upper left and leaves at the lower right."""
    p.setPen(Qt.PenStyle.NoPen)
    if image is None:
        p.fillPath(outline(rect, radius), fade(look.tint, 0.94))
    else:
        brush = QBrush(image)
        brush.setTransform(QTransform().translate(rect.x(), rect.y()).scale(rect.width() / image.width(),
                                                                           rect.height() / image.height()))
        p.fillPath(outline(rect, radius), brush)
    p.setBrush(Qt.BrushStyle.NoBrush)
    # Only as deep as the margin above the text: it would cost the text its contrast.
    sheen = QLinearGradient(rect.topLeft(), QPointF(rect.x(), rect.y() + 12))
    sheen.setColorAt(0, QColor(255, 255, 255, 24 if look.dark else 70))
    sheen.setColorAt(1, QColor(255, 255, 255, 0))
    p.fillPath(outline(rect.adjusted(1, 1, -1, -1), radius - 1), sheen)
    across = (rect.width() + rect.height()) / 2
    edge = QLinearGradient(rect.topLeft(), rect.topLeft() + QPointF(across, across))
    for at, alpha in ((0, 0.7), (0.14, 0.34), (0.45, 0.17), (0.8, 0.2), (1, 0.6)) if look.dark else (
            (0, 1), (0.3, 0.75), (0.8, 0.7), (1, 1)):
        edge.setColorAt(at, QColor.fromRgbF(1, 1, 1, alpha))
    p.setPen(QPen(QBrush(edge), 1))
    p.drawPath(outline(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius - 0.5))


def soft_shape(width: float, height: float, radius: float, margin: float, ratio: float, stroke: float | None,
               blurs: tuple[tuple[float, float], ...]) -> QImage:
    """A rounded shape (or its outline) as light or shadow: white, its alpha the sum of (blur, strength)."""
    w_, h_ = round((width + 2 * margin) * ratio), round((height + 2 * margin) * ratio)
    image = QImage(w_, h_, QImage.Format.Format_Grayscale8)
    image.fill(0)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(ratio, ratio)
    path = outline(QRectF(margin, margin, width, height), radius)
    p.fillPath(path, Qt.GlobalColor.white) if stroke is None else p.strokePath(path, QPen(Qt.GlobalColor.white, stroke))
    p.end()
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(h_, image.bytesPerLine())[:, :w_]
    shape = Image.fromarray(np.ascontiguousarray(pixels))
    total = sum(np.asarray(shape.filter(ImageFilter.GaussianBlur(blur * ratio)), np.float32) * strength
                for blur, strength in blurs)
    out = np.repeat(np.clip(total, 0, 255).astype(np.uint8)[:, :, None], 4, 2)
    result = QImage(out.tobytes(), w_, h_, w_ * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()
    result.setDevicePixelRatio(ratio)
    return result


def colored(shape: QImage, brush) -> QImage:
    out = QImage(shape)
    p = QPainter(out)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(QRectF(QPointF(0, 0), shape.deviceIndependentSize()), brush)
    p.end()
    return out


@lru_cache(maxsize=8)
def _shadow(radius: float, ratio: float) -> QImage:
    side = 2 * radius + 2 * SHADOW
    shape = soft_shape(side, side, radius, SHADOW, ratio, None, ((8, 0.3), (2, 0.14)))
    return colored(shape, QColor(0, 0, 0))


def draw_shadow(p: QPainter, rect: QRectF, radius: float, strength: float = 1.0) -> None:
    """One small shadow, its corners kept and its middle stretched."""
    radius = min(radius, rect.height() / 2, rect.width() / 2)
    ratio = p.device().devicePixelRatio()
    image = _shadow(round(radius), ratio)
    side = image.width() / ratio
    c = min(radius + SHADOW * 1.5, side / 2 - 1)
    r = rect.adjusted(-SHADOW, -SHADOW, SHADOW, SHADOW)
    c = min(c, r.width() / 2, r.height() / 2)
    p.save()
    p.setOpacity(p.opacity() * strength)
    p.translate(0, 3)
    xs, ys = (r.left(), r.left() + c, r.right() - c, r.right()), (r.top(), r.top() + c, r.bottom() - c, r.bottom())
    s = (0, c, side - c, side)
    for i in range(3):
        for k in range(3):
            target = QRectF(QPointF(xs[i], ys[k]), QPointF(xs[i + 1], ys[k + 1]))
            source = QRectF(QPointF(s[i] * ratio, s[k] * ratio), QPointF(s[i + 1] * ratio, s[k + 1] * ratio))
            if target.width() > 0 and target.height() > 0:
                p.drawImage(target, image, source)
    p.restore()
