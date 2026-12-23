"""The computer Jarvis operates: screenshots, mouse, keyboard, opening apps.

Coordinates coming from the model are pixels in the last screenshot of the
current display. This file is provider-neutral, so another AI can drive it too.
"""

import base64
import difflib
import io
import json
import math
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from urllib.parse import urlsplit

from PIL import Image, ImageGrab

from . import win

# About 1280x720 to 1366x768 is the sweet spot for click accuracy, speed and cost.
SHOT_PIXELS = 1366 * 768
MOVE_SECONDS = {"deliberate": 0.65, "balanced": 0.22, "fast": 0.0}
SETTLE_SECONDS = {"deliberate": 0.7, "balanced": 0.4, "fast": 0.25}
USER_IDLE_SECONDS = 0.8

TERMINALS = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe",
    "openconsole.exe", "wsl.exe", "bash.exe", "mintty.exe", "regedit.exe",
}


class ActionError(Exception):
    """An action could not be done. The message goes back to the model."""


class UserTookOver(ActionError):
    """The person moved the mouse while Jarvis was acting."""


class Stopped(Exception):
    """The person pressed Stop."""


class Desktop:
    def __init__(self) -> None:
        self.speed = "balanced"
        self.cancel = threading.Event()
        self.panel_hwnd = 0
        self.last_user_window = 0  # last focused window that isn't Jarvis itself
        self.injected_escape_at = 0.0
        self.display_index = 0
        self._expected: tuple[int, int] | None = None
        self._window_at_shot = 0
        self._apps: dict[str, str] = {}
        threading.Thread(target=self._load_apps, daemon=True).start()

    # --- displays and screenshots -------------------------------------------

    @property
    def display(self) -> win.Monitor:
        screens = win.monitors()
        if not screens:
            raise ActionError("No display is available. The PC may be locked.")
        return screens[min(self.display_index, len(screens) - 1)]

    def shot_size(self) -> tuple[int, int]:
        d = self.display
        scale = min(1.0, math.sqrt(SHOT_PIXELS / (d.width * d.height)))
        return max(1, round(d.width * scale)), max(1, round(d.height * scale))

    def follow_active_window(self) -> None:
        """Look at whichever display the person is working on."""
        center = win.window_center(self._target_window())
        for i, monitor in enumerate(win.monitors()):
            if center and monitor.contains(*center):
                self.display_index = i

    def describe(self) -> str:
        screens = win.monitors()
        title = win.window_title(self._target_window()) or "none"
        text = f"Local time: {datetime.now():%A %d %B %Y, %H:%M}. Active window: {title!r}."
        if len(screens) > 1:
            listing = ", ".join(
                f"{i + 1} ({m.width}x{m.height}{', primary' if m.primary else ''})" for i, m in enumerate(screens)
            )
            text += f" You are seeing display {self.display_index + 1}. Displays: {listing}."
        return text

    def screenshot(self) -> str:
        d = self.display
        self._window_at_shot = win.foreground()
        return self._grab((d.left, d.top, d.left + d.width, d.top + d.height), self.shot_size())

    def zoom(self, region) -> str:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            raise ActionError("region must be [x0, y0, x1, y1]")
        x0, y0 = self._to_screen(region[:2], edge=True)
        x1, y1 = self._to_screen(region[2:], edge=True)
        if x1 - x0 < 2 or y1 - y0 < 2:
            raise ActionError("region is empty")
        width, height = self.shot_size()
        scale = min(width / (x1 - x0), height / (y1 - y0))
        size = max(1, round((x1 - x0) * scale)), max(1, round((y1 - y0) * scale))
        return self._grab((x0, y0, x1, y1), size)

    @staticmethod
    def _grab(box, size) -> str:
        try:
            image = ImageGrab.grab(box, all_screens=True)
        except OSError as err:
            raise ActionError("Could not capture the screen. The PC may be locked.") from err
        if image.size != size:
            image = image.resize(size, Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=85, subsampling=0)
        return base64.standard_b64encode(buffer.getvalue()).decode("ascii")

    def _to_screen(self, point, edge: bool = False) -> tuple[int, int]:
        width, height = self.shot_size()
        try:
            x, y = (float(v) for v in point)
        except (TypeError, ValueError):
            raise ActionError(f"{point!r} is not an [x, y] coordinate") from None
        limit = 1 if edge else 0  # a region's far edge may equal the screen size
        if not (0 <= x < width + limit and 0 <= y < height + limit):
            raise ActionError(f"[{x:g}, {y:g}] is outside the {width}x{height} screenshot")
        d = self.display
        return d.left + round(x * d.width / width), d.top + round(y * d.height / height)

    def _to_shot(self, x: int, y: int) -> tuple[int, int]:
        d, (width, height) = self.display, self.shot_size()
        return round((x - d.left) * width / d.width), round((y - d.top) * height / d.height)

    # --- sharing control with the person --------------------------------------

    def begin(self) -> None:
        """Start of a task: put focus back where the person was working."""
        self.cancel.clear()
        self._expected = None
        self._return_focus()
        self.follow_active_window()

    def before_batch(self) -> None:
        """The person always has priority: wait until they let go of the mouse."""
        if self._user_moved():
            self._wait_for_idle_mouse()
            if win.foreground() != self._window_at_shot:
                raise UserTookOver("The user used the computer in the meantime. Check the new screenshot.")

    def settle(self) -> None:
        self.sleep(SETTLE_SECONDS[self.speed])

    def sleep(self, seconds: float) -> None:
        if self.cancel.wait(seconds):
            raise Stopped

    def _user_moved(self) -> bool:
        if self._expected is None:
            return False
        x, y = win.cursor()
        return abs(x - self._expected[0]) > 6 or abs(y - self._expected[1]) > 6

    def _check(self) -> None:
        if self.cancel.is_set():
            raise Stopped
        if self._user_moved():
            self._wait_for_idle_mouse()
            raise UserTookOver("The user moved the mouse and took over. Check the new screenshot before continuing.")

    def _wait_for_idle_mouse(self) -> None:
        last, since = win.cursor(), time.monotonic()
        while time.monotonic() - since < USER_IDLE_SECONDS:
            self.sleep(0.05)
            now = win.cursor()
            if now != last or win.key_is_down(0x01):
                last, since = now, time.monotonic()
        self._expected = last

    def _target_window(self) -> int:
        current = win.foreground()
        return self.last_user_window if win.is_own_window(current) or not current else current

    def _return_focus(self) -> None:
        if win.is_own_window(win.foreground()):
            win.focus(self.last_user_window)
            time.sleep(0.08)

    def is_risky_input(self) -> bool:
        """True when typing would go to a command line, the Run box or the registry."""
        hwnd = self._target_window()
        if win.process_name(hwnd) in TERMINALS:
            return True
        return win.window_class(hwnd) == "#32770" and win.window_title(hwnd) == "Run"

    # --- actions ----------------------------------------------------------------

    def act(self, name: str, args: dict) -> str | None:
        """Run one action. Returns text for the model, or None for a plain OK."""
        self._check()
        method = getattr(self, f"_do_{name}", None)
        if method is None:
            raise ActionError(f"{name} is not supported")
        try:
            return method(args)
        except (KeyError, TypeError, ValueError, OSError) as err:
            raise ActionError(f"{name} failed: {err}") from err

    def _move(self, x: int, y: int) -> None:
        start = win.cursor()
        distance = math.dist(start, (x, y))
        seconds = MOVE_SECONDS[self.speed] * min(1.0, 0.35 + distance / 900)
        steps = int(seconds / 0.012)
        self._expected = start
        for i in range(1, steps):
            t = i / steps
            eased = t * t * (3 - 2 * t)
            here = round(start[0] + (x - start[0]) * eased), round(start[1] + (y - start[1]) * eased)
            win.set_cursor(*here)
            self._expected = here
            self.sleep(0.012)
            self._check()
        win.set_cursor(x, y)
        self._expected = (x, y)

    def _goto(self, args: dict, key: str = "coordinate") -> None:
        if args.get(key) is not None:
            self._move(*self._to_screen(args[key]))
            self.sleep(0.03)

    def _click(self, args: dict, button: str = "left", count: int = 1) -> None:
        modifiers = win.parse_combo(args["text"]) if args.get("text") else []
        self._goto(args)
        with self._through_panel():
            win.keys_down(modifiers)
            try:
                for i in range(count):
                    if i:
                        time.sleep(0.06)
                    win.button(button, True)
                    time.sleep(0.02)
                    win.button(button, False)
            finally:
                win.keys_up(modifiers)
            time.sleep(0.03)

    def _through_panel(self):
        """Jarvis's panel is invisible in screenshots, so clicks must pass through it."""
        return _ClickThrough(self.panel_hwnd)

    def _do_left_click(self, a): self._click(a)
    def _do_right_click(self, a): self._click(a, "right")
    def _do_middle_click(self, a): self._click(a, "middle")
    def _do_double_click(self, a): self._click(a, count=2)
    def _do_triple_click(self, a): self._click(a, count=3)

    def _do_mouse_move(self, a):
        self._move(*self._to_screen(a["coordinate"]))

    def _do_left_click_drag(self, a):
        end = self._to_screen(a["coordinate"])
        modifiers = win.parse_combo(a["text"]) if a.get("text") else []
        self._goto(a, "start_coordinate")
        with self._through_panel():
            win.keys_down(modifiers)
            win.button("left", True)
            try:
                self.sleep(0.08)
                self._move(*end)
                self.sleep(0.08)
            finally:
                win.button("left", False)
                win.keys_up(modifiers)

    def _do_left_mouse_down(self, a):
        with self._through_panel():
            win.button("left", True)

    def _do_left_mouse_up(self, a):
        with self._through_panel():
            win.button("left", False)

    def _do_cursor_position(self, a):
        x, y = self._to_shot(*win.cursor())
        return f"X={x},Y={y}"

    def _do_scroll(self, a):
        amount = int(a.get("scroll_amount", 3))
        if not 0 < amount <= 50:
            raise ActionError("scroll_amount must be between 1 and 50")
        direction = a["scroll_direction"]
        if direction not in ("up", "down", "left", "right"):
            raise ActionError("scroll_direction must be up, down, left or right")
        modifiers = win.parse_combo(a["text"]) if a.get("text") else []
        self._goto(a)
        step = 1 if direction in ("up", "right") else -1
        with self._through_panel():
            win.keys_down(modifiers)
            try:
                for _ in range(amount):
                    win.wheel(step, horizontal=direction in ("left", "right"))
                    self.sleep(0.015)
            finally:
                win.keys_up(modifiers)

    def _do_type(self, a):
        text = str(a["text"]).replace("\r\n", "\n")
        self._return_focus()
        for i, char in enumerate(text):
            if i % 10 == 0:
                self._check()
            win.type_char(char)
            time.sleep(0.004)

    def _do_key(self, a):
        repeat = int(a.get("repeat") or 1)
        if not 1 <= repeat <= 100:
            raise ActionError("repeat must be between 1 and 100")
        text = re.sub(r"(?<=\w)\s*\+\s*(?=\w)", "+", str(a["text"]))  # "ctrl + c" -> "ctrl+c"
        combos = [win.parse_combo(part) for part in text.split()]
        if not combos:
            raise ActionError("text must name a key")
        self._return_focus()
        for _ in range(repeat):
            for codes in combos:
                self._check()
                if win.VK_ESCAPE in codes:
                    self.injected_escape_at = time.monotonic()
                win.press(codes)
                self.sleep(0.03)

    def _do_hold_key(self, a):
        seconds = float(a["duration"])
        if not 0 < seconds <= 15:
            raise ActionError("duration must be 15 seconds or less")
        codes = win.parse_combo(a["text"])
        self._return_focus()
        if win.VK_ESCAPE in codes:
            self.injected_escape_at = time.monotonic() + seconds
        win.keys_down(codes)
        try:
            self.sleep(seconds)
        finally:
            win.keys_up(codes)

    def _do_wait(self, a):
        seconds = float(a["duration"])
        if not 0 <= seconds <= 30:
            raise ActionError("duration must be 30 seconds or less")
        self.sleep(seconds)

    # --- shortcuts that save many clicks ----------------------------------------

    def _load_apps(self) -> None:
        command = (
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
            "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"
        )
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            entries = json.loads(result.stdout.decode("utf-8-sig"))
            entries = entries if isinstance(entries, list) else [entries]
            self._apps = {e["Name"]: e["AppID"] for e in entries}
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            self._apps = {}  # Jarvis can still use the Start menu by hand

    def find_app(self, name: str) -> str:
        """Best Start menu match for a spoken app name."""
        if not self._apps:
            raise ActionError("The app list isn't available. Use the Start menu instead.")
        wanted = name.strip().lower()
        names = sorted(self._apps, key=len)
        for test in (str.__eq__, str.startswith, str.__contains__):
            for candidate in names:
                if wanted and test(candidate.lower(), wanted):
                    return candidate
        close = difflib.get_close_matches(name, names, n=5, cutoff=0.5)
        hint = f" Similar: {', '.join(close)}." if close else ""
        raise ActionError(f"No installed app is called {name!r}.{hint}")

    def open_app(self, name: str) -> str:
        self._check()
        match = self.find_app(name)
        os.startfile(f"shell:AppsFolder\\{self._apps[match]}")
        self.sleep(1.2)
        return f"Opened {match}."

    def open_url(self, url: str) -> str:
        self._check()
        url = url if "://" in url else f"https://{url}"
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ActionError("Only http and https web addresses can be opened.")
        os.startfile(url)
        self.sleep(1.5)
        return f"Opened {url} in the default browser."


class _ClickThrough:
    def __init__(self, hwnd: int) -> None:
        self.hwnd = hwnd

    def __enter__(self) -> None:
        if self.hwnd:
            win.set_click_through(self.hwnd, True)

    def __exit__(self, *_exc) -> None:
        if self.hwnd:
            win.set_click_through(self.hwnd, False)
