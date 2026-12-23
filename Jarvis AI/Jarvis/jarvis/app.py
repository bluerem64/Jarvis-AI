"""Puts the pieces together: panel, overlay, voice, hotkey, tray icon and brain."""

import logging
import logging.handlers
import os
import sys
import threading
import time
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import claude_api, claude_plan, win
from .brain import Confirmation, make_brain
from .config import DATA, KEY_PROVIDER, Settings, get_api_key
from .desktop import Desktop
from .overlay import ACCENT, CursorRing, Marks
from .panel import Panel
from .settings_ui import SettingsDialog
from .speech import Speaker
from .startup import QUIETLY
from .voice import ATTENTION_SECONDS, Voice
from .wording import NO, NODS, YES, command, leaving, plain

log = logging.getLogger("jarvis")

HOTKEY_ID = 1
ANSWER_SECONDS = 60  # how long to listen for the answer to a question
WORDS_PER_SECOND = 3  # reading speed, for deciding when to disappear
SHELL_WINDOWS = {  # focused in passing, never the window the person is working in
    "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow", "ForegroundStaging",
    "TopLevelWindowForOverflowXamlIsland", "XamlExplorerHostIslandWindow", "MultitaskingViewFrame",
}
GOODBYE_SECONDS = 8  # by then he quits, whether he has finished speaking or not


class Bridge(QObject):
    """Carries calls from worker threads to the Qt thread. Implements brain.UI."""

    busy_changed = Signal(bool)
    status_changed = Signal(str)
    reply_started = Signal()
    reply_added = Signal(str)
    failed = Signal(str)
    usage_changed = Signal(str, str)
    account_checked = Signal(bool, str)
    marks_changed = Signal(object, object, object)
    colors_changed = Signal(str, str)
    mouse_changed = Signal(str, str)
    presence_wanted = Signal(str)
    voice_wanted = Signal(bool)
    note_kept = Signal(str)
    question_asked = Signal(object)
    heard = Signal(str, bool)
    voice_state = Signal(str)
    voice_level = Signal(float)
    speaking = Signal(bool)
    speech_message = Signal(str)

    def busy(self, busy): self.busy_changed.emit(busy)
    def status(self, text): self.status_changed.emit(text)
    def reply_start(self): self.reply_started.emit()
    def reply_text(self, text): self.reply_added.emit(text)
    def error(self, text): self.failed.emit(text)
    def usage(self, text, details): self.usage_changed.emit(text, details)
    def marks(self, marks, monitor, shot_size): self.marks_changed.emit(marks, monitor, shot_size)
    def colors(self, text, background): self.colors_changed.emit(text, background)
    def mouse(self, style, color): self.mouse_changed.emit(style, color)
    def presence(self, presence): self.presence_wanted.emit(presence)
    def voice(self, on): self.voice_wanted.emit(on)
    def remember(self, note): self.note_kept.emit(note)
    def confirm(self, question): self.question_asked.emit(question)


class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, action) -> None:
        super().__init__()
        self.action = action

    def nativeEventFilter(self, event_type, message):
        if event_type == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == win.WM_HOTKEY and msg.wParam == HOTKEY_ID:
                self.action()
                return True, 0
        return False, 0


def make_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#11181D"))
    p.drawEllipse(2, 2, 60, 60)
    p.setPen(QPen(ACCENT, 6))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(14, 14, 36, 36)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ACCENT)
    p.drawEllipse(25, 25, 14, 14)
    p.end()
    return QIcon(pixmap)


