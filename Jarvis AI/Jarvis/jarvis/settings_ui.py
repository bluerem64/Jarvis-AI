"""The Settings window."""

import logging
import threading

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QConicalGradient, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QColorDialog, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from . import claude_plan, speech, startup
from .config import (
    CONNECTIONS, EFFORTS, GEMINI_MODELS, KEY_PROVIDER, MODELS, SPEEDS, SPOKEN_VOICES, VOICE_MODELS, Settings, get_api_key, set_api_key,
)
from .mouse import SIRI, STYLES
from .sheet import Amount, Choice, Form, Switch, Theme

log = logging.getLogger("jarvis")

TALLEST = 780  # the window scrolls rather than fill a big display

ABOUT = {
    "claude_plan": "Uses your plan's normal limits, which your Claude chats share. There is no separate bill. Your "
                   '<a href="https://claude.ai/settings/data-privacy-controls">Claude privacy setting</a> decides '
                   "whether Anthropic can train on what you send, including screenshots.",
    "claude_api": '<a href="https://platform.claude.com/settings/keys">Create a key</a>. '
                  "Each use is billed to your Anthropic account.",
    "gemini": '<a href="https://aistudio.google.com/apikey">Create a key</a>. On the free tier, Google can use what '
              "you send, including screenshots, to improve its products. The paid tier doesn't.",
}
KEY_HINT = {"anthropic": "sk-ant-…", "gemini": "Paste your Gemini key"}


def check_key(connection: str, key: str, model: str) -> str:
    """Empty when the key works. Slow: call from a worker thread."""
    if connection == "gemini":
        from .gemini import check_key as check
    else:
        from .claude_api import check_key as check
    return check(key, model)


