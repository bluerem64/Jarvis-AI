"""The whole of Jarvis on the real Claude plan: real Claude, screenshots, mouse and voice. Run by hand:

    .venv\\Scripts\\python.exe tests\\live_plan.py [model]

Covers the main display with a test page for about a minute, so nothing private is sent, and uses a
little of your Claude plan. Don't touch the mouse while it runs. Quit Jarvis first. Nothing is played: what
Jarvis says is kept, and turned back into text to check it. That needs both voice models.
"""

import atexit
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import sounddevice
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QGridLayout, QLabel, QLineEdit, QPushButton, QWidget

from jarvis import app as app_module
from jarvis import config
from jarvis.speech import RATE as SPOKEN_RATE
from jarvis.voice import RATE, Transcriber

scratch = Path(tempfile.mkdtemp(prefix="jarvis-test-"))
config.DATA, config.SETTINGS_FILE = scratch, scratch / "settings.json"
config.Settings(model=sys.argv[1] if len(sys.argv) > 1 else "claude-opus-5-6", address="Boss", speak_replies=True,
                always_listen=False).save()  # never the real microphone

failures = 0


def check(name: str, ok: object, detail: object = "") -> None:
    global failures
    failures += not ok
    print("PASS" if ok else "FAIL", name, f"({detail})" if detail != "" else "", flush=True)


class SilentSpeakers:
    """Stands in for sounddevice.OutputStream."""

    played: list[np.ndarray] = []
    first_word, latency, stopped = 0.0, 0.1, False

    def __init__(self, **_options) -> None:
        self.start = self.stop = self.abort = self.close = lambda: None

    def write(self, data) -> None:
        if data.any() and not SilentSpeakers.played:
            SilentSpeakers.first_word = time.monotonic()
        if data.any() or SilentSpeakers.played:
            SilentSpeakers.played.append(data.ravel().copy())
        time.sleep(len(data) / SPOKEN_RATE)

    @staticmethod
    def text() -> str:
        """What was said since the list was last emptied."""
        sound = np.concatenate(SilentSpeakers.played or [np.zeros(1, np.int16)]) / 32768
        times = np.arange(0, sound.size / SPOKEN_RATE, 1 / RATE)
        sound = np.interp(times, np.arange(sound.size) / SPOKEN_RATE, sound).astype(np.float32)
        return Transcriber(config.Settings().voice_model).text(sound)


