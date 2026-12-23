"""A pretend desktop and panel, shared by the brain tests."""

import threading
import time
import unittest

from jarvis import win
from jarvis.desktop import ActionError, Stopped


class FakeDesktop:
    """Records actions instead of touching the real mouse and keyboard."""

    def __init__(self):
        self.cancel = threading.Event()
        self.speed = "fast"
        self.done, self.fail_on = [], None
        self.risky = False
        self.display_index = 0
        self.display = win.Monitor(0, 0, 1920, 1080, True)

    def begin(self): self.cancel.clear()
    def before_batch(self): pass
    def settle(self): pass
    def describe(self): return "Active window: 'Notepad'."
    def screenshot(self): return "/9j/"
    def zoom(self, region): self.zoomed = region; return "/9j/"
    def shot_size(self): return 1366, 768
    def is_risky_input(self): return self.risky
    def _return_focus(self): pass
    def open_app(self, name): return f"Opened {name}."
    def open_url(self, url): return f"Opened {url}."

    def sleep(self, seconds):
        if self.cancel.wait(min(seconds, 0.05)):
            raise Stopped

    def act(self, name, args):
        if self.cancel.is_set():
            raise Stopped
        if name == self.fail_on:
            raise ActionError("that failed")
        self.done.append((name, args))


class FakeUI:
    def __init__(self, approve=True):
        self.approve, self.log, self.reply = approve, [], ""
        self.idle = threading.Event()

    def busy(self, busy):
        self.idle.clear() if busy else self.idle.set()

    def status(self, value): self.log.append(("status", value))
    def reply_start(self): self.reply = ""
    def reply_text(self, value): self.reply += value
    def error(self, value): self.log.append(("error", value))
    def usage(self, text, details): self.log.append(("usage", text, details))
    def marks(self, marks, monitor, shot): self.log.append(("marks", marks))
    def colors(self, *value): self.log.append(("colors", value))
    def mouse(self, style, color): self.log.append(("mouse", style, color))
    def presence(self, presence): self.log.append(("presence", presence))
    def voice(self, on): self.log.append(("voice", on))
    def remember(self, note): self.log.append(("remember", note))

    def confirm(self, question):
        self.log.append(("confirm", question.action, question.details))
        if self.approve is not None:
            question.answer(self.approve)

    def of(self, kind): return [entry[1:] for entry in self.log if entry[0] == kind]


class BrainTestCase(unittest.TestCase):
    """Subclasses set self.brain, self.desktop and self.ui."""

    def say(self, words, wait=True):
        self.ui.idle.clear()
        self.brain.submit(words)
        if wait:
            self.finish()

    def finish(self):
        deadline = time.monotonic() + 10
        while self.brain.running and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(self.brain.running, "task did not finish")
        self.assertTrue(self.ui.idle.wait(2))

    def until(self, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.01)
