"""The floating glass bar: type or talk here, watch progress, read replies, approve steps."""

import time

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QDesktopServices, QFontMetricsF, QGuiApplication, QImage, QKeySequence, QPainter, QPalette, QPixmap, QShortcut,
)
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget

from . import win
from .brain import Confirmation
from .config import Settings
from .controls import MIC, MIC_OFF, MORE, SEND, STOP, Caption, GlassMenu, IconButton, Pill, plain_label
from .glass import SHADOW, Backdrop, Pane, Spot, draw_pane, draw_shadow, spot_on
from .light import Light, Orb
from .look import BRIGHT, Look, Spring, animations_on, ease_out, fade, font
from .reply import ReplyView

BAR = 52  # height of the bar
TOP = 10  # from the top of the screen to the bar
MARGIN = SHADOW + 2  # room for shadow and glow beside the bar
GAP = 10  # between the bar and the sheet that holds replies
MEASURE = 620  # widest line of a reply
INSET = 22  # from the sheet's edge to its text
CORNER = 26  # of the sheet
AUTO_CONTINUE_SECONDS = 5


class Panel(QWidget):
    submitted = Signal(str)
    stop_clicked = Signal()
    mic_clicked = Signal()
    settings_clicked = Signal()
    new_chat_clicked = Signal()
    hide_clicked = Signal()
    quit_clicked = Signal()
    question_answered = Signal()
    speak_clicked = Signal()
    listen_clicked = Signal()

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.setWindowTitle("Jarvis")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self.anchor = "center"
        self.busy = self.speaking = False
        self.microphone = "off"
        self.question: Confirmation | None = None
        self._reply = ""
        self._notice = False
        self._drag: QPoint | None = None
        self._seconds_left = 0

        self.light = Light()
        self.backdrop = Backdrop()
        self.backdrop.ready.connect(self._new_glass)
        self._panes: list[Pane] = []
        self._canvas = QImage()
        self._bar_glass = QPixmap()
        self._bar_words: list[QRectF] = []
        self._sheet_glass: tuple[tuple, QPixmap] | None = None
        self._sheet_size = Spring(rate=30, close=0.4), Spring(rate=30, close=0.4)
        self._sheet_seen = Spring(rate=26)
        self._wave_left = Spring(rate=16, close=0.4)
        self._ghost: QPixmap | None = None  # the last sheet, on its way out
        self._moved = QRect()  # what the light touched in the last frame
        self._entered = 0.0
        self._moving = animations_on()
        self._frame_at = 0.0
        self._turn = QTimer(self, interval=250, singleShot=True, timeout=self._turn_over)
        self._clock = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer, timeout=self._frame)
        self._breath = QTimer(self, interval=90, timeout=self._breathe)

        self._state = "off"
        self._build()
        self._size_to(QGuiApplication.primaryScreen())
        self.restyle()
        self._refresh()

    # --- layout -----------------------------------------------------------------

    def _build(self) -> None:
        self.orb = Orb()
        self.input = QLineEdit(styleSheet="background: transparent; border: none; padding: 0;")
        self.input.setFont(font(16))
        self.input.setAccessibleName("Message Jarvis")
        self.input.returnPressed.connect(self._submit)
        self.input.textChanged.connect(self._arrange_bar)
        self.status_label = Caption()
        self.cost_label = QLabel()
        self.cost_label.setTextFormat(Qt.TextFormat.PlainText)
        self.cost_label.setFont(font(12.5))
        self.mic_button = IconButton(MIC, "", self.mic_clicked.emit)
        self.mic_button.setCheckable(True)
        self.send_button = IconButton(SEND, "Send (Enter)", self._send_or_stop, filled=True)
        self.more_button = IconButton(MORE, "More", self._show_menu)
        self.more_button.quiet = True
        for widget in (self.orb, self.input, self.status_label, self.cost_label, self.mic_button, self.send_button,
                       self.more_button):
            widget.setParent(self)
        self.input.ensurePolished()  # its style sheet resets the colors once, so let that happen before they are set

        self.heard_label = plain_label(14)
        self.status_more = plain_label(14)  # a status too long for the bar, in full
        self.reply_label = ReplyView()
        self.reply_label.anchorClicked.connect(lambda url: self._open_link(url.toString()))
        self.reply_label.grown.connect(self._reply_grew)

        self.question_box = QFrame()
        self.question_title = plain_label(19, 600)
        self.question_details = plain_label(15)
        self.details_area = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        self.details_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.details_area.setWidget(self.question_details)
        self.question_details.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.approve_button = Pill("Approve", primary=True, clicked=lambda: self.answer(True))
        self.decline_button = Pill("Don't do it", clicked=lambda: self.answer(False))
        self.question_hint = plain_label(14)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.approve_button)
        buttons.addWidget(self.decline_button)
        buttons.addSpacing(6)
        buttons.addWidget(self.question_hint, 1)
        question = QVBoxLayout(self.question_box)
        question.setContentsMargins(0, 0, 0, 0)
        question.setSpacing(6)
        question.addWidget(self.question_title)
        question.addWidget(self.details_area)
        question.addSpacing(10)
        question.addLayout(buttons)
        self.countdown = QTimer(self, interval=1000, timeout=self._tick)

        self.sheet = QWidget(self)
        self.sheet_rows = rows = QVBoxLayout(self.sheet)
        rows.setContentsMargins(INSET, 16, 0, 18)
        rows.setSpacing(8)
        for widget in (self.heard_label, self.reply_label, self.question_box, self.status_more):
            rows.addWidget(widget)

        QShortcut(QKeySequence("Ctrl+D"), self, activated=self.mic_clicked.emit)

    def restyle(self) -> None:
        self._moving = animations_on()
        self._wear(Look(self.settings.text_color, self.settings.background_color))
        if self.isVisible():
            self._look_now()

    def _suit(self, panes: list[Pane]) -> bool:
        """As long as the person hasn't picked colours, the glass turns light over bright pages, like Apple's."""
        chosen = self.settings.text_color, self.settings.background_color
        if chosen != (Settings.text_color, Settings.background_color) or not panes:
            return False
        bright = max(pane.brightness for pane in panes) * 0.5 + min(pane.brightness for pane in panes) * 0.5
        if not (bright > 0.56 if self.look.dark else bright < 0.36):  # the gap keeps it from flickering
            return False
        self._wear(Look(*BRIGHT) if self.look.dark else Look(*chosen))
        return True

    def _wear(self, look: Look) -> None:
        self.look = look
        for part in (self.orb, self.mic_button, self.send_button, self.more_button, self.approve_button, self.decline_button):
            part.look = look
        self.orb.moving = self.reply_label.moving = self._moving
        palette = QPalette()
        for role, color in (
            (QPalette.ColorRole.Text, look.text), (QPalette.ColorRole.WindowText, look.text),
            (QPalette.ColorRole.Base, fade(look.tint, 0)), (QPalette.ColorRole.Window, fade(look.tint, 0)),
            (QPalette.ColorRole.PlaceholderText, look.soft), (QPalette.ColorRole.Highlight, fade(look.listen[1], 0.55)),
            (QPalette.ColorRole.HighlightedText, look.text),
        ):
            palette.setColor(role, color)
        self.setPalette(palette)
        self.question_details.setStyleSheet(f"color: {look.text.name()};")  # the scroll area's style hides the palette
        quiet = QPalette(palette)
        quiet.setColor(QPalette.ColorRole.WindowText, look.soft)
        for label in (self.heard_label, self.cost_label, self.question_hint, self.status_more):
            label.setPalette(quiet)
        self.details_area.setStyleSheet(f"""
            QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
            QScrollBar:vertical {{ width: 6px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: {look.ink(0.5).name(QColor.NameFormat.HexArgb)}; border-radius: 3px;
                                           min-height: 28px; }}
            QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: none; }}
        """)
        self.reply_label.restyle(look)
        self._arrange_bar()
        self.update()

    # --- where things are -----------------------------------------------------------

    def _size_to(self, screen) -> None:
        """Long and slim: just under half the display, within reason."""
        area = screen.availableGeometry()
        self._room = area.height()
        self._bar = QRect(MARGIN, TOP, min(max(660, min(round(area.width() * 0.46), 1080)), area.width() - 2 * MARGIN), BAR)
        if self.width() != self._bar.width() + 2 * MARGIN:
            self.setFixedWidth(self._bar.width() + 2 * MARGIN)
        self.light.prepare(QRectF(self._bar), screen.devicePixelRatio())  # ahead of the first lit frame

    def _arrange_bar(self) -> None:
        bar, middle = self._bar, self._bar.center().y() + 1
        right = bar.right() - 8
        stoppable = self.busy or self.speaking
        self.send_button.setVisible(stoppable or bool(self.input.text().strip()))
        for button in (self.more_button, self.send_button, self.mic_button):
            if button.isHidden():
                continue
            button.move(right - button.width(), middle - button.height() // 2)
            right -= button.width() + 4
        if not self.cost_label.isHidden():
            size = self.cost_label.sizeHint()
            right -= 6
            self.cost_label.setGeometry(right - size.width(), middle - size.height() // 2, size.width(), size.height())
            right -= size.width() + 8
        self.orb.move(bar.left() + 10, middle - self.orb.height() // 2)
        left = bar.left() + 54
        self.input.setGeometry(left - 2, middle - 15, right - left, 30)
        self.status_label.setGeometry(left, middle - 15, right - left - 4, 30)

        typed = self.input.text()
        show_status = bool(self.status_label.text()) and not typed and self._state != "listening"
        self._long_status = show_status and self.status_label.width_needed() > self.status_label.width()
        show_status &= not self._long_status  # the sheet has it, in full
        self.status_label.setVisible(show_status)
        palette = QPalette(self.palette())
        hint = self.look.text if self._state == "listening" else self.look.soft
        palette.setColor(QPalette.ColorRole.PlaceholderText, fade(hint, 0 if show_status else 1))
        self.input.setPalette(palette)
        shown = self.status_label.text() if show_status else typed or self.input.placeholderText()
        used = min(QFontMetricsF(self.input.font()).horizontalAdvance(shown), right - left)
        self._wave_right = right - 6
        self._wave_left.target = left + used + 26
        if not self._moving or not self._clock.isActive():
            self._wave_left.jump(self._wave_left.target)
        words = [QRectF(0, 0, left + used - bar.left(), BAR),
                 QRectF(right + 6 - bar.left(), 0, bar.right() + 1 - right, BAR)]
        if words != self._bar_words:
            self._bar_words = words
            self._draw_bar_glass()
        self.update(self._glow_area())

    def _glow_area(self) -> QRect:
        return self._bar.adjusted(-SHADOW, -SHADOW, SHADOW, SHADOW + 4)

    def _sheet_area(self) -> QRect:
        """All the room the sheet could take, so its glass is ready before it grows."""
        return QRect(self._bar.left(), self._bar.bottom() + 1 + GAP, min(MEASURE + 2 * INSET, self._bar.width()),
                     max(self.sheet.height(), 1))

    def _refresh(self) -> None:
        """Show only the parts that have something in them, then fit the window to them."""
        self._state = (
            "asking" if self.question else "speaking" if self.speaking else "listening" if self.listening
            else "busy" if self.busy else "notice" if self._notice and self._reply else self.microphone
        )
        self.orb.set_state(self._state)
        self.light.calm = self.question is not None
        for part, on in ((self.light.speaking, self.speaking),
                         (self.light.listening, (self.listening or self.question) and not self.speaking),
                         (self.light.working, self.busy and self._state == "busy")):
            part.target = float(bool(on))
            # Called by name, he is there at once: no fading in while the bar itself is still opening.
            if not self._moving or self._entered < 0.06 and part.target:
                part.jump(part.target)

        self.cost_label.setVisible(bool(self.cost_label.text()))
        stoppable = self.busy or self.speaking
        self.send_button.setText(STOP if stoppable else SEND)
        self.send_button.tell("Stop (Esc twice)" if stoppable else "Send (Enter)")
        self.mic_button.setChecked(self.microphone != "off")
        self.mic_button.setText(MIC_OFF if self.microphone == "off" else MIC)
        self.mic_button.quiet = self.microphone == "off"
        self.mic_button.tell("Stop listening (Ctrl+D)" if self.listening else "Talk without saying “Jarvis” (Ctrl+D)")
        self.input.setPlaceholderText(self._hint())
        self._arrange_bar()
        self._arrange_sheet()
        self._run()

    def _hint(self) -> str:
        if self.question:
            return "Approve it below, or type what to do instead"
        if self.speaking:
            return "Talk any time to interrupt" if self.microphone != "off" else "Speaking"
        if self.listening:
            return "Listening"
        if self.busy:
            return "Working on it"
        return "Say “Jarvis”" if self.microphone == "waiting" else "Ask Jarvis, or tell it what to do"

    def _arrange_sheet(self) -> None:
        width = min(MEASURE, self._bar.width() - 2 * INSET)
        self.heard_label.setVisible(bool(self.heard_label.text()))
        self.reply_label.setVisible(bool(self._reply))
        self.question_box.setVisible(self.question is not None)
        too_long = self._long_status
        self.status_more.setText(self.status_label.text() if too_long else "")
        self.status_more.setVisible(too_long)

        natural = 0.0
        for label in (self.heard_label, self.status_more):
            if not label.isHidden():
                natural = max(natural, min(width, QFontMetricsF(label.font()).horizontalAdvance(label.text()) + 2))
        if self._reply:
            tallest = max(120, round(self._room * (0.2 if self.question else 0.46)))
            natural = max(natural, self.reply_label.fit(width + INSET, tallest, width).width())
        if self.question:
            natural = width
            details = self.question_details
            self.details_area.setVisible(bool(details.text()))
            need = details.heightForWidth(width - 10)
            self.details_area.setFixedHeight(min(need, max(90, round(self._room * 0.26))))
            self.question_box.setFixedWidth(width)

        shown = bool(self.heard_label.text() or self._reply or self.question or too_long)
        full = self._sheet_area()
        self.heard_label.setFixedWidth(width)
        self.status_more.setFixedWidth(width)
        self.sheet.setVisible(shown)
        height = 0
        if shown:
            rows = self.sheet_rows
            rows.invalidate()
            rows.activate()
            height = rows.totalHeightForWidth(full.width()) if rows.hasHeightForWidth() else rows.totalSizeHint().height()
            self.sheet.setGeometry(full.x(), full.y(), full.width(), height)
            if self._sheet_seen.target == 0:  # it opens from a drop just under the bar
                self._sheet_size[0].jump(max(120, (natural + 2 * INSET) * 0.86))
                self._sheet_size[1].jump(min(height, 44))
            self._sheet_size[0].target, self._sheet_size[1].target = round(natural) + 2 * INSET, height
        self._sheet_seen.target = float(shown)
        if not self._moving:
            for part in (*self._sheet_size, self._sheet_seen):
                part.jump(part.target)
        self._fit_window()
        if self.isVisible():
            self.backdrop.watch(self._spots(), self.look)
        if not shown or not self._moving:
            self.update()

    def _fit_window(self, settled: bool = False) -> None:
        """Room for the sheet; while it is still moving, for its larger size."""
        bottom, height = self._bar.bottom() + 1, self._sheet_size[1]
        if self._sheet_seen.target:
            bottom = self._sheet_area().y() + round(height.target if settled else max(height.target, height.value))
        elif self._ghost:
            bottom = max(bottom, self._sheet_area().y() + round(height.value))
        if self.height() != bottom + MARGIN + 4:
            self.setFixedHeight(bottom + MARGIN + 4)
            self.update()

    # --- glass ----------------------------------------------------------------------------

    def _spots(self) -> list[Spot]:
        screen, corner = self.screen(), self.pos()
        spots = [spot_on(screen, self._bar.translated(corner), 6, 0.08)]
        if self._sheet_seen.target:
            spots.append(spot_on(screen, self._sheet_area().translated(corner), 9, 0.1))
        return spots

    def _look_now(self) -> None:
        panes = self.backdrop.look(self._spots(), self.look)
        if self._suit(panes):
            panes = self.backdrop.look(self._spots(), self.look)
        self._show_glass(panes)

    def _new_glass(self, panes: list[Pane]) -> None:
        if not self.isVisible() or panes and panes[0].look is not self.look:
            return
        self._show_glass(panes)
        self._turn.start()

    def _turn_over(self) -> None:
        if self.isVisible() and self._suit(self._panes):
            self._look_now()
            self.backdrop.watch(self._spots(), self.look)

    def _show_glass(self, panes: list[Pane]) -> None:
        self._panes = panes
        self._draw_bar_glass()
        self._sheet_glass = None
        self.update()

    def _draw_bar_glass(self) -> None:
        ratio, panes = self.devicePixelRatio(), self._panes
        self._bar_glass = QPixmap(self._bar.size() * ratio)
        self._bar_glass.setDevicePixelRatio(ratio)
        self._bar_glass.fill(Qt.GlobalColor.transparent)
        p = QPainter(self._bar_glass)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        size = self._bar.size()
        draw_pane(p, QRectF(0, 0, size.width(), size.height()), BAR / 2,
                  panes[0].image(size.width(), size.height(), BAR / 2, self._bar_words) if panes else None, self.look)
        p.end()

    def _sheet_words(self) -> list[QRectF]:
        """Where the sheet has words, for the glass to frost."""
        boxes = [QRectF(label.x(), label.y(), min(label.width(), QFontMetricsF(label.font()).horizontalAdvance(label.text())),
                        label.height()) for label in (self.heard_label, self.status_more) if not label.isHidden()]
        if self._reply:
            boxes += [line.translated(self.reply_label.pos()) for line in self.reply_label.lines()]
        if self.question:
            boxes.append(QRectF(self.question_box.geometry()))
        return boxes

    def _sheet_pane(self, rect: QRectF) -> QPixmap:
        """The sheet at its present size; drawn anew only when the size or the glass has changed."""
        size, words = (rect.width(), rect.height()), self._sheet_words()
        key = size, [box.getRect() for box in words]
        if self._sheet_glass is None or self._sheet_glass[0] != key:
            ratio = self.devicePixelRatio()
            pixmap = QPixmap(rect.size().toSize() * ratio)
            pixmap.setDevicePixelRatio(ratio)
            pixmap.fill(Qt.GlobalColor.transparent)
            image = self._panes[1].image(*size, CORNER, words) if len(self._panes) > 1 else None
            p = QPainter(pixmap)
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            draw_pane(p, QRectF(0, 0, *size), CORNER, image, self.look)
            p.end()
            self._sheet_glass = key, pixmap
        return self._sheet_glass[1]

    def paintEvent(self, event) -> None:
        # Drawn on a canvas first: straight onto a see-through window, Qt draws smooth shapes many times slower.
        ratio, dirty = self.devicePixelRatio(), QRectF(event.rect())
        if self._canvas.size() != self.size() * ratio:
            self._canvas = QImage(self.size() * ratio, QImage.Format.Format_ARGB32_Premultiplied)
            self._canvas.setDevicePixelRatio(ratio)
            self._canvas.fill(0)
        canvas = QPainter(self._canvas)
        canvas.setClipRect(dirty)
        canvas.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        canvas.fillRect(dirty, Qt.GlobalColor.transparent)
        canvas.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        self._paint(canvas)
        canvas.end()
        QPainter(self).drawImage(dirty, self._canvas, QRectF(dirty.topLeft() * ratio, dirty.size() * ratio))

    def _paint(self, p: QPainter) -> None:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self._paint_sheet(p)
        bar, now = QRectF(self._bar), time.monotonic() if self._moving else 1.0
        opening = ease_out(self._entered / 0.18) if self._moving else 1.0
        if opening < 1:
            p.translate(bar.center())
            p.scale(0.9 + 0.1 * opening, 1)
            p.translate(-bar.center())
        draw_shadow(p, bar, BAR / 2)
        p.drawPixmap(self._bar.topLeft(), self._bar_glass)
        self.light.paint(p, bar, self._waves(), self.look, now)

    def _waves(self) -> QRectF:
        """Between the words and what is at the right end."""
        left, room = self._wave_left.value, max(1.0, self._wave_right - self._wave_left.value)
        width = min(room, 460.0)
        return QRectF(round(left + (room - width) / 2), self._bar.y() + 5, round(width), BAR - 10)

    def _paint_sheet(self, p: QPainter) -> None:
        seen = self._sheet_seen.value
        if seen < 0.01:
            return
        area = self._sheet_area()
        rect = QRectF(area.x(), area.y(), round(self._sheet_size[0].value), round(self._sheet_size[1].value))
        p.setOpacity(seen)
        draw_shadow(p, rect, CORNER)
        p.drawPixmap(rect.topLeft(), self._sheet_pane(rect))
        if self._ghost and not self._sheet_seen.target:
            p.drawPixmap(area.topLeft(), self._ghost)
        p.setOpacity(1)

    # --- motion -------------------------------------------------------------------------------

    def _run(self) -> None:
        """Start the clock if anything has to move. It stops by itself."""
        self._breathe_if_calm()
        if self.isVisible() and not self._clock.isActive():
            self._frame_at = time.monotonic()
            self._clock.start(16 if self._moving else 80)

    def _frame(self) -> None:
        now = time.monotonic()
        dt, self._frame_at = min(now - self._frame_at, 0.05), now
        opening = self._entered < 0.18
        self._entered += dt
        sheet = [part.step(dt) for part in (*self._sheet_size, self._sheet_seen)]
        fading, lit = self.light.step(dt, self.orb.level)
        lit |= self._wave_left.step(dt)
        text = self.reply_label.step(dt) if self._moving and self._reply else False
        if any(sheet):
            self.update(self._sheet_area().adjusted(-SHADOW, -GAP, SHADOW, SHADOW + 4))
        elif not self._sheet_seen.target and self._ghost:
            self._ghost = None
        if not any(sheet):
            self._fit_window(settled=True)
        settling = opening or fading or any(sheet)
        if settling or self._state == "listening" or self.question:
            self.update(self._glow_area())
        elif lit:  # only part of the bar moves
            here = self.light.runner_area(QRectF(self._bar), now) if self._state == "busy" else self._waves().toAlignedRect()
            self.update(here | self._moved)
            self._moved = here
            self.orb.update()
        # The light needs fewer frames than things that travel.
        self._clock.setInterval(80 if not self._moving else 16 if settling else 20 if text else 24)
        if not (settling or lit or text):
            self._clock.stop()

    def _breathe(self) -> None:
        self.orb.update()

    def _breathe_if_calm(self) -> None:
        if self.isVisible() and self._moving and self._state == "waiting":
            if not self._breath.isActive():
                self._breath.start()
        else:
            self._breath.stop()

    # --- showing state ----------------------------------------------------------------

    @property
    def listening(self) -> bool:
        return self.microphone == "listening"

    def set_microphone(self, state: str) -> None:
        """"off", "waiting" (it only reacts to his name) or "listening"."""
        self.microphone = state
        if state != "listening" and not self.speaking:
            self.orb.level = 0.0
        self._hint_answers()
        self._refresh()

    def set_speaking(self, speaking: bool) -> None:
        self.speaking = speaking
        self._refresh()

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._notice = False
        if busy:
            self._leave()
            self._reply = ""
            self.status_label.setText("")
        else:
            self.reply_label.finish()
            if self.status_label.text() != "Stopped" and self._reply:
                self.status_label.setText("")
            if self.question:
                self._close_question()
        self._refresh()

    def set_heard(self, text: str) -> None:
        self.heard_label.setText(f"You: {text}" if text else "")
        self._refresh()

    def set_status(self, text: str) -> None:
        text = " ".join(text.split())
        self.status_label.setText(text if len(text) <= 220 else text[:219] + "…")
        self._refresh()

    def set_usage(self, text: str, details: str) -> None:
        """How much of the plan or of the API budget has been used."""
        self.cost_label.setText(text)
        self.cost_label.setToolTip(details)
        self._refresh()

    def start_reply(self) -> None:
        self._reply = ""
        self._notice = False

    def add_reply(self, text: str) -> None:
        if not self._reply:
            self.reply_label.restart()
        self._reply += text
        self.reply_label.add(text, streaming=self.busy)

    def _reply_grew(self) -> None:
        if self._reply and self.reply_label.isHidden():
            self._refresh()
        else:  # many times a second
            self._arrange_sheet()
            self._run()

    def show_notice(self, text: str) -> None:
        self.start_reply()
        self._notice = not self.busy
        self.add_reply(text)

    def clear(self) -> None:
        self._leave()
        self._reply = ""
        self._notice = False
        self.heard_label.setText("")
        self.status_label.setText("")
        self._refresh()

    def _leave(self) -> None:
        """Keep a picture of what is about to go, so it can fade instead of vanishing."""
        if self.isVisible() and self._moving and not self.sheet.isHidden():
            self._ghost = QPixmap(self.sheet.size() * self.devicePixelRatio())
            self._ghost.setDevicePixelRatio(self.devicePixelRatio())
            self._ghost.fill(Qt.GlobalColor.transparent)
            self.sheet.render(self._ghost, renderFlags=QWidget.RenderFlag.DrawChildren)

    # --- approving a step -----------------------------------------------------------------

    def ask(self, question: Confirmation) -> None:
        self.question = question
        self.question_title.setText(question.action)
        self.question_details.setText(question.details)
        self._seconds_left = AUTO_CONTINUE_SECONDS if self.settings.auto_continue and question.may_auto_continue else 0
        self.approve_button.setText("Approve")
        self.approve_button.left = 1.0
        self._hint_answers()
        if self._seconds_left:
            self.approve_button.setText(f"Approve ({self._seconds_left})")
            self.countdown.start()
        self.appear(activate=False)
        self._refresh()

    def _hint_answers(self) -> None:
        self.question_hint.setText("or say “yes” or “no”" if self.listening else "")

    def _tick(self) -> None:
        if self.speaking:
            return  # let him finish reading the question out first
        self._seconds_left -= 1
        self.approve_button.setText(f"Approve ({self._seconds_left})")
        self.approve_button.left = self._seconds_left / AUTO_CONTINUE_SECONDS
        if self._seconds_left <= 0:
            self.answer(True)

    def answer(self, approved: bool, comment: str = "") -> None:
        if self.question:
            self.question.answer(approved, comment)
            self._close_question()
            self._refresh()
            self.question_answered.emit()

    def _close_question(self) -> None:
        self._leave()
        self.countdown.stop()
        self.question = None

    # --- input -------------------------------------------------------------------------------

    def _submit(self) -> None:
        text = self.input.text().strip()
        if text:
            self.input.clear()
            self.submitted.emit(text)

    def _send_or_stop(self) -> None:
        self.stop_clicked.emit() if self.busy or self.speaking else self._submit()

    def _open_link(self, link: str) -> None:
        url = QUrl(link)
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)

    def make_menu(self) -> GlassMenu:
        menu = GlassMenu(self, self.look, self.backdrop)
        menu.addAction("New conversation", self.new_chat_clicked.emit)
        for name, clicked, on in (("Always listen for “Jarvis”", self.listen_clicked, self.settings.always_listen),
                                  ("Read replies out loud", self.speak_clicked, self.settings.speak_replies)):
            action = menu.addAction(name, clicked.emit)
            action.setCheckable(True)
            action.setChecked(on)
        menu.addAction("Settings", self.settings_clicked.emit)
        menu.addSeparator()
        menu.addAction(f"Hide\t{self.settings.hotkey}", self.hide_clicked.emit)
        menu.addAction("Quit Jarvis", self.quit_clicked.emit)
        return menu

    def _show_menu(self) -> None:
        self.make_menu().show_at(self.mapToGlobal(QPoint(self._bar.right() + 1, self._bar.bottom() + 1 + GAP)))

    def event(self, event) -> bool:
        # Focus rings are for people who use the keyboard to get around.
        if event.type() == QEvent.Type.ShortcutOverride and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self.setProperty("keyboard", True)
        return super().event(event)

    def focusNextPrevChild(self, forward: bool) -> bool:
        self.setProperty("keyboard", True)
        return super().focusNextPrevChild(forward)

    # --- position ------------------------------------------------------------------------------

    def warm_up(self) -> None:
        """Do what is slow the first time now, so that he is there at once when called."""
        if not self.isVisible():
            self.place()
            self._look_now()
            self.grab()

    def appear(self, activate: bool) -> None:
        if not self.isVisible():
            self.place()
            self._entered = 0.0
            # Screenshots must show what is behind the panel, not the panel. The glass depends on it too.
            win.hide_from_capture(int(self.winId()))
            self._look_now()
            self._wave_left.jump(self._wave_left.target)
            self.show()
            win.hide_from_capture(int(self.winId()))
        self.raise_()
        if activate:
            self.activateWindow()
            win.focus(int(self.winId()))
            self.input.setFocus()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.backdrop.watch(self._spots(), self.look)
        self._run()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.backdrop.rest()
        self._clock.stop()
        self._breath.stop()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if self.isVisible():
            self.backdrop.watch(self._spots(), self.look)

    def place(self, screen=None) -> None:
        screen = screen or self.screen() or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        self._size_to(screen)
        self._refresh()
        x = {
            "left": area.left(),
            "center": area.center().x() - self.width() // 2,
            "right": area.right() - self.width(),
        }[self.anchor]
        self.move(x, area.top())

    def mousePressEvent(self, event) -> None:
        self.setProperty("keyboard", False)
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            self.move(event.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag is None:
            return
        self._drag = None
        center = self.geometry().center()
        screen = QGuiApplication.screenAt(center) or self.screen()
        third = (center.x() - screen.geometry().left()) / screen.geometry().width()
        self.anchor = "left" if third < 1 / 3 else "right" if third > 2 / 3 else "center"
        self.place(screen)

    def closeEvent(self, event) -> None:  # Alt+F4 hides; Quit is in the menu
        event.ignore()
        self.hide_clicked.emit()
