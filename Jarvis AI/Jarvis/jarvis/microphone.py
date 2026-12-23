"""The microphone as Windows offers it to speech apps: without the PC's own sound, and with less noise.

That is what lets someone talk over Jarvis: his voice, music and videos are taken out of what is heard.
The sounddevice package can't ask for this, so this talks to Windows directly. It follows the microphone
chosen in Windows, also when that changes or is unplugged.
"""

import ctypes
import time
from collections.abc import Callable, Iterator
from ctypes import POINTER, c_void_p, pointer
from ctypes import wintypes as w

import numpy as np

from .win import GUID, call, create, ole32

RATE = 16_000
FRAME = 512  # 32 ms

SPEECH = 9  # the kind of sound we ask Windows for: AudioCategory_Speech
EVENT_DRIVEN, CONVERT = 0x00040000, 0x88000000  # wake us for new sound; convert it to the format we want
SILENT = 2

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateEventW.restype = w.HANDLE
kernel32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
kernel32.CloseHandle.argtypes = [w.HANDLE]


class Format(ctypes.Structure):  # WAVEFORMATEX
    _pack_ = 1
    _fields_ = [("tag", w.WORD), ("channels", w.WORD), ("rate", w.DWORD), ("bytes_per_second", w.DWORD),
                ("block", w.WORD), ("bits", w.WORD), ("extra", w.WORD)]


class Properties(ctypes.Structure):  # AudioClientProperties
    _fields_ = [("size", w.UINT), ("offload", w.BOOL), ("category", ctypes.c_int), ("options", ctypes.c_int)]


class Effect(ctypes.Structure):  # AUDIO_EFFECT
    _fields_ = [("id", GUID), ("can_set", w.BOOL), ("on", ctypes.c_int)]


AUDIO_CLIENT = GUID("726778CD-F60A-4EDA-82DE-E47610CD78AA")
CAPTURE_CLIENT = GUID("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
EFFECTS_MANAGER = GUID("4460B3AE-4B44-4527-8676-7548A8ACD260")
ECHO_CANCELLATION = GUID("6F64ADBE-8211-11E2-8C70-2C27D7F001FA")


class Microphone:
    def __init__(self, category: int = SPEECH) -> None:
        self.category = category
        self.removes_echo = False  # known once frames arrive
        self._held: list[c_void_p] = []  # COM objects to let go of

    def frames(self, live: Callable[[], bool]) -> Iterator[np.ndarray]:
        """Sound as it is heard, in pieces of FRAME samples, for as long as `live` says so."""
        enumerator = create("BCDE0395-E52F-467C-8E3D-C4579291692E", "A95664D2-9614-4F35-A746-DE8DB63617E6")
        event = kernel32.CreateEventW(None, False, False, None)
        try:
            while live():
                device, name = self._default(enumerator)
                try:
                    yield from self._read(device, event, live, lambda: self._default(enumerator, keep=False)[1] == name)
                except OSError:
                    if self._default(enumerator, keep=False)[1] == name:  # not simply unplugged
                        raise
                finally:
                    self._let_go()
        finally:
            kernel32.CloseHandle(event)
            call(enumerator, 2)

    def _get(self, com: c_void_p, method: int, *args) -> c_void_p:
        """Run a method that hands over another object in its last argument."""
        found = c_void_p()
        call(com, method, *args, pointer(found))
        self._held.append(found)
        return found

    def _let_go(self) -> None:
        while self._held:
            call(self._held.pop(), 2)

    def _default(self, enumerator: c_void_p, keep: bool = True) -> tuple[c_void_p, str]:
        """The microphone chosen in Windows, and its name."""
        device = self._get(enumerator, 4, ctypes.c_int(1), ctypes.c_int(0))
        text = c_void_p()
        call(device, 5, pointer(text))
        name = ctypes.wstring_at(text)
        ole32.CoTaskMemFree(text)
        if not keep:
            call(self._held.pop(), 2)
        return device, name

    def _read(self, device: c_void_p, event: int, live: Callable[[], bool], chosen: Callable[[], bool]) -> Iterator[np.ndarray]:
        client = self._get(device, 3, pointer(AUDIO_CLIENT), w.DWORD(23), c_void_p())
        try:
            call(client, 16, pointer(Properties(ctypes.sizeof(Properties), False, self.category, 0)))
        except OSError:
            pass  # an old driver. It works, but it hears the PC's own sound
        call(client, 3, ctypes.c_int(0), w.DWORD(EVENT_DRIVEN | CONVERT), ctypes.c_longlong(2_000_000), ctypes.c_longlong(0),
             pointer(Format(1, 1, RATE, RATE * 2, 2, 16, 0)), c_void_p())
        call(client, 13, w.HANDLE(event))
        capture = self._get(client, 14, pointer(CAPTURE_CLIENT))
        self.removes_echo = self._echo_cancellation(client)
        call(client, 10)
        rest = np.zeros(0, np.float32)
        checked = heard = time.monotonic()
        data, count, flags = POINTER(ctypes.c_int16)(), w.UINT(), w.DWORD()
        while live():
            kernel32.WaitForSingleObject(event, 200)
            now = time.monotonic()
            if now - checked > 1:
                checked = now
                if not chosen() or now - heard > 3:  # some drivers fall silent when the PC wakes up
                    return
            call(capture, 5, pointer(count))
            while count.value:
                heard = now
                call(capture, 3, pointer(data), pointer(count), pointer(flags), c_void_p(), c_void_p())
                sound = np.ctypeslib.as_array(data, (count.value,)).astype(np.float32) / 32768
                call(capture, 4, count)
                rest = np.concatenate([rest, sound * 0 if flags.value & SILENT else sound])
                call(capture, 5, pointer(count))
            while rest.size >= FRAME:
                yield rest[:FRAME]
                rest = rest[FRAME:]

    def _echo_cancellation(self, client: c_void_p) -> bool:
        """Whether Windows takes the PC's own sound out for us. Turns it on if it can be."""
        effects, count = POINTER(Effect)(), w.UINT()
        try:
            manager = self._get(client, 14, pointer(EFFECTS_MANAGER))
            call(manager, 5, pointer(effects), pointer(count))
        except OSError:
            return False
        found = [effects[i] for i in range(count.value) if bytes(effects[i].id) == bytes(ECHO_CANCELLATION)]
        if found and not found[0].on and found[0].can_set:
            call(manager, 6, found[0].id, ctypes.c_int(1))
            found[0].on = 1
        on = bool(found and found[0].on)
        ole32.CoTaskMemFree(ctypes.cast(effects, c_void_p))
        return on
