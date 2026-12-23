"""The building blocks of the Settings window: grouped rows, switches, pop-up menus.

    form = Form()
    form.section("Voice")
    form.addRow("Voice to text", some_choice)
    form.addRow("", Switch("Read replies out loud"))      # a switch carries its own label
    form.addRow("", a_note)                               # a QLabel is a note under the row above it
    form.setRowVisible(some_choice, False)
"""

import ctypes

from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from .look import Spring, animations_on, draw_glyph, mix

SIDE = 16  # from a group's edge to its text


class Theme:
    """Follows Windows' own light or dark mode."""

    def __init__(self) -> None:
        self.dark = QGuiApplication.styleHints().colorScheme() != Qt.ColorScheme.Light
        names = ("#16181B", "#23262A", "#F3F5F7", "#A9B0B7", "#34383D", "#2F3338", "#0A84FF") if self.dark else (
            "#F2F3F6", "#FFFFFF", "#15181B", "#5D646B", "#E4E6EA", "#F0F1F4", "#0A6CDB")
        self.page, self.card, self.text, self.soft, self.line, self.field, self.accent = map(QColor, names)
        self.off = QColor("#51575E" if self.dark else "#8B9198")
        self.link = QColor("#6CB6FF" if self.dark else "#0A5EC2")

    def sheet(self) -> str:
        n = {k: v.name() for k, v in vars(self).items() if isinstance(v, QColor)}
        hover = mix(self.field, self.text, 0.08).name()
        return f"""
            * {{ font-family: 'Segoe UI Variable Text', 'Segoe UI'; font-size: 14px; color: {n["text"]}; }}
            QDialog, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {n["page"]}; }}
            QDialog > QScrollArea {{ border: none; border-bottom: 1px solid {n["line"]}; }}
            QLabel, QWidget#row, QWidget#cell {{ background: transparent; }}
            QLabel#section {{ font-size: 13px; font-weight: 600; color: {n["soft"]}; }}
            QLabel#note {{ font-size: 13px; color: {n["soft"]}; }}
            QLineEdit, QPlainTextEdit, QKeySequenceEdit, QDoubleSpinBox {{
                background: {n["field"]}; border: 2px solid transparent; border-radius: 9px; padding: 5px 9px;
                selection-background-color: {n["accent"]}; selection-color: white; }}
            QKeySequenceEdit {{ padding: 0; }}
            QKeySequenceEdit QLineEdit {{ border: none; }}
            QLineEdit:focus, QPlainTextEdit:focus, QDoubleSpinBox:focus {{ border-color: {n["accent"]}; }}
            QPushButton {{ background: {n["field"]}; border: 2px solid transparent; border-radius: 15px;
                           padding: 4px 14px; min-height: 18px; }}
            QPushButton:hover {{ background: {hover}; }}
            QPushButton:focus {{ border-color: {n["accent"]}; }}
            QPushButton:disabled {{ color: {n["soft"]}; }}
            QDialogButtonBox QPushButton {{ min-width: 76px; padding: 6px 16px; border-radius: 17px;
                                            background: {n["line"]}; font-weight: 600; }}
            QDialogButtonBox QPushButton:hover {{ background: {hover}; }}
            QDialogButtonBox QPushButton:default {{ background: {n["accent"]}; color: white; }}
            QDialogButtonBox QPushButton:default:focus {{ border-color: {n["text"]}; }}
            QScrollBar:vertical {{ width: 10px; background: transparent; margin: 2px; }}
            QScrollBar::handle:vertical {{ background: {n["off"]}; border-radius: 3px; min-height: 36px; }}
            QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
                height: 0; background: none; }}
            QComboBox QAbstractItemView {{ background: {n["card"]}; border: 1px solid {n["line"]}; border-radius: 10px;
                                           padding: 5px; outline: none; }}
            QComboBox QAbstractItemView::item {{ min-height: 32px; padding: 0 10px; border-radius: 6px; }}
            QComboBox QAbstractItemView::item:selected {{ background: {n["accent"]}; color: white; }}
            QToolTip {{ background: {n["card"]}; color: {n["text"]}; border: 1px solid {n["line"]}; padding: 4px; }}
        """

    def blend_title_bar(self, window: QWidget) -> None:
        """The title bar takes the page's colour, so the window is one surface."""
        hwnd, color = int(window.winId()), self.page
        for attribute, value in ((20, int(self.dark)), (35, color.red() | color.green() << 8 | color.blue() << 16)):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), attribute, ctypes.byref(ctypes.c_int(value)), 4)


