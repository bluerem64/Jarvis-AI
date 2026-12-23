"""Checks real screenshots, mouse and keyboard on this PC. Run by hand:

    .venv\\Scripts\\python.exe tests\\live_desktop.py

It opens its own small window and only clicks and types inside it. It takes the
mouse for a few seconds, so leave the mouse alone until it closes.
"""

import base64
import io
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from jarvis import win
from jarvis.desktop import ActionError, Desktop, Stopped, UserTookOver
from jarvis.overlay import CursorRing

checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    checks.append((name, bool(ok), str(detail)))


def picture(data: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")


class Finished(QObject):
    fire = Signal()


class Target(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Jarvis self-test")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor("#FF00FF"))  # easy to find in a screenshot
        self.setPalette(palette)
        self.clicks = 0
        self.button = QPushButton("Click target")
        self.button.clicked.connect(lambda: setattr(self, "clicks", self.clicks + 1))
        self.editor = QPlainTextEdit()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 40, 40, 40)
        layout.addWidget(self.button)
        layout.addWidget(self.editor)
        self.resize(460, 320)


def main() -> int:
    app = QApplication([])
    desktop = Desktop()
    desktop.speed = "fast"
    win.is_own_window = lambda hwnd: False  # here the test window is the "other app"
    window = Target()
    area = app.primaryScreen().availableGeometry()
    window.move(area.center().x() - 230, area.center().y() - 100)
    window.show()
    window.activateWindow()

    # A stand-in for Jarvis's panel, covering the button: clicks must go through it.
    cover = QWidget()
    cover.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
    cover.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    cover.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    cover_fill = QWidget(cover)
    cover_fill.setStyleSheet("background: #00FF00")
    ring = CursorRing()
    places: dict[str, tuple[int, int]] = {}

    def cover_button() -> None:
        corner = window.button.mapToGlobal(window.button.rect().topLeft())
        cover.setGeometry(corner.x(), corner.y(), window.button.width(), window.button.height())
        cover_fill.resize(cover.size())
        cover.show()
        cover.raise_()
        check("panel can be hidden from screenshots", win.hide_from_capture(int(cover.winId())))
        desktop.panel_hwnd = int(cover.winId())
        ring.set_active(True)
        ratio = window.devicePixelRatio()
        origin = app.primaryScreen().geometry().topLeft()
        for name, widget in (("button", window.button), ("editor", window.editor)):
            center = widget.mapToGlobal(widget.rect().center())
            physical = [round(origin.x() + (center.x() - origin.x()) * ratio),
                        round(origin.y() + (center.y() - origin.y()) * ratio)]
            places[name] = desktop._to_shot(*physical)

    test_window = int(window.winId())
    finished = Finished()
    finished.fire.connect(app.quit)

    def keyboard(name: str, args: dict) -> None:
        """Never send keys anywhere but the test window."""
        if win.foreground() != test_window:
            raise RuntimeError("the test window lost focus, so the test stopped")
        desktop.act(name, args)

    def run() -> None:
        try:
            time.sleep(0.6)
            width, height = desktop.shot_size()
            shot = picture(desktop.screenshot())
            check("screenshot size", shot.size == (width, height), shot.size)
            pixels = shot.resize((width // 4, height // 4), Image.Resampling.NEAREST).get_flattened_data()
            check("test window is in the screenshot", sum(r > 200 and g < 80 and b > 200 for r, g, b in pixels) > 300)
            check("covering panel is not in it", not any(r < 60 and g > 200 and b < 60 for r, g, b in pixels))

            desktop.act("left_click", {"coordinate": list(places["button"])})
            time.sleep(0.2)
            check("click passes through the panel", window.clicks == 1, window.clicks)

            desktop.speed = "balanced"
            desktop.act("left_click", {"coordinate": list(places["editor"])})
            keyboard("type", {"text": "Hello, Wörld! 🚀 {a+b}\nline two"})
            time.sleep(0.3)
            check("typing", window.editor.toPlainText() == "Hello, Wörld! 🚀 {a+b}\nline two", window.editor.toPlainText())
            keyboard("key", {"text": "Home"})
            keyboard("key", {"text": "ctrl + End"})
            keyboard("key", {"text": "x", "repeat": 3})
            keyboard("key", {"text": "shift+a"})
            keyboard("key", {"text": "question"})
            time.sleep(0.2)
            check("keys and shortcuts", window.editor.toPlainText().endswith("line twoxxxA?"), window.editor.toPlainText())
            desktop.act("triple_click", {"coordinate": list(places["editor"])})
            check("zoom", max(picture(desktop.zoom([100, 100, 300, 200])).size) == width)
            x, y = places["editor"]
            check("cursor position", desktop.act("cursor_position", {}) == f"X={x},Y={y}")

            for name, args in (("left_click", {"coordinate": [99999, 5]}), ("key", {"text": "nosuchkey"}),
                               ("scroll", {"scroll_direction": "sideways"}), ("wait", {"duration": 999})):
                try:
                    desktop.act(name, args)
                    check(f"rejects bad {name}", False)
                except ActionError as err:
                    check(f"rejects bad {name}", not isinstance(err, UserTookOver), err)

            # Someone else moving the mouse must pause Jarvis.
            here = win.cursor()
            threading.Timer(0.05, lambda: win.set_cursor(here[0] + 60, here[1] + 40)).start()
            time.sleep(0.1)
            try:
                desktop.act("left_click", {"coordinate": list(places["editor"])})
                check("yields to the user's mouse", False)
            except UserTookOver:
                check("yields to the user's mouse", True)

            desktop.cancel.set()
            try:
                desktop.act("type", {"text": "must not appear"})
                check("stop blocks actions", False)
            except Stopped:
                check("stop blocks actions", "must" not in window.editor.toPlainText())

            for _ in range(80):
                if desktop._apps:
                    break
                time.sleep(0.1)
            check("finds installed apps", bool(desktop._apps), f"{len(desktop._apps)} apps")
            check("matches an app by name", desktop.find_app("notepad").lower().startswith("notepad"))
            screens = win.monitors()
            for index in range(len(screens)):
                desktop.display_index = index
                check(f"captures display {index + 1}", picture(desktop.screenshot()).size == desktop.shot_size())
        except Exception as err:  # report it rather than hang
            check("no unexpected error", False, repr(err))
        finally:
            finished.fire.emit()  # quitting from this thread would deadlock Qt

    QTimer.singleShot(300, cover_button)
    QTimer.singleShot(500, lambda: threading.Thread(target=run, daemon=True).start())
    QTimer.singleShot(45_000, app.quit)
    app.exec()
    for name, ok, detail in checks:
        print("PASS" if ok else "FAIL", name, f"({detail})" if detail else "")
    return 0 if checks and all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
