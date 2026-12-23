"""Small controls that belong on the glass."""

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QLabel, QMenu, QPushButton, QSizePolicy, QToolButton

from . import win
from .glass import SHADOW, Backdrop, draw_pane, draw_shadow, spot_on
from .look import INK, Look, draw_glyph, fade, font

# Glyphs in Segoe Fluent Icons, which ships with Windows 11
MIC, MIC_OFF, SEND, STOP, MORE, CHECK = "\ue720", "\uec54", "\ue74a", "\ue71a", "\ue712", "\ue73e"


def keyboard_focus(widget) -> bool:
    return widget.hasFocus() and bool(widget.window().property("keyboard"))


class IconButton(QToolButton):
    """A glyph; a soft disc on hover. `filled` makes it the one bright thing in the bar."""

    def __init__(self, glyph: str, tip: str, action, filled: bool = False) -> None:
        super().__init__(text=glyph, clicked=lambda: action())
        self.look: Look | None = None
        self.filled, self.quiet = filled, False
        self.setFixedSize(34, 34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tell(tip)

    def tell(self, tip: str) -> None:
        self.setToolTip(tip)
        self.setAccessibleName(tip)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        disc = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        p.setPen(Qt.PenStyle.NoPen)
        ink = self.look.soft if self.quiet else self.look.text
        if self.filled:
            p.setBrush(fade(self.look.text, 0.8 if self.isDown() else 0.9 if self.underMouse() else 1.0))
            p.drawEllipse(disc)
            ink = INK if self.look.dark else QColor("white")
        elif self.underMouse():
            p.setBrush(self.look.ink(0.2 if self.isDown() else 0.12))
            p.drawEllipse(disc)
        if keyboard_focus(self):
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(self.look.text, 1.5))
            p.drawEllipse(disc.adjusted(-1, -1, 1, 1))
        if self.text() == STOP:  # Windows' own glyph is hollow
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(12, 12, -12, -12), 2.2, 2.2)
        else:
            draw_glyph(p, QRectF(self.rect()), self.text(), 13 if self.filled else 16, ink)


class Pill(QPushButton):
    """A capsule button. The primary one is solid; `left` (1 to 0) drains it during a countdown."""

    def __init__(self, text: str, primary: bool = False, **more) -> None:
        super().__init__(text, **more)
        self.look: Look | None = None
        self.primary, self.left = primary, 1.0
        self.setFont(font(14, 600))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(36)

    def sizeHint(self) -> QSize:
        return QSize(max(104, round(QFontMetricsF(self.font()).horizontalAdvance(self.text())) + 40), 36)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body, look = QRectF(self.rect()).adjusted(2, 2, -2, -2), self.look
        over, down = self.underMouse(), self.isDown()
        p.setPen(Qt.PenStyle.NoPen)
        ink = look.text
        if self.primary:
            ink = INK if look.dark else QColor("white")
            p.setBrush(fade(look.text, 0.8))
            p.drawRoundedRect(body, 16, 16)
            p.setClipRect(QRectF(body.x(), 0, body.width() * self.left, self.height()))
            p.setBrush(fade(look.text, 0.84 if down else 1.0))
            p.drawRoundedRect(body, 16, 16)
            p.setClipping(False)
            if over and not down:
                p.setBrush(QColor(255, 255, 255, 40))
                p.drawRoundedRect(body, 16, 16)
        else:
            p.setBrush(look.ink(0.24 if down else 0.18 if over else 0.12))
            p.drawRoundedRect(body, 16, 16)
        if keyboard_focus(self):
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(look.text, 1.5))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75), 17.5, 17.5)
        p.setFont(self.font())
        p.setPen(ink)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())


def plain_label(size: float, weight: int = 400) -> QLabel:
    label = QLabel(wordWrap=True)
    # Plain text: this can carry words from web pages, which must not act as markup.
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setFont(font(size, weight))
    label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return label


class Caption(QLabel):
    """One line that ends in "…" when it doesn't fit. `text()` is always the whole of it."""

    def __init__(self) -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setFont(font(16))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def width_needed(self) -> float:
        return QFontMetricsF(self.font()).horizontalAdvance(self.text())

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self.palette().windowText().color())
        line = QFontMetricsF(self.font()).elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, line)


class GlassMenu(QMenu):
    """A menu on its own pane of glass. A tab in an action's text sets off its shortcut."""

    ROW, PAD = 34, 7

    def __init__(self, parent, look: Look, backdrop: Backdrop) -> None:
        super().__init__(parent)
        self.look, self.backdrop, self.glass = look, backdrop, None
        self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFont(font(14))
        edge = SHADOW + self.PAD
        self.setStyleSheet(f"""
            QMenu {{ background: transparent; border: none; padding: {edge}px; }}
            QMenu::item {{ height: {self.ROW}px; padding: 0 20px 0 36px; min-width: 210px; }}
            QMenu::separator {{ height: 11px; }}
        """)

    def show_at(self, right: QPoint) -> None:
        """Opens with the glass's top-right corner there."""
        size = self.sizeHint()
        corner = right - QPoint(size.width() - SHADOW, SHADOW)
        area = self.parentWidget().screen().availableGeometry()
        corner.setX(max(area.left() - SHADOW, min(corner.x(), area.right() - size.width() + SHADOW)))
        self.pane = QRect(QPoint(0, 0), size).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
        spot = spot_on(self.parentWidget().screen(), self.pane.translated(corner), 9, 0.12)
        self.glass = self.backdrop.look([spot], self.look)[0].image(self.pane.width(), self.pane.height(), 18)
        win.hide_from_capture(int(self.winId()))
        self.exec(corner)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_shadow(p, QRectF(self.pane), 18)
        draw_pane(p, QRectF(self.pane), 18, self.glass, self.look)
        for action in self.actions():
            row = QRectF(self.actionGeometry(action))
            if action.isSeparator():
                p.fillRect(QRectF(row.x() + 12, round(row.center().y()), row.width() - 24, 1), self.look.ink(0.14))
                continue
            if action is self.activeAction():
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self.look.ink(0.14))
                p.drawRoundedRect(row, 11, 11)
            if action.isChecked():
                draw_glyph(p, QRectF(row.x() + 8, row.y(), 20, row.height()), CHECK, 13, self.look.text)
            name, _, keys = action.text().partition("\t")
            p.setFont(self.font())
            p.setPen(self.look.text)
            p.drawText(row.adjusted(36, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, name)
            p.setPen(self.look.soft)
            p.setFont(font(13))
            p.drawText(row.adjusted(0, 0, -14, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, keys)
