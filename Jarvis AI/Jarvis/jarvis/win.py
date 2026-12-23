"""Thin ctypes wrappers around the Win32 calls Jarvis needs."""

import ctypes
import os
import time
import uuid
from ctypes import wintypes as w
from dataclasses import dataclass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD),
        ("dwFlags", w.DWORD), ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD),
        ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", w.DWORD), ("u", _INPUTUNION)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]


MONITORENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HMONITOR, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)

user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = w.UINT
user32.EnumDisplayMonitors.argtypes = [w.HDC, ctypes.POINTER(w.RECT), MONITORENUMPROC, w.LPARAM]
user32.GetMonitorInfoW.argtypes = [w.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.GetForegroundWindow.restype = w.HWND
user32.SetForegroundWindow.argtypes = [w.HWND]
user32.IsWindow.argtypes = [w.HWND]
user32.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
user32.GetWindowThreadProcessId.restype = w.DWORD
user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
user32.GetWindowLongPtrW.argtypes = [w.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [w.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowDisplayAffinity.argtypes = [w.HWND, w.DWORD]
user32.VkKeyScanW.argtypes = [w.WCHAR]
user32.VkKeyScanW.restype = ctypes.c_short
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.RegisterHotKey.argtypes = [w.HWND, ctypes.c_int, w.UINT, w.UINT]
user32.UnregisterHotKey.argtypes = [w.HWND, ctypes.c_int]
kernel32.GetCurrentProcess.restype = w.HANDLE
kernel32.SetProcessInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
kernel32.OpenProcess.restype = w.HANDLE
kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
kernel32.CloseHandle.argtypes = [w.HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]

WM_HOTKEY = 0x0312
VK_ESCAPE = 0x1B


# --- displays ---------------------------------------------------------------

@dataclass(frozen=True)
class Monitor:
    left: int
    top: int
    width: int
    height: int
    primary: bool

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.left + self.width and self.top <= y < self.top + self.height


def make_dpi_aware() -> None:
    """Use real pixels everywhere. Qt also does this; tests run without Qt."""
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


def full_speed() -> bool:
    """Keep Windows from moving this program to the processor's slow cores while another app has the focus.

    Jarvis works in the background most of the time, and there speech takes four times as long.
    """
    throttling = (w.ULONG * 3)(1, 1, 0)  # version 1; for execution speed; off
    return bool(kernel32.SetProcessInformation(kernel32.GetCurrentProcess(), 4, throttling, ctypes.sizeof(throttling)))


def monitors() -> list[Monitor]:
    """All displays, primary first, then left to right."""
    found: list[Monitor] = []

    def visit(handle, _dc, _rect, _param):
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            r = info.rcMonitor
            found.append(Monitor(r.left, r.top, r.right - r.left, r.bottom - r.top, bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(visit), 0)
    return sorted(found, key=lambda m: (not m.primary, m.left, m.top))


# --- windows ----------------------------------------------------------------

def foreground() -> int:
    return user32.GetForegroundWindow() or 0


def window_pid(hwnd: int) -> int:
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def is_own_window(hwnd: int) -> bool:
    return bool(hwnd) and window_pid(hwnd) == os.getpid()


def window_title(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buffer, 256)
    return buffer.value


def window_class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buffer, 256)
    return buffer.value


def window_center(hwnd: int) -> tuple[int, int] | None:
    rect = w.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2


def process_name(hwnd: int) -> str:
    handle = kernel32.OpenProcess(0x1000, False, window_pid(hwnd))  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = w.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return os.path.basename(buffer.value).lower()
    finally:
        kernel32.CloseHandle(handle)


def focus(hwnd: int) -> None:
    if hwnd and user32.IsWindow(hwnd):
        user32.SetForegroundWindow(hwnd)


def hide_from_capture(hwnd: int) -> bool:
    """Keep a window visible to the user but absent from every screenshot."""
    return bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))  # WDA_EXCLUDEFROMCAPTURE


def set_click_through(hwnd: int, enabled: bool) -> None:
    style = user32.GetWindowLongPtrW(hwnd, -20)  # GWL_EXSTYLE
    wanted = style | 0x20 if enabled else style & ~0x20  # WS_EX_TRANSPARENT
    if wanted != style:
        user32.SetWindowLongPtrW(hwnd, -20, wanted)


# --- mouse and keyboard -----------------------------------------------------

def cursor() -> tuple[int, int]:
    point = w.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def set_cursor(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))


def _send(*inputs: INPUT) -> None:
    array = (INPUT * len(inputs))(*inputs)
    if user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT)) != len(inputs):
        raise OSError("Windows blocked the input. The window may be running as administrator.")


def _mouse(flags: int, data: int = 0) -> INPUT:
    return INPUT(type=0, mi=MOUSEINPUT(dwFlags=flags, mouseData=data & 0xFFFFFFFF))


BUTTONS = {"left": (0x02, 0x04), "right": (0x08, 0x10), "middle": (0x20, 0x40)}


def button(name: str, down: bool) -> None:
    _send(_mouse(BUTTONS[name][0 if down else 1]))


def wheel(clicks: int, horizontal: bool = False) -> None:
    _send(_mouse(0x1000 if horizontal else 0x0800, clicks * 120))