class ColorButton(QPushButton):
    """A swatch and its code. `none` is what it says without a color, if that is allowed."""

    changed = Signal()

    def __init__(self, color: str, none: str = "") -> None:
        super().__init__()
        self.none = none
        self.setFixedSize(116, 32)
        self.set_color(color)
        self.clicked.connect(self._pick)

    def set_color(self, color: str) -> None:
        self.color = color
        self.setText(color.upper() or self.none)
        self.changed.emit()

    def paintEvent(self, _event) -> None:
        p, theme = QPainter(self), Theme()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(theme.accent, 2) if self.hasFocus() else Qt.PenStyle.NoPen)
        p.setBrush(theme.line if self.underMouse() else theme.field)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 15, 15)
        p.setPen(QPen(theme.off, 1))
        swatch = QRectF(7.5, 7.5, 17, 17)
        colors = QConicalGradient(swatch.center(), 90)
        for i, color in enumerate([self.color] if self.color else SIRI):
            colors.setColorAt(i / max(1, len(SIRI) - 1), QColor(color))
        p.setBrush(colors)
        p.drawEllipse(swatch)
        p.setFont(self.font())
        p.setPen(theme.text)
        p.drawText(self.rect().adjusted(33, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, self.text())

    def _pick(self) -> None:
        picked = QColorDialog.getColor(QColor(self.color), self)
        if picked.isValid():
            self.set_color(picked.name())


class SettingsDialog(QDialog):
    saved = Signal()
    failed = Signal(str)  # what to tell the person
    sample_wanted = Signal(str)  # a voice to try out
    mouse_tried = Signal(str, str)  # a style and color for the mouse, to see them on it
    _checked = Signal(str, str)  # connection, what to say about it

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.setWindowTitle("Jarvis settings")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumWidth(560)
        self.resize(620, 400)
        theme = Theme()
        self.setStyleSheet(theme.sheet())
        theme.blend_title_bar(self)
        self._checked.connect(self._show_check)

        self.connection = self._choices(CONNECTIONS, settings.connection)
        self.account = self._note("Checking your sign-in…")
        self.sign_in = QPushButton("Sign in", clicked=self._sign_in)
        self.account_row = self._row(self.account, self.sign_in)
        self.account_row.layout().setStretch(0, 1)
        self.key = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.test = QPushButton("Test key", clicked=self._test)
        self.key_row = self._row(self.key, self.test)
        self.key_result = self._note("")
        self.about = self._note("")
        self._typed: dict[str, str] = {}  # provider -> a key typed here and not saved yet
        self._provider: str | None = None

        self.model = self._choices({k: v[0] for k, v in MODELS.items()}, settings.model)
        self.gemini_model = self._choices({k: v[0] for k, v in GEMINI_MODELS.items()}, settings.gemini_model)
        self.effort = self._choices(EFFORTS, settings.effort)
        self.speed = self._choices(SPEEDS, settings.action_speed)
        self.voice_model = self._choices(VOICE_MODELS, settings.voice_model)
        self.always_listen = Switch("Always listen for “Jarvis”", checked=settings.always_listen)
        self.listen_note = self._note("Also while it's hidden. The sound stays on this PC, and only what you say after its name is used.")
        self.speak = Switch("Read replies out loud", checked=settings.speak_replies)
        self.speak_note = self._note("A free AI voice that runs on this PC. Turning it on downloads it once (354 MB).")
        self.speak_voice = self._choices(SPOKEN_VOICES, settings.speak_voice)
        self.sample = QPushButton("Hear it", clicked=lambda: self.sample_wanted.emit(self.speak_voice.currentData()))
        self.speak_row = self._row(self.speak_voice, self.sample)
        self.speak_row.layout().setStretch(0, 1)
        self.speak_row.setEnabled(settings.speak_replies)
        self.speak.toggled.connect(self.speak_row.setEnabled)
        self.mouse_style = self._choices({key: style.name for key, style in STYLES.items()}, settings.mouse_style)
        self.mouse_note = self._note("")
        self.mouse_color = ColorButton(settings.mouse_color, none="Its own")
        self.own_color = QPushButton("Use its own", clicked=lambda: self.mouse_color.set_color(""))
        self.mouse_colors = QWidget()
        colors = QHBoxLayout(self.mouse_colors)
        colors.setContentsMargins(0, 0, 0, 0)
        colors.addWidget(self.own_color)
        colors.addWidget(self.mouse_color)
        self._describe_mouse()
        self.mouse_style.highlighted.connect(lambda index: self._try_mouse(self.mouse_style.itemData(index)))
        self.mouse_style.currentIndexChanged.connect(lambda: self._try_mouse(self.mouse_style.currentData()))
        self.mouse_color.changed.connect(lambda: self._try_mouse(self.mouse_style.currentData()))
        self.auto_continue = Switch("Approvals continue by themselves after 5 seconds", checked=settings.auto_continue)
        self.instructions = QPlainTextEdit(settings.custom_instructions)
        self.instructions.setPlaceholderText("For example: Use Edge for browsing. My music app is Spotify.")
        self.instructions.setFixedHeight(76)
        self.address = QLineEdit(settings.address, maxLength=40)
        self.address.setPlaceholderText("Optional: Sir, Boss, or your name")
        self.address.setFixedWidth(280)
        self.hotkey = QKeySequenceEdit(QKeySequence(settings.hotkey))
        self.hotkey.setFixedWidth(150)
        self.startup = Switch("Start with Windows", checked=startup.is_on())
        self.startup_note = self._note("It starts hidden and waits for its name.")
        self.pause = Amount(minimum=0, maximum=100, singleStep=0.5, value=settings.pause_every_usd, prefix="$")
        self.pause.setSpecialValueText("Never")
        self.text_color = ColorButton(settings.text_color)
        self.background_color = ColorButton(settings.background_color)

        self.form = form = Form()
        form.section("Intelligence")
        form.addRow("Runs on", self.connection)
        form.addRow("Account", self.account_row)
        form.addRow("API key", self.key_row)
        form.addRow("", self.key_result)
        form.addRow("", self.about)
        form.addRow("Model", self.model)
        form.addRow("Model", self.gemini_model)
        form.addRow("Thinking", self.effort)
        form.section("Voice")
        form.addRow("Voice to text", self.voice_model)
        form.addRow("", self.always_listen)
        form.addRow("", self.listen_note)
        form.addRow("", self.speak)
        form.addRow("", self.speak_note)
        form.addRow("Jarvis's voice", self.speak_row)
        form.setRowVisible(self.speak_note, not speech.installed())
        form.section("You")
        form.addRow("Jarvis calls you", self.address)
        form.addRow("Instructions and memory", self.instructions, below=True)
        form.section("Working on your PC")
        form.addRow("Mouse speed", self.speed)
        form.addRow("", self.auto_continue)
        form.addRow("Pause and ask every", self.pause)
        form.section("Light around your mouse")
        form.addRow("Style", self.mouse_style)
        form.addRow("", self.mouse_note)
        form.addRow("Color", self.mouse_colors)
        form.section("Opening Jarvis")
        form.addRow("Open or hide", self.hotkey)
        form.addRow("", self.startup)
        form.addRow("", self.startup_note)
        form.section("Colors")
        form.addRow("Text", self.text_color)
        form.addRow("Glass", self.background_color)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        buttons.setContentsMargins(22, 0, 22, 0)
        self.area = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setWidget(form)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 16)
        layout.setSpacing(12)
        layout.addWidget(self.area)
        layout.addWidget(buttons)

        self._connection_changed()
        self.connection.currentIndexChanged.connect(self._connection_changed)

    def _fit(self) -> None:
        """As tall as the visible rows need, but never taller than the screen: then it scrolls."""
        self.form.activate()
        rows = self.form.totalHeightForWidth(self.width())
        rest = self.layout().totalSizeHint().height() - self.area.sizeHint().height()
        self.resize(self.width(), min(rows + rest, TALLEST, self.screen().availableGeometry().height() - 60))

    @staticmethod
    def _choices(options: dict[str, str], current: str) -> Choice:
        box = Choice()
        for value, label in options.items():
            box.addItem(label, value)
        box.setCurrentIndex(box.findData(current))
        return box

    @staticmethod
    def _note(text: str) -> QLabel:
        color = Theme().link.name()
        label = QLabel(text, objectName="note", wordWrap=True, openExternalLinks=True)
        label.setStyleSheet(f"a {{ color: {color}; }}")
        palette = label.palette()
        palette.setColor(palette.ColorRole.Link, color)
        label.setPalette(palette)
        return label

    @staticmethod
    def _row(*widgets) -> QWidget:
        row = QWidget(objectName="cell")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        for widget in widgets:
            layout.addWidget(widget)
        return row

    # --- the mouse --------------------------------------------------------------------

    def _describe_mouse(self) -> None:
        self.mouse_note.setText(f"{STYLES[self.mouse_style.currentData()].note}. It shows while Jarvis works. "
                                "You can also ask him to change it.")
        self.own_color.setVisible(bool(self.mouse_color.color))

    def _try_mouse(self, style: str) -> None:
        self._describe_mouse()
        self.mouse_tried.emit(style, self.mouse_color.color)

    def show_mouse(self, style: str, color: str) -> None:
        """Jarvis has changed it while this window is open."""
        self.mouse_style.setCurrentIndex(self.mouse_style.findData(style))
        self.mouse_color.set_color(color)

    # --- what Jarvis runs on ----------------------------------------------------------

    def _connection_changed(self) -> None:
        """Show only the rows that matter for the chosen connection."""
        connection = self.connection.currentData()
        if self._provider:
            self._typed[self._provider] = self.key.text()
        self._provider = KEY_PROVIDER.get(connection)
        on_plan, on_gemini = connection == "claude_plan", connection == "gemini"
        for widget, visible in (
            (self.account_row, on_plan), (self.key_row, not on_plan), (self.key_result, False),
            (self.model, not on_gemini), (self.gemini_model, on_gemini), (self.pause, not on_plan),
        ):
            self.form.setRowVisible(widget, visible)
        self.about.setText(ABOUT[connection])
        if self._provider:
            saved = bool(get_api_key(self._provider))
            self.key.setText(self._typed.get(self._provider, ""))
            self.key.setPlaceholderText("Saved. Paste a new key to replace it" if saved else KEY_HINT[self._provider])
            self.test.setEnabled(True)
        else:
            self._check_account(claude_plan.account, "Checking your sign-in…")
        self._fit()

    def _in_background(self, connection: str, work) -> None:
        def run() -> None:
            message = work()
            try:
                self._checked.emit(connection, message)
            except RuntimeError:
                pass  # Settings was closed in the meantime

        threading.Thread(target=run, daemon=True).start()

    def _check_account(self, work, waiting: str) -> None:
        self.sign_in.setEnabled(False)
        self.account.setText(waiting)
        self._in_background("claude_plan", lambda: work()[1])

    def _sign_in(self) -> None:
        self._check_account(claude_plan.sign_in, "Approve it in the browser tab that just opened…")

    def _test(self) -> None:
        connection = self.connection.currentData()
        key = self.key.text().strip() or get_api_key(self._provider)
        self.form.setRowVisible(self.key_result, True)
        if not key:
            self.key_result.setText("Paste a key first.")
            return
        self.test.setEnabled(False)
        self.key_result.setText("Checking…")
        model = (self.gemini_model if connection == "gemini" else self.model).currentData()
        self._in_background(connection, lambda: check_key(connection, key, model) or "This key works.")

    def _show_check(self, connection: str, message: str) -> None:
        if connection == "claude_plan":
            self.sign_in.setEnabled(True)
            self.sign_in.setText("Switch account" if message.startswith("Signed in") else "Sign in")
            self.account.setText(message)
        elif connection == self.connection.currentData():
            self.test.setEnabled(True)
            self.key_result.setText(message)
        self._fit()

    def _save(self) -> None:
        if self._provider:
            self._typed[self._provider] = self.key.text()
        for provider, key in self._typed.items():
            if key.strip():
                set_api_key(key, provider)
        s = self.settings
        s.connection = self.connection.currentData()
        s.model, s.gemini_model = self.model.currentData(), self.gemini_model.currentData()
        s.effort = self.effort.currentData()
        s.action_speed, s.voice_model = self.speed.currentData(), self.voice_model.currentData()
        s.always_listen, s.auto_continue = self.always_listen.isChecked(), self.auto_continue.isChecked()
        s.speak_replies, s.speak_voice = self.speak.isChecked(), self.speak_voice.currentData()
        s.custom_instructions = self.instructions.toPlainText()
        s.address = " ".join(self.address.text().split())
        s.hotkey = self.hotkey.keySequence().toString() or s.hotkey
        s.pause_every_usd = self.pause.value()
        s.text_color, s.background_color = self.text_color.color, self.background_color.color
        s.mouse_style, s.mouse_color = self.mouse_style.currentData(), self.mouse_color.color
        s.save()
        if self.startup.isChecked() != startup.is_on():
            try:
                startup.set_on(self.startup.isChecked())
            except OSError:
                log.exception("Could not change starting with Windows")
                self.failed.emit("Windows didn't let me change whether I start with it.")
        self.saved.emit()
        self.accept()