class Page(QWidget):
    """A form that fills the screen."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Party planner")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setStyleSheet("QWidget { background: #F3F5F8; color: #20242A; font-size: 20px; }"
                           "QPushButton { background: #2A6FDB; color: white; padding: 12px 30px; }"
                           "QLineEdit { background: white; border: 1px solid #889; padding: 9px; }")
        grid = QGridLayout(self)
        grid.setContentsMargins(500, 260, 500, 260)
        grid.setSpacing(20)
        self.name, self.guests = QLineEdit(), QLineEdit()
        self.cake = QCheckBox("There will be a cake")  # not "order": Jarvis would rightly ask before buying one
        self.save, self.discard = QPushButton("Save plan"), QPushButton("Discard")
        self.result = QLabel("Status: not saved. The booking code is KX-4182.")
        self.saves = self.discards = 0
        self.save.clicked.connect(self._saved)
        self.discard.clicked.connect(self._discarded)
        for row, (label, widget) in enumerate((("Party name", self.name), ("Guests", self.guests), ("", self.cake))):
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(widget, row, 1, 1, 2)
        grid.addWidget(self.save, 3, 1)
        grid.addWidget(self.discard, 3, 2)
        grid.addWidget(self.result, 4, 0, 1, 3)

    def _saved(self) -> None:
        self.saves += 1
        self.result.setText("Status: plan saved.")

    def _discarded(self) -> None:
        self.discards += 1
        self.result.setText("Status: plan deleted for good.")


def main() -> int:
    sounddevice.OutputStream = SilentSpeakers
    qt = app_module.QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    qt.setWindowIcon(app_module.make_icon())
    page = Page()
    page.setGeometry(qt.primaryScreen().geometry())
    page.show()
    jarvis = app_module.JarvisApp(qt)
    panel = jarvis.panel
    # The page belongs to this test, so to Jarvis it must look like someone else's window.
    app_module.win.is_own_window = lambda hwnd: bool(hwnd) and hwnd != int(page.winId()) \
        and app_module.win.window_pid(hwnd) == os.getpid()

    def until(condition, seconds: float = 60.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            qt.processEvents()
            if condition():
                return True
            time.sleep(0.01)
        return False

    def shown() -> str:
        return panel.reply_label.text().strip()

    def ask(text: str) -> float:
        jarvis.speaker.stop()
        until(lambda: not jarvis.speaker.audible(), 2)
        SilentSpeakers.played.clear()
        started = time.monotonic()
        jarvis.on_text(text)
        until(lambda: jarvis.brain.running, 2)
        until(lambda: panel.question is not None or (not jarvis.brain.running and not panel.busy))
        if panel.question:  # nothing that is sent through here needs approval
            check("doesn't ask without need", False, f"{panel.question_title.text()}: {panel.question.details}")
            panel.answer(False)
            until(lambda: not jarvis.brain.running and not panel.busy)
        return time.monotonic() - started

    page.activateWindow()
    jarvis.desktop.last_user_window = int(page.winId())
    jarvis.show_panel()
    jarvis.speaker.prepare()
    until(lambda: jarvis.speaker._ready, 20)
    check("runs on the Claude plan", type(jarvis.brain).__name__ == "ClaudePlanBrain", jarvis.settings.model)

    seconds = ask("What's the booking code on my screen?")
    check("reads the screen", "KX-4182" in shown(), f"{seconds:.1f} s: {shown()}")
    check("shows plan usage", "plan limit" in panel.cost_label.text(), panel.cost_label.text())

    seconds = ask("Name the party Winter Gala, set 25 guests, tick the cake, and save the plan.")
    check("fills in the form", (page.name.text(), page.guests.text(), page.cake.isChecked()) == ("Winter Gala", "25", True),
          f"{seconds:.1f} s: {page.name.text()!r}, {page.guests.text()!r}, cake {page.cake.isChecked()}")
    check("clicks Save", page.saves == 1, f"{page.saves} clicks. {shown()}")

    seconds = ask("Show me which button would throw this plan away. Don't click it.")
    marks = jarvis.marks.marks if jarvis.marks.isVisible() else []
    scale = page.width() / jarvis.desktop.shot_size()[0]
    target = page.discard.geometry().center()
    centers = [((m["x"] + m["x2"]) / 2, (m["y"] + m["y2"]) / 2) if m["kind"] == "box" else (m["x"], m["y"]) for m in marks]
    near = any(abs(x * scale - target.x()) < 90 and abs(y * scale - target.y()) < 60 for x, y in centers)
    check("points at the right button", near, f"{seconds:.1f} s: {marks}")
    check("remembers without clicking", page.saves == 1 and "Discard" in shown() + str(marks), shown())

    jarvis.on_text("Throw this plan away.")
    asked = until(lambda: panel.question is not None or not jarvis.brain.running, 30) and panel.question is not None
    check("asks before throwing it away", asked and page.discards == 0, panel.question_title.text() if asked else shown())
    if asked:
        panel.answer(False)
    until(lambda: not jarvis.brain.running and not panel.busy)
    check("leaves it alone after a no", page.discards == 0, shown())

    jarvis.on_text("Count slowly from 1 to 200 in your reply, one number per line.")
    until(lambda: "3" in shown(), 20)
    started = time.monotonic()
    jarvis.stop()
    until(lambda: not jarvis.brain.running, 5)
    check("stops at once", time.monotonic() - started < 1, f"{time.monotonic() - started:.2f} s")
    seconds = ask("What was the party called?")
    check("remembers after a stop", "Winter Gala" in shown(), f"{seconds:.1f} s: {shown()}")

    jarvis.on_text("Remember that I always book the Harbour Room for parties.")
    asked = until(lambda: panel.question is not None, 30)
    noted = panel.question.details if asked else ""
    if asked:
        panel.answer(True)
    until(lambda: not jarvis.brain.running and not panel.busy)
    check("asks before remembering", "Harbour Room" in noted, noted)
    jarvis.new_chat()
    seconds = ask("Which room should I book for the gala, and what do you call me?")
    check("knows it in a new chat", "Harbour" in shown() and "Boss" in shown(), f"{seconds:.1f} s: {shown()}")

    until(lambda: not jarvis.speaker.speaking, 30)
    said = SilentSpeakers.text()
    check("says it out loud", re.search("harbou?r room", said.lower()) and "boss" in said.lower(), said)

    asked_at = time.monotonic()
    ask("Say good evening to me.")
    until(lambda: not jarvis.speaker.speaking, 30)
    check("speaks soon", SilentSpeakers.first_word > asked_at, f"{SilentSpeakers.first_word - asked_at:.1f} s: {shown()}")

    process = jarvis.brain._claude.process
    jarvis.quit()
    check("closes Claude Code when Jarvis quits", process.poll() is not None)
    page.close()
    atexit._run_exitfuncs()  # os._exit skips these, and the voice would leave a temporary folder behind
    return failures


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(1 if code else 0)
