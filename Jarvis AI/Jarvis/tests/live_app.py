"""Runs the real app against the fake Claude server. Run by hand:

    .venv\\Scripts\\python.exe tests\\live_app.py

Shows the Jarvis panel for a few seconds. Close Jarvis first, or the shortcut check fails.
"""

import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_claude import FakeClaude, note, text, tool

fake = FakeClaude(
    [note("Looking for the export button."),
     tool("show_on_screen", marks=[{"kind": "circle", "x": 400, "y": 300, "radius": 40, "text": "Export is here"}])],
    [text("I circled the **export** button.")],
    [tool("ask_confirmation", action="Send this email to Sam", details="Hi Sam, see you Friday.")],
    [text("Sent.")],
    [tool("ask_confirmation", action="Delete 3 files", details="a.txt, b.txt, c.txt")],
    [text("I left the files alone.")],
    [0.5, note("Working on it."), 5.0, text("This must never show.")],
    [text("Ready again.")],
    [0.5, note("Working on it."), 5.0, text("Nor must this.")],
    [tool("set_presence", presence="dismissed")],
    [tool("set_mouse_style", style="flow"), tool("set_presence", presence="hidden")],
    [text("Out of your way.")],
)
os.environ["ANTHROPIC_BASE_URL"], os.environ["ANTHROPIC_API_KEY"] = fake.url, "test"

from jarvis import app as app_module
from jarvis import config, startup, win

scratch = Path(tempfile.mkdtemp(prefix="jarvis-test-"))
config.DATA, config.SETTINGS_FILE = scratch, scratch / "settings.json"
config.Settings(connection="claude_api", speak_replies=False, always_listen=False).save()  # never the real microphone
config.keyring.get_password = lambda *_: None  # never touch the user's saved keys
startup.SHORTCUT = scratch / "Jarvis.lnk"  # not the real Startup folder
saved_keys: dict[str, str] = {}
config.keyring.set_password = lambda _service, name, key: saved_keys.update({name: key})

failures = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global failures
    failures += not ok
    print("PASS" if ok else "FAIL", name, f"({detail})" if detail != "" else "", flush=True)