VK = {
    "return": 0x0D, "enter": 0x0D, "kp_enter": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "space": 0x20,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
    "arrowup": 0x26, "arrowdown": 0x28, "arrowleft": 0x25, "arrowright": 0x27,
    "page_up": 0x21, "pageup": 0x21, "prior": 0x21, "page_down": 0x22, "pagedown": 0x22, "next": 0x22,
    "ctrl": 0x11, "control": 0x11, "control_l": 0x11, "control_r": 0x11,
    "alt": 0x12, "alt_l": 0x12, "alt_r": 0x12, "option": 0x12,
    "shift": 0x10, "shift_l": 0x10, "shift_r": 0x10,
    "super": 0x5B, "super_l": 0x5B, "super_r": 0x5B, "win": 0x5B, "windows": 0x5B,
    "meta": 0x5B, "cmd": 0x5B, "command": 0x5B,
    "caps_lock": 0x14, "capslock": 0x14, "menu": 0x5D, "print": 0x2C, "printscreen": 0x2C,
    "pause": 0x13, "num_lock": 0x90, "scroll_lock": 0x91,
    "xf86audioraisevolume": 0xAF, "volumeup": 0xAF, "xf86audiolowervolume": 0xAE, "volumedown": 0xAE,
    "xf86audiomute": 0xAD, "volumemute": 0xAD, "xf86audioplay": 0xB3, "playpause": 0xB3,
    "xf86audionext": 0xB0, "xf86audioprev": 0xB1,
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
}
PUNCTUATION = {
    "minus": "-", "plus": "+", "equal": "=", "comma": ",", "period": ".", "slash": "/",
    "backslash": "\\", "semicolon": ";", "apostrophe": "'", "grave": "`", "bracketleft": "[",
    "bracketright": "]", "asterisk": "*", "question": "?", "underscore": "_", "colon": ":",
}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5D, 0x90,
            0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB3}


def parse_combo(combo: str) -> list[int]:
    """'ctrl+shift+t' -> virtual key codes, in press order."""
    text = combo.strip()
    # A trailing "+" is the plus key itself: "ctrl++" or "+".
    parts = text[:-1].rstrip("+").split("+") + ["+"] if text.endswith("+") else text.split("+")
    codes: list[int] = []
    for part in (p.strip() for p in parts):
        if not part:
            continue
        name = part.lower()
        if name in VK:
            codes.append(VK[name])
            continue
        char = PUNCTUATION.get(name, part)
        scan = user32.VkKeyScanW(char) if len(char) == 1 else -1
        if scan == -1:
            raise ValueError(f"Unknown key: {part!r}")
        # "ctrl+C" means the C key, not ctrl+shift+c; symbols like "?" do need shift.
        if (scan >> 8) & 1 and not char.isalpha() and 0x10 not in codes:
            codes.append(0x10)
        codes.append(scan & 0xFF)
    if not codes:
        raise ValueError(f"Unknown key: {combo!r}")
    return codes


def _key(vk: int, up: bool) -> INPUT:
    flags = (0x01 if vk in EXTENDED else 0) | (0x02 if up else 0)
    return INPUT(type=1, ki=KEYBDINPUT(wVk=vk, wScan=user32.MapVirtualKeyW(vk, 0), dwFlags=flags))


def keys_down(codes: list[int]) -> None:
    for vk in codes:
        _send(_key(vk, False))


def keys_up(codes: list[int]) -> None:
    for vk in reversed(codes):
        _send(_key(vk, True))


def press(codes: list[int]) -> None:
    keys_down(codes)
    time.sleep(0.02)
    keys_up(codes)


def type_char(char: str) -> None:
    if char in "\n\t":
        press([0x0D if char == "\n" else 0x09])
        return
    raw = char.encode("utf-16-le")  # characters such as emoji take two units
    units = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
    _send(*(INPUT(type=1, ki=KEYBDINPUT(wScan=unit, dwFlags=0x04 | up)) for up in (0, 0x02) for unit in units))


def key_is_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


MODIFIER_FLAGS = {0x12: 1, 0x11: 2, 0x10: 4, 0x5B: 8}


def register_hotkey(hotkey_id: int, combo: str) -> bool:
    codes = parse_combo(combo)
    flags = 0x4000  # MOD_NOREPEAT
    for vk in codes[:-1]:
        flags |= MODIFIER_FLAGS.get(vk, 0)
    return bool(user32.RegisterHotKey(None, hotkey_id, flags, codes[-1]))


def unregister_hotkey(hotkey_id: int) -> None:
    user32.UnregisterHotKey(None, hotkey_id)


# --- COM, the way Windows offers its larger parts ------------------------------------------

ole32 = ctypes.OleDLL("ole32")
ole32.CoTaskMemFree.argtypes, ole32.CoTaskMemFree.restype = [ctypes.c_void_p], None


class GUID(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    def __init__(self, text: str) -> None:
        super().__init__()
        self.bytes[:] = uuid.UUID(text).bytes_le


def call(com: ctypes.c_void_p, method: int, *args) -> None:
    """Run a COM object's method by its number. The arguments are ctypes values. Number 2 lets go of the object."""
    address = ctypes.cast(com, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0][method]
    ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *(type(a) for a in args))(address)(com, *args)


def create(kind: str, interface: str) -> ctypes.c_void_p:
    try:
        ole32.CoInitializeEx(None, 0)
    except OSError:
        pass  # already set up on this thread
    com = ctypes.c_void_p()
    ole32.CoCreateInstance(ctypes.pointer(GUID(kind)), None, 23, ctypes.pointer(GUID(interface)), ctypes.pointer(com))
    return com


def make_shortcut(file: str, program: str, arguments: str, folder: str) -> None:
    """A .lnk file, like those on the desktop."""
    link, saver = create("00021401-0000-0000-C000-000000000046", "000214F9-0000-0000-C000-000000000046"), ctypes.c_void_p()
    try:
        for method, text in ((20, program), (11, arguments), (9, folder)):
            call(link, method, w.LPCWSTR(text))
        call(link, 0, ctypes.pointer(GUID("0000010B-0000-0000-C000-000000000046")), ctypes.pointer(saver))
        call(saver, 6, w.LPCWSTR(file), w.BOOL(True))
        call(saver, 2)
    finally:
        call(link, 2)
