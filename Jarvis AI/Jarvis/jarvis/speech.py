"""Reads replies out loud with Kokoro, a free AI voice that runs on this PC. Nothing is uploaded.

One thread turns sentences into sound and another plays them, so the next
sentence is ready when the last one ends. When the person starts talking, Jarvis
goes quiet at once, and picks up where it was if they had nothing to say to it.
"""

import hashlib
import logging
import queue
import re
import threading
import time
from collections.abc import Callable

import numpy as np

from . import config
from .voice import system_device

log = logging.getLogger("jarvis")

RATE = 24_000
CHUNK = 960  # 40 ms
MAX_SPOKEN = 700  # characters of one reply; the screen has the rest
BREATH_SECONDS = 0.25  # between two sentences
ECHO_SECONDS = 0.2  # how long the room may still echo the last word; longer would miss a quick "yes"
LOUDNESS = 0.125  # like speech in other apps
# Long sentences are spoken in parts, split at a comma if there is one, so that the first words come soon.
PART = re.compile(r".{1,160}$|.{40,160}[,;:–—](?=\s)|.{40,160}(?=\s)|.{1,160}")

FOLDER = config.ROOT / "data" / "voice"
SOURCE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/"
FILES = {  # name -> (bytes, SHA-256)
    "kokoro-v1.0.onnx": (325_505_369, "beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a"),
    "voices-v1.0.bin": (28_214_398, "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"),
}


def installed() -> bool:
    return all((FOLDER / name).exists() for name in FILES)