def main() -> int:
    qt = app_module.QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    qt.setWindowIcon(app_module.make_icon())
    jarvis = app_module.JarvisApp(qt)
    panel = jarvis.panel

    def until(condition, seconds: float = 6.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            qt.processEvents()
            if condition():
                return True
            time.sleep(0.01)
        return False

    def settle(seconds: float) -> None:
        until(lambda: False, seconds)

    def affinity(widget) -> int:
        value = app_module.wintypes.DWORD()
        win.user32.GetWindowDisplayAffinity(win.w.HWND(int(widget.winId())), win.ctypes.byref(value))
        return value.value

    def shown() -> str:
        return panel.reply_label.text().strip()

    registered = "already using" not in shown()
    check("shortcut registered", registered, jarvis.settings.hotkey)
    jarvis.show_panel()
    settle(0.5)
    check("panel opens", panel.isVisible() and panel.height() > 50, f"{panel.width()}x{panel.height()}")
    check("settings stay closed when a key exists", jarvis.dialog is None)
    check("panel is hidden from screenshots", affinity(panel) == 0x11)

    panel.input.setText("Where is export?")
    panel.input.returnPressed.emit()
    check("ring shows while working", until(jarvis.ring.isVisible))
    check("reply appears on screen", until(lambda: "circled" in shown() and not panel.busy), shown())
    check("mark is drawn", jarvis.marks.isVisible() and jarvis.marks.marks[0]["text"] == "Export is here")
    check("mark is hidden from screenshots", affinity(jarvis.marks) == 0x11)
    check("ring goes away when done", until(lambda: not jarvis.ring.isVisible(), 2))
    check("cost is shown", panel.cost_label.text().startswith("~$"), panel.cost_label.text())

    jarvis.on_text("Email Sam")
    check("approval is asked for", until(lambda: panel.question and panel.question_box.isVisible()),
          panel.question_title.text())
    check("marks clear on the next request", not jarvis.marks.isVisible())
    jarvis.on_heard("Go ahead.", False)
    check("words not meant for it approve nothing", panel.question is not None)
    jarvis.on_heard("Yes, go ahead.", True)
    check("spoken yes approves", until(lambda: shown() == "Sent." and not panel.busy), shown())
    check("Claude was told", "approved" in str(fake.requests[-1]["messages"][-1]))

    jarvis.on_heard("Delete those files", True)
    until(lambda: panel.question)
    jarvis.on_heard("Actually keep b.txt", True)
    check("anything but yes declines", until(lambda: "left the files" in shown() and not panel.busy), shown())
    check("the comment is passed on", "keep b.txt" in str(fake.requests[-1]["messages"][-1]))

    jarvis.on_text("Do something slow")
    until(lambda: "Working on it" in panel.status_label.text())
    real_key_state = win.key_is_down
    for down in (True, False, True, False):  # Esc twice, simulated so no window receives it
        win.key_is_down = lambda vk, down=down: down and vk == win.VK_ESCAPE
        settle(0.08)
    win.key_is_down = real_key_state
    check("Esc twice stops the task", until(lambda: not jarvis.brain.running, 8) and shown() != "This must never show.")
    jarvis.on_text("Are you there?")
    check("works again after a stop", until(lambda: shown() == "Ready again."), shown())
    until(lambda: not panel.busy)

    jarvis.on_text("Do something slow again")
    until(lambda: "Working on it" in panel.status_label.text())
    jarvis.on_heard("Okay, bye.", False)
    settle(0.3)
    check("a goodbye to someone else changes nothing", jarvis.brain.running and panel.isVisible())
    jarvis.on_heard("All right, that'll be all, thank you.", False)
    check("that will be all stops everything", not panel.isVisible() and until(lambda: not jarvis.brain.running and not panel.busy)
          and "must" not in shown())
    jarvis.show_panel()
    count = len(fake.requests)
    jarvis.on_text("I'm off to dinner, so that will be all")
    check("in other words too, without a reply", until(lambda: not panel.isVisible()) and until(lambda: not jarvis.brain.running)
          and len(fake.requests) == count + 1)
    until(lambda: not panel.busy)
    jarvis.show_panel()

    check("starts with Halo on the mouse", jarvis.ring.light.name == "Halo")
    jarvis.on_text("Put Flow on my mouse and get out of my way")
    check("hides when Claude is asked to", until(lambda: not panel.isVisible()))
    check("and stays hidden when done", until(lambda: not jarvis.brain.running and not panel.busy) and not panel.isVisible())
    check("the mouse changes, and shows it", jarvis.ring.light.name == "Flow" and jarvis.ring.isVisible()
          and config.Settings.load().mouse_style == "flow")
    jarvis.show_panel()
    count = len(fake.requests)
    jarvis.on_text("hide yourself please")
    check("hides at once when told to", not panel.isVisible() and len(fake.requests) == count)
    jarvis.show_panel()

    if registered:
        for expected, name in ((False, "shortcut hides the panel"), (True, "shortcut opens the panel")):
            win.press(win.parse_combo(jarvis.settings.hotkey))
            check(name, until(lambda: panel.isVisible() == expected, 2))
    jarvis.on_colors("#112233", "#FFEEDD")
    check("colours are saved", config.Settings.load().background_color == "#FFEEDD")
    jarvis.open_settings()
    settle(0.2)
    check("settings open", jarvis.dialog is not None and jarvis.dialog.isVisible())
    dialog = jarvis.dialog
    check("key row shows for an API key", dialog.key_row.isVisible() and not dialog.account_row.isVisible())
    check("spoken replies are off until asked for", not dialog.speak.isChecked() and not dialog.speak_row.isEnabled())
    with mock.patch.object(jarvis.speaker, "prepare"), mock.patch.object(jarvis.speaker, "say") as said:  # nothing is played
        count = len(fake.requests)
        jarvis.on_text("Turn your voice on, please")
        check("his voice can be turned on by asking", said.called and dialog.speak.isChecked() and config.Settings.load().speak_replies)
        jarvis.on_text("Jarvis, turn off TTS")
        check("and off", said.call_count == 1 and not dialog.speak.isChecked() and not config.Settings.load().speak_replies
              and "voice is off" in shown() and len(fake.requests) == count)
    check("George is the first voice", dialog.speak_voice.currentText() == "George (British)")
    check("the switches show how things are", not dialog.always_listen.isChecked() and not dialog.startup.isChecked())
    check("so does the mouse style", dialog.mouse_style.currentText() == "Flow" and dialog.own_color.isHidden())
    dialog.mouse_style.setCurrentIndex(dialog.mouse_style.findData("fire"))
    dialog.mouse_color.set_color("#00CC44")
    check("a style can be tried on", jarvis.ring.light.name == "Fire" and config.Settings.load().mouse_style == "flow")
    dialog.startup.setChecked(True)
    jarvis.on_remember("Likes tea.")
    check("a note reaches open Settings", dialog.instructions.toPlainText() == "Likes tea.")
    dialog.connection.setCurrentIndex(dialog.connection.findData("gemini"))
    settle(0.2)
    check("Gemini models show", dialog.gemini_model.isVisible() and not dialog.model.isVisible())
    dialog.key.setText(" gemini-test ")
    dialog.address.setText("Boss")
    dialog._save()
    settle(0.2)
    stored = config.Settings.load()
    check("settings are saved", (stored.connection, stored.address, stored.custom_instructions) == ("gemini", "Boss", "Likes tea."))
    check("the mouse too", (stored.mouse_style, stored.mouse_color) == ("fire", "#00CC44"))
    check("the key goes to Credential Manager only", saved_keys == {"gemini_api_key": "gemini-test"}
          and "gemini-test" not in config.SETTINGS_FILE.read_text("utf-8"))
    check("Jarvis switches to Gemini", type(jarvis.brain).__name__ == "GeminiBrain")
    check("starts with Windows from now on", startup.is_on())
    with mock.patch.object(jarvis, "start_listening") as start:
        panel.listen_clicked.emit()
        check("always listening can be turned on in the menu", start.called and config.Settings.load().always_listen
              and jarvis.listen_action.isChecked())
        panel.listen_clicked.emit()
        check("and off", start.call_count == 1 and not config.Settings.load().always_listen)
    check("requests were valid", not fake.problems, fake.problems or "")
    with mock.patch.object(jarvis.app, "quit") as closed:
        jarvis.show_panel()
        jarvis.on_text("Shut down the PC tonight?")
        check("quits only when it is meant itself", not jarvis.quitting.isActive())
        jarvis.on_text("quit please")
        check("says goodbye", shown() == "Goodbye, Boss.", shown())
        check("and quits by itself", until(lambda: closed.called, 10) and not jarvis.voice.on and not jarvis.tray.isVisible())
    return failures


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(1 if code else 0)