class JarvisApp(QObject):
    def __init__(self, app: QApplication) -> None:
        super().__init__()
        win.full_speed()
        self.app = app
        self.settings = Settings.load()
        self.desktop = Desktop()
        self.bridge = Bridge()
        self.brain = make_brain(self.settings, self.desktop, self.bridge)
        self.connection = self.settings.connection
        self.voice = Voice(
            self.bridge.heard.emit, self.bridge.voice_state.emit, self.bridge.voice_level.emit, self.bridge.failed.emit,
            speaking=lambda: self.speaker.speaking, audible=lambda: self.speaker.audible(),
            alert=lambda: self.brain.running or self.speaker.speaking,
            brief=lambda text: plain(text) in YES | NO or command(text) == "stop" or leaving(text),
        )
        self.speaker = Speaker(self.bridge.voice_level.emit, self.bridge.speaking.emit, self.bridge.speech_message.emit,
                               person_talking=lambda: self.voice.hearing)
        self.speaker.voice = self.settings.speak_voice
        self.panel = Panel(self.settings)
        self.marks = Marks()
        self.ring = CursorRing(self.settings.mouse_style, self.settings.mouse_color)
        self.dialog: SettingsDialog | None = None
        self.desktop.panel_hwnd = int(self.panel.winId())
        self._escape_down = False
        self._escape_at = 0.0
        self._called_up = False  # opened by a call, so it disappears by itself again
        self.leaving = QTimer(self, singleShot=True, timeout=self._leave)
        self.quitting = QTimer(self, interval=100, timeout=self._quit_when_quiet)

        self._connect()
        self._make_tray()
        self.hotkey_filter = HotkeyFilter(self.on_hotkey)
        app.installNativeEventFilter(self.hotkey_filter)
        self._register_hotkey()
        self.watcher = QTimer(self, interval=30, timeout=self._watch)
        self.watcher.start()

    def _connect(self) -> None:
        b, p = self.bridge, self.panel
        b.busy_changed.connect(self.on_busy)
        b.status_changed.connect(p.set_status)
        b.reply_started.connect(p.start_reply)
        b.reply_started.connect(self.on_reply_started)
        b.reply_added.connect(p.add_reply)
        b.reply_added.connect(self.speaker.add)
        b.status_changed.connect(self.speaker.flush)
        b.speaking.connect(self.on_speaking)
        b.speech_message.connect(self.on_speech_message)
        b.failed.connect(self.on_error)
        b.usage_changed.connect(p.set_usage)
        b.account_checked.connect(self.on_account_checked)
        b.marks_changed.connect(self.marks.show_marks)
        b.colors_changed.connect(self.on_colors)
        b.mouse_changed.connect(self.on_mouse)
        b.presence_wanted.connect(self.on_presence)
        b.voice_wanted.connect(self.on_voice_wanted)
        b.note_kept.connect(self.on_remember)
        b.question_asked.connect(self.on_question)
        b.heard.connect(self.on_heard)
        b.voice_state.connect(self.on_voice_state)
        b.voice_level.connect(self.on_voice_level)
        p.submitted.connect(self.on_text)
        p.input.textEdited.connect(lambda: self.voice.listen(0))  # typing instead of talking
        p.stop_clicked.connect(self.stop)
        p.mic_clicked.connect(self.toggle_voice)
        p.settings_clicked.connect(self.open_settings)
        p.speak_clicked.connect(self.toggle_speech)
        p.listen_clicked.connect(self.toggle_always_listen)
        p.question_answered.connect(self.on_answered)
        p.new_chat_clicked.connect(self.new_chat)
        p.hide_clicked.connect(self.hide_panel)
        p.quit_clicked.connect(self.quit)

    def _make_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.app.windowIcon(), self, toolTip="Jarvis")
        self.tray_menu = QMenu()
        self.tray_menu.addAction("Open Jarvis", self.show_panel)
        self.tray_menu.addAction("Settings", self.open_settings)
        self.listen_action = self.tray_menu.addAction("Always listen for “Jarvis”", self.toggle_always_listen)
        self.listen_action.setCheckable(True)
        self.listen_action.setChecked(self.settings.always_listen)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction("Quit Jarvis", self.quit)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(
            lambda reason: self.show_panel() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
        )
        self.tray.show()

    # --- opening and hiding ------------------------------------------------------------

    def _register_hotkey(self) -> None:
        win.unregister_hotkey(HOTKEY_ID)
        try:
            registered = win.register_hotkey(HOTKEY_ID, self.settings.hotkey)
        except ValueError:
            registered = False
        if not registered:
            self.panel.show_notice(
                f"Another app is already using {self.settings.hotkey}. Pick a different shortcut in Settings. "
                "Until then, open Jarvis from its icon near the clock."
            )

    def on_hotkey(self) -> None:
        if not self.panel.isVisible():
            self.show_panel()
        elif self.brain.running or self.speaker.speaking:
            self.stop()
        else:
            self.hide_panel()

    def show_panel(self) -> None:
        self._called_up = False
        self.panel.appear(activate=True)
        provider = KEY_PROVIDER.get(self.settings.connection)
        if provider and not get_api_key(provider):
            self.on_account_checked(False, f"Add your {'Gemini' if provider == 'gemini' else 'Claude'} API key to get started.")
            return
        if self.settings.always_listen:
            self.start_listening(ATTENTION_SECONDS)

    def check_account(self) -> None:
        """At launch, find out in the background whether the Claude plan is ready to use."""
        if self.settings.connection == "claude_plan":
            threading.Thread(target=lambda: self.bridge.account_checked.emit(*claude_plan.account()), daemon=True).start()

    def on_account_checked(self, ready: bool, message: str) -> None:
        if not ready:
            self.panel.show_notice(message)
            self.open_settings()

    def hide_panel(self) -> None:
        """Out of sight and quiet. What he is doing goes on."""
        self.speaker.stop()
        self._put_away()

    def dismiss(self) -> None:
        """"That will be all": he stops everything and leaves without another word."""
        self.stop()
        self._put_away()

    def on_presence(self, presence: str) -> None:
        """The brain does this because the person asked. Unless they are done with him, he still finishes speaking."""
        if presence == "shown":
            self.panel.appear(activate=False)
        elif presence == "hidden":
            self._put_away()
        elif presence == "dismissed":
            self.dismiss()
        else:
            self._quit_soon()

    def _put_away(self) -> None:
        self._called_up = False
        self.voice.listen(0)
        self.marks.clear()
        self.panel.hide()
        if win.is_own_window(win.foreground()):
            win.focus(self.desktop.last_user_window)

    # --- talking to the brain -----------------------------------------------------------

    def on_text(self, text: str) -> None:
        wanted = command(text)
        if wanted in ("mute", "unmute"):
            self.mute(wanted == "mute")
        elif wanted == "dismiss":
            self.dismiss()
        elif self.panel.question:
            self._answer_question(text)
        elif wanted == "stop" and (self.brain.running or self.speaker.speaking):
            self.stop()
        elif wanted == "hide":
            self.hide_panel()
        elif wanted == "quit":
            self.say_goodbye()
        else:
            self._send(text)

    def on_heard(self, text: str, meant: bool) -> None:
        """Words from the microphone. Those not `meant` for Jarvis can only hold it back."""
        said, wanted, question = plain(text), command(text), self.panel.question
        if meant and wanted in ("mute", "unmute"):  # also while he reads a question out, which stays open
            self.mute(wanted == "mute")
        elif wanted == "dismiss" and (meant or leaving(text)):
            self.dismiss()
        elif question and said in NO:
            self.panel.answer(False)
        elif wanted == "stop":
            self.stop()
        elif meant and wanted == "hide" and not question:
            self.hide_panel()
        elif meant and wanted == "quit" and not question:
            self.say_goodbye()
        elif said in NODS and self.speaker.speaking and not question:
            pass  # he carries on where he was
        elif meant and said:
            self._answer_question(text) if question else self._send(text)
        self.voice.handled()

    def _send(self, text: str) -> None:
        self.speaker.stop()
        self.marks.clear()
        self.panel.set_heard(text)
        self.brain.submit(text)

    def _answer_question(self, text: str) -> None:
        """Only a clear yes approves. Anything else stops the step and is passed on."""
        said = plain(text)
        if said in YES:
            self.panel.answer(True)
        else:
            self.panel.answer(False, "" if said in NO else f"The user said: {text}")

    def stop(self) -> None:
        self.brain.stop()
        self.speaker.stop()

    def new_chat(self) -> None:
        self.stop()
        self.brain.reset()
        self.marks.clear()
        self.panel.clear()

    def on_busy(self, busy: bool) -> None:
        if not busy:
            self.speaker.flush()
            if self.panel.isVisible():
                self.voice.listen()  # for what the person has to say to that
        self.panel.set_busy(busy)
        self.ring.set_active(busy)

    def on_error(self, text: str) -> None:
        self.panel.show_notice(text)
        self.panel.appear(activate=False)
        self._say(text)

    def on_question(self, question: Confirmation) -> None:
        self.speaker.flush()
        self.panel.ask(question)
        self._say(question.action.rstrip(".?! ") + "?")
        # Never let a spoken yes approve something that was neither read out nor pointed to.
        brief = len(question.details) <= 140 and "\n" not in question.details.strip()
        self._say(question.details if brief else "The details are on your screen.")
        self.voice.listen(ANSWER_SECONDS)

    def on_answered(self) -> None:
        self.speaker.stop()
        if self.panel.listening:
            self.voice.listen()  # no longer as patiently as for an answer

    def on_reply_started(self) -> None:
        if self.settings.speak_replies and not self.desktop.cancel.is_set():  # else he was stopped just before
            self.speaker.begin()

    def on_speaking(self, speaking: bool) -> None:
        self.panel.set_speaking(speaking)
        if speaking and self.panel.isVisible() and not self.panel.question:
            self.voice.listen()  # so that the person can talk over it

    def on_speech_message(self, text: str) -> None:
        if text or not self.brain.running:  # don't wipe what the brain is reporting
            self.panel.set_status(text)

    def _say(self, text: str) -> None:
        if self.settings.speak_replies:
            self.speaker.say(text)

    def toggle_speech(self) -> None:
        self.set_speech(not self.settings.speak_replies)

    def set_speech(self, on: bool) -> None:
        self.settings.speak_replies = on
        self.settings.save()
        self._apply_speech()
        if self.dialog:
            self.dialog.speak.setChecked(on)

    def mute(self, muted: bool) -> None:
        """The person said so. What he is doing goes on, and what he was saying stays on screen."""
        reading = self.panel.busy or self.speaker.speaking
        self.set_speech(not muted)
        words = "My voice is off. I'll answer on screen." if muted else "My voice is back on."
        self.panel.set_status(words) if reading else self.panel.show_notice(words)
        if not muted:
            self.speaker.say(words, wait=True)

    def on_voice_wanted(self, on: bool) -> None:
        """The brain does this because the person asked, and says so itself."""
        loaded = self.speaker.ready
        self.set_speech(on)
        if on and not loaded:  # it will not be ready in time for the reply
            self.speaker.say("My voice is back on.", wait=True)

    def _apply_speech(self) -> None:
        self.speaker.stop()
        self.speaker.voice = self.settings.speak_voice
        if self.settings.speak_replies:
            self.speaker.prepare()

    def play_sample(self, voice: str) -> None:
        self.speaker.stop()
        self.speaker.say("Good to see you. All systems are ready.", voice, wait=True)

    def on_colors(self, text: str, background: str) -> None:
        self.settings.text_color, self.settings.background_color = text, background
        self.settings.save()
        self.panel.restyle()

    def on_mouse(self, style: str, color: str) -> None:
        self.settings.save()
        self.ring.wear(style, color)
        self.ring.try_on(style, color)
        if self.dialog:
            self.dialog.show_mouse(style, color)

    def on_remember(self, note: str) -> None:
        self.settings.custom_instructions = f"{self.settings.custom_instructions.rstrip()}\n{note}".strip()
        self.settings.save()
        if self.dialog:  # keep an open Settings window from saving over it
            self.dialog.instructions.appendPlainText(note)

    # --- voice ---------------------------------------------------------------------------

    def start_listening(self, seconds: float = 0) -> None:
        """Open the microphone. For the given time, everything that is said counts. After that, the name is needed."""
        self.voice.start(self.settings.voice_model)
        self.voice.listen(seconds)

    def toggle_voice(self) -> None:
        if self.panel.listening:
            self.voice.listen(0)
            self.panel.input.setFocus()
        else:
            self.start_listening(ATTENTION_SECONDS)

    def toggle_always_listen(self) -> None:
        self.settings.always_listen = not self.settings.always_listen
        self.settings.save()
        self._apply_listening()
        if self.dialog:
            self.dialog.always_listen.setChecked(self.settings.always_listen)

    def _apply_listening(self) -> None:
        self.listen_action.setChecked(self.settings.always_listen)
        self.voice.stop()
        self.on_voice_state("off")
        if self.settings.always_listen:
            self.start_listening()

    def on_voice_state(self, state: str) -> None:
        if state != "off" and not self.voice.on:
            return  # a late message from a microphone that has been turned off
        if state == "called":
            state = "listening"
            self._called_up = self._called_up or not self.panel.isVisible()
            self.panel.set_microphone(state)
            self.panel.appear(activate=False)
        elif state == "waiting":
            if not self.settings.always_listen:
                self.voice.stop()
                state = "off"
            if self._called_up:
                self.leaving.start(1000 + 1000 * len(self.panel.reply_label.text().split()) // WORDS_PER_SECOND)
        getting_ready = {"loading": "Getting voice ready",
                         "downloading": "Downloading the voice model. This happens only once."}.get(state, "")
        self.panel.set_microphone("off" if getting_ready else state)
        if not self.brain.running:
            self.panel.set_status(getting_ready)

    def _leave(self) -> None:
        """The conversation that began with a call is over, and there was time to read the reply."""
        if not self._called_up or self.panel.listening or self.panel.question or self.brain.running or self.speaker.speaking:
            return  # not over after all. It will wait for the name again when it is
        if self.panel.isActiveWindow() or self.panel.underMouse():
            self.leaving.start(3000)
        else:
            self.hide_panel()

    def on_voice_level(self, level: float) -> None:
        self.panel.orb.level = level

    # --- settings ---------------------------------------------------------------------------

    def open_settings(self) -> None:
        if self.dialog is None:
            self.dialog = SettingsDialog(self.settings)
            self.dialog.saved.connect(self.on_settings_saved)
            self.dialog.sample_wanted.connect(self.play_sample)
            self.dialog.mouse_tried.connect(self.ring.try_on)
            self.dialog.failed.connect(self.on_error)
            self.dialog.finished.connect(self._settings_closed)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def _settings_closed(self) -> None:
        self.dialog.deleteLater()
        self.dialog = None

    def on_settings_saved(self) -> None:
        if self.settings.connection != self.connection:  # a new brain, which starts with an empty conversation
            old, self.connection = self.brain, self.settings.connection
            old.stop()
            self.brain = make_brain(self.settings, self.desktop, self.bridge)
            self.brain.take_over_from(old)
            old.close()
            self.panel.set_usage("", "")
        self.brain.settings_changed()
        self.ring.wear(self.settings.mouse_style, self.settings.mouse_color)
        self.panel.restyle()
        self.panel.clear()
        self._register_hotkey()
        self._apply_speech()
        self._apply_listening()

    # --- background watch ------------------------------------------------------------------------

    def _watch(self) -> None:
        hwnd = win.foreground()
        if hwnd and hwnd != self.desktop.last_user_window and not win.is_own_window(hwnd):
            if win.window_class(hwnd) not in SHELL_WINDOWS:
                self.desktop.last_user_window = hwnd

        down = win.key_is_down(win.VK_ESCAPE)
        now = time.monotonic()
        if down and not self._escape_down and now - self.desktop.injected_escape_at > 0.4:
            if (self.brain.running or self.speaker.speaking) and now - self._escape_at < 1.0:
                self.stop()
            self._escape_at = now
        self._escape_down = down

    def say_goodbye(self) -> None:
        self.stop()
        name = self.settings.address.strip()
        words = f"Goodbye, {name}." if name else "Goodbye."
        self.panel.show_notice(words)
        self._say(words)
        self._quit_soon()

    def _quit_soon(self) -> None:
        """Once he has finished speaking. The microphone is off right away."""
        self.voice.stop()
        self.on_voice_state("off")
        self._quit_by = time.monotonic() + GOODBYE_SECONDS
        self.quitting.start()

    def _quit_when_quiet(self) -> None:
        if time.monotonic() > self._quit_by or not (self.panel.busy or self.speaker.speaking or self.speaker.audible()):
            self.quit()

    def quit(self) -> None:
        self.quitting.stop()
        self.brain.stop()
        self.brain.close()
        self.voice.stop()
        self.speaker.stop()
        win.unregister_hotkey(HOTKEY_ID)
        self.tray.hide()
        self.app.quit()


def already_running() -> bool:
    """If Jarvis is open, ask that copy to show itself."""
    socket = QLocalSocket()
    socket.connectToServer("JarvisDesktop")
    if not socket.waitForConnected(300):
        return False
    socket.disconnectFromServer()
    return True


def main() -> int:
    if sys.stderr is None:  # pythonw has no console, and some libraries write to it anyway
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    DATA.mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(DATA / "jarvis.log", maxBytes=500_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    sys.excepthook = lambda *error: log.critical("Unhandled error", exc_info=error)

    app = QApplication(sys.argv)
    app.setApplicationName("Jarvis")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(make_icon())
    if already_running():
        return 0

    jarvis = JarvisApp(app)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    server.newConnection.connect(lambda: (server.nextPendingConnection().deleteLater(), jarvis.show_panel()))
    server.listen("JarvisDesktop")
    if QUIETLY not in sys.argv:
        QTimer.singleShot(0, jarvis.show_panel)
    elif jarvis.settings.always_listen:
        QTimer.singleShot(0, jarvis.start_listening)
    QTimer.singleShot(1000, jarvis.panel.warm_up)
    QTimer.singleShot(200, jarvis.check_account)
    if jarvis.settings.speak_replies:
        QTimer.singleShot(200, jarvis.speaker.prepare)
    if jarvis.settings.connection == "claude_api":
        QTimer.singleShot(200, claude_api.preload)
    return app.exec()