def spoken(text: str) -> str:
    """Text as it should be heard: no Markdown, web addresses shortened to their site."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://(?:www\.)?([^/\s)]+)\S*", r"\1", text)
    text = re.sub(r"(?m)^\s*(?:#+|[-*•]|>)\s+", "", text)
    text = re.sub(r"\*+|`+|__|[\u2600-\u27bf\ufe0f\U0001f000-\U0001faff]", "", text)
    text = re.sub(r"\s*\|\s*", ", ", text).replace("→", " to ")
    text = " ".join(text.split()).strip(" ,")
    return text if re.search(r"\w", text) else ""


class Speaker:
    """Speaks sentences in order. Call it from the app's own thread.

    Callbacks arrive on background threads: how loud the speech is, whether
    sound is playing, and short messages for the person ("" clears the last one).
    Nothing is played for as long as `person_talking` says so.
    """

    def __init__(self, on_level: Callable[[float], None], on_playing: Callable[[bool], None],
                 on_message: Callable[[str], None], person_talking: Callable[[], bool] = lambda: False,
                 engine: "Engine | None" = None) -> None:
        self.on_level, self.on_playing, self.on_message = on_level, on_playing, on_message
        self.person_talking = person_talking
        self.voice = config.Settings.speak_voice
        self._engine = engine or Engine(on_message)
        self._reply: str | None = None  # the part of a streaming reply not yet queued; None: not reading one
        self._length = 0
        self._round = 0  # goes up on stop, which cancels everything queued before
        self._left = 0  # sentences of this round still to be heard
        self._lock = threading.Lock()
        self._texts: queue.Queue[tuple[int | None, str, str]] = queue.Queue()
        self._clips: queue.Queue[tuple[int | None, np.ndarray | Exception | None]] = queue.Queue()
        self._ready = self._started = self._sounding = False
        self._echo_until = 0.0

    @property
    def ready(self) -> bool:
        """Whether the voice has been loaded."""
        return self._ready

    @property
    def speaking(self) -> bool:
        """True from the first queued sentence until the last one has been heard."""
        return self._left > 0

    def audible(self) -> bool:
        """True while a microphone in the room would pick this up."""
        return self._sounding or time.monotonic() < self._echo_until

    # --- a reply that arrives in pieces ------------------------------------------------

    def begin(self) -> None:
        self.flush()
        self._reply, self._length = "", 0

    def add(self, text: str) -> None:
        """More of the reply. Each sentence is spoken as soon as it is complete."""
        if self._reply is None:
            return
        self._reply += text
        while end := re.search(r"(?<=.{12})(?:[.!?…][\"'”’)*_]*\s+|:\s*\n|\n)", self._reply, re.DOTALL):
            sentence, self._reply = self._reply[: end.end()], self._reply[end.end():]
            self._say_part(sentence)

    def flush(self) -> None:
        """Speak what there is, because the reply has ended or paused."""
        if self._reply:
            rest, self._reply = self._reply, ""
            self._say_part(rest)

    def _say_part(self, text: str) -> None:
        if self._length > MAX_SPOKEN:
            return
        self._length += len(text)
        self.say(text if self._length <= MAX_SPOKEN else "The rest is on your screen.")

    # --- speaking --------------------------------------------------------------------------

    def say(self, text: str, voice: str = "", wait: bool = False) -> None:
        """Without `wait`, stays silent while the voice is still loading: late speech is confusing."""
        text = spoken(text)
        if text and (self._ready or wait):
            with self._lock:
                if not self._left:
                    self._clips.put((self._round, None))  # open the speakers already: some swallow the first moment of sound
                for part in PART.findall(text):
                    self._left += 1
                    self._texts.put((self._round, part.strip(), voice or self.voice))
            self._start()

    def prepare(self) -> None:
        """Load the voice, which downloads it the first time."""
        self._texts.put((None, "", self.voice))
        self._start()

    def stop(self) -> None:
        """Go quiet at once, and skip the rest of the current reply."""
        self._reply = None
        with self._lock:
            self._round += 1
            self._left = 0

    def _start(self) -> None:
        if not self._started:
            self._started = True
            for work in (self._make, self._play):
                threading.Thread(target=work, daemon=True).start()

    def _make(self) -> None:
        """Turn sentences into sound, ahead of the playing."""
        while True:
            round_, text, voice = self._texts.get()
            if round_ not in (None, self._round):
                continue
            try:
                self._engine.load()
                self._ready = True
                if text:
                    self._clips.put((round_, self._engine.sound(text, voice)))
            except Exception as err:
                self._clips.put((round_, err))

    def _play(self) -> None:
        stream = None
        while True:
            try:
                round_, clip = self._clips.get(timeout=0.1 if stream else None)
            except queue.Empty:
                if not self.speaking:  # stopped between two sentences
                    stream = self._close(stream)
                continue
            try:
                if isinstance(clip, Exception):
                    raise clip
                if round_ != self._round:
                    continue
                if clip is None:
                    stream = self._open(stream)
                    continue
                self._play_clip(stream, round_, clip)
                with self._lock:
                    if round_ == self._round:
                        self._left -= 1
                if not self.speaking:
                    stream = self._close(stream)
            except Exception as err:  # the text is still on screen
                log.error("Could not speak", exc_info=err)
                self.stop()
                stream = self._close(stream)
                self.on_message(_explain(err))

    def _open(self, stream):
        self._close(stream)
        import sounddevice

        stream = sounddevice.OutputStream(samplerate=RATE, channels=1, dtype="int16", device=system_device("output"))
        stream.start()
        stream.write(np.zeros((RATE // 4, 1), np.int16))
        return stream

    def _play_clip(self, stream, round_: int, clip: np.ndarray) -> None:
        if self._sounding:
            clip = np.concatenate([np.zeros(int(RATE * BREATH_SECONDS), np.int16), clip])
        at = 0
        while at < clip.size and round_ == self._round:
            if self.person_talking():
                if self._sounding:
                    stream.abort()  # drops what is still in the sound card
                    at = _phrase_start(clip, at - int(stream.latency * RATE))
                    self._set_sounding(False)
                time.sleep(0.02)
                continue
            if not self._sounding:
                if stream.stopped:
                    stream.start()
                self._set_sounding(True)
            piece = clip[at:at + CHUNK]
            stream.write(piece.reshape(-1, 1))
            self.on_level(min(1.0, float(np.sqrt(np.mean((piece / 32768.0) ** 2))) / 0.2))
            at += CHUNK
        if round_ != self._round:
            stream.abort()

    def _close(self, stream) -> None:
        if stream is not None:
            stream.stop()  # waits until the last word has been played
            stream.close()
        if self._sounding:
            self._set_sounding(False)

    def _set_sounding(self, sounding: bool) -> None:
        self._sounding = sounding
        if not sounding:
            self._echo_until = time.monotonic() + ECHO_SECONDS
            self.on_level(0.0)
        self.on_playing(sounding)


class Engine:
    """The Kokoro voice model. Slow: used from the speaker's own thread."""

    def __init__(self, on_message: Callable[[str], None]) -> None:
        self.on_message = on_message
        self._kokoro = None

    def load(self) -> None:
        if self._kokoro is not None:
            return
        import onnxruntime
        from kokoro_onnx import Kokoro

        for name in FILES:
            if not (FOLDER / name).exists():
                self._download(name)
        self.on_message("")
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 6
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # as fast, for a third less work
        session = onnxruntime.InferenceSession(str(FOLDER / "kokoro-v1.0.onnx"), options, providers=["CPUExecutionProvider"])
        self._kokoro = Kokoro.from_session(session, str(FOLDER / "voices-v1.0.bin"))
        self.sound("Ready.", config.Settings.speak_voice)  # the first sentence is slow, so get it out of the way

    def sound(self, text: str, voice: str) -> np.ndarray:
        """16-bit samples at RATE."""
        samples, _rate = self._kokoro.create(text, voice=voice, lang="en-gb" if voice.startswith("b") else "en-us")
        return (_even(np.asarray(samples, np.float32).ravel()) * 32767).astype(np.int16)

    def _download(self, name: str) -> None:
        import httpx2 as httpx

        size, digest = FILES[name]
        FOLDER.mkdir(parents=True, exist_ok=True)
        part, received, check, shown = FOLDER / f"{name}.part", 0, hashlib.sha256(), -1
        with httpx.stream("GET", SOURCE + name, follow_redirects=True, timeout=30.0) as response, part.open("wb") as file:
            response.raise_for_status()
            for block in response.iter_bytes(1 << 20):
                file.write(block)
                check.update(block)
                received += len(block)
                percent = received * 100 // size
                if percent >= shown + 5:
                    shown = percent
                    self.on_message(f"Getting my voice. The first time, this is a {size / 1e6:.0f} MB download: {percent}%")
        if check.hexdigest() != digest:
            part.unlink()
            raise RuntimeError(f"{name} did not arrive intact")
        part.replace(FOLDER / name)