class Switch(QCheckBox):
    """A checkbox that looks like a switch, with its label on the left. The whole row can be clicked."""

    def __init__(self, text: str, **more) -> None:
        super().__init__(text, **more)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._knob = Spring(float(self.isChecked()), rate=26, close=0.01)
        self.toggled.connect(self._slide)

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 70, 30)

    def hitButton(self, position) -> bool:
        return self.rect().contains(position)

    def _slide(self, on: bool) -> None:
        self._knob.target = float(on)
        if animations_on() and self.isVisible():
            self.startTimer(16, Qt.TimerType.PreciseTimer)
        else:
            self._knob.jump(float(on))
        self.update()

    def timerEvent(self, event) -> None:
        if not self._knob.step(0.016):
            self.killTimer(event.timerId())
        self.update()

    def paintEvent(self, _event) -> None:
        p, theme = QPainter(self), Theme()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(self.font())
        p.setPen(theme.text if self.isEnabled() else theme.soft)
        p.drawText(self.rect().adjusted(0, 0, -56, 0), Qt.AlignmentFlag.AlignVCenter, self.text())
        track = QRectF(self.width() - 47, self.height() / 2 - 13, 44, 26)
        if self.hasFocus():
            p.setPen(QPen(theme.accent, 2))
            p.drawRoundedRect(track.adjusted(-2, -2, 2, 2), 15, 15)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix(theme.off, theme.accent, self._knob.value))
        p.drawRoundedRect(track, 13, 13)
        p.setBrush(QColor(0, 0, 0, 40))
        x = track.x() + 2 + 18 * self._knob.value
        p.drawEllipse(QRectF(x, track.y() + 3, 22, 22))
        p.setBrush(Qt.GlobalColor.white)
        p.drawEllipse(QRectF(x, track.y() + 2, 22, 22))


class Choice(QComboBox):
    """A pop-up menu button: the choice, and a chevron. The wheel scrolls the page instead of changing it."""

    def __init__(self) -> None:
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(32)
        popup = self.view().window()
        popup.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def sizeHint(self) -> QSize:
        widest = max((self.fontMetrics().horizontalAdvance(self.itemText(i)) for i in range(self.count())), default=60)
        return QSize(widest + 40, 32)

    minimumSizeHint = sizeHint

    def wheelEvent(self, event) -> None:
        event.ignore()

    def paintEvent(self, _event) -> None:
        p, theme = QPainter(self), Theme()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.underMouse() or self.hasFocus():
            p.setBrush(theme.field)
            p.setPen(QPen(theme.accent, 2) if self.hasFocus() else Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)
        p.setFont(self.font())
        p.setPen(theme.soft)
        p.drawText(self.rect().adjusted(10, 0, -25, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                   self.currentText())
        draw_glyph(p, QRectF(self.width() - 22, 0, 18, self.height()), "\ue70d", 10, theme.soft)


class Amount(QDoubleSpinBox):
    """A number to type. The wheel scrolls the page instead of changing it."""

    def __init__(self, **more) -> None:
        super().__init__(buttonSymbols=QDoubleSpinBox.ButtonSymbols.NoButtons, alignment=Qt.AlignmentFlag.AlignRight, **more)
        self.setFixedWidth(100)

    def wheelEvent(self, event) -> None:
        event.ignore()


class Group(QWidget):
    """A rounded card. Hairlines separate its visible rows."""

    def __init__(self) -> None:
        super().__init__()
        self.rows = QVBoxLayout(self)
        self.rows.setContentsMargins(SIDE, 4, SIDE, 4)
        self.rows.setSpacing(0)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            self.update()
        return super().event(event)

    def paintEvent(self, _event) -> None:
        p, theme = QPainter(self), Theme()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.card)
        p.drawRoundedRect(QRectF(self.rect()), 13, 13)
        rows = [self.rows.itemAt(i).widget() for i in range(self.rows.count())]
        rows = [row for row in rows if not row.isHidden()]
        for row in rows[1:]:
            if not row.property("note"):
                p.fillRect(QRectF(SIDE, row.y(), self.width() - SIDE, 1), theme.line)


class Form(QWidget):
    """Sections of labelled rows, with the few methods of QFormLayout that Settings uses."""

    def __init__(self) -> None:
        super().__init__()
        self._sections = QVBoxLayout(self)
        self._sections.setContentsMargins(22, 10, 22, 20)
        self._sections.setSpacing(0)
        self._group: Group | None = None
        self._rows: dict[QWidget, QWidget] = {}

    def section(self, title: str) -> None:
        heading = QLabel(title, objectName="section")
        heading.setContentsMargins(SIDE, 16 if self._group else 4, 0, 7)
        self._group = Group()
        self._sections.addWidget(heading)
        self._sections.addWidget(self._group)

    def addRow(self, label: str, widget: QWidget, below: bool = False) -> None:
        """`below` puts the widget under its label, at full width."""
        if self._group is None:
            self.section("")
        row = QWidget(objectName="row")
        note = isinstance(widget, QLabel) and not label
        row.setProperty("note", note)
        layout = QVBoxLayout(row) if below else QHBoxLayout(row)
        layout.setSpacing(7 if below else 18)
        layout.setContentsMargins(0, 0 if note else 8, 0, 11 if note or below else 8)
        if label:
            name = QLabel(label)
            name.setBuddy(widget)
            if not widget.accessibleName():
                widget.setAccessibleName(label)
            layout.addWidget(name)
        fills = note or below or widget.sizePolicy().horizontalPolicy() in (
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding) or widget.objectName() == "cell"
        if fills:
            layout.addWidget(widget, 1)
        else:
            layout.addStretch(1)
            layout.addWidget(widget)
        if not (note or below):
            row.setMinimumHeight(46)
        self._group.rows.addWidget(row)
        self._rows[widget] = row

    def setRowVisible(self, widget: QWidget, visible: bool) -> None:
        self._rows[widget].setVisible(visible)

    def isRowVisible(self, widget: QWidget) -> bool:
        return not self._rows[widget].isHidden()

    def activate(self) -> None:
        for group in self.findChildren(Group):
            group.rows.activate()
        self._sections.activate()

    def totalHeightForWidth(self, width: int) -> int:
        return self._sections.totalHeightForWidth(width)