def _phrase_start(clip: np.ndarray, at: int) -> int:
    """The last short pause at least half a second before `at`: where to pick up after an interruption."""
    step = RATE // 50
    pieces = clip[: max(0, at) // step * step].astype(np.int32).reshape(-1, step)
    quiet = np.abs(pieces).max(axis=1, initial=0) < 400
    for i in range(quiet.size - 25, 2, -1):
        if quiet[i - 3:i].all():
            return (i - 1) * step
    return 0


def _even(samples: np.ndarray) -> np.ndarray:
    """Bring speech to LOUDNESS. Kokoro is quieter than other apps, and each of its voices differs."""
    power = np.mean(samples[: samples.size // 480 * 480].reshape(-1, 480) ** 2, axis=1)
    voiced = power[power > 1e-5]
    if voiced.size:
        samples = samples * min(4.0, LOUDNESS / float(np.sqrt(voiced.mean())))
    size = np.abs(samples)
    return np.where(size <= 0.8, samples, np.sign(samples) * (0.8 + 0.2 * np.tanh((size - 0.8) / 0.2)))  # round off peaks


def _explain(err: Exception) -> str:
    if isinstance(err, ModuleNotFoundError):
        return "My voice isn't installed yet, so read my replies here."
    if type(err).__module__.startswith("httpx") or "intact" in str(err):
        return "Couldn't download my voice. Check your internet connection, then turn spoken replies on again."
    return "I can't speak right now, so read my replies here. Check that your speakers are connected."
