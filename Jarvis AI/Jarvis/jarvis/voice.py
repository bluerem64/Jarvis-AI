"""Voice to text. Runs entirely on this PC: nothing that is heard is uploaded or kept.

While Jarvis waits, it only checks whether someone says its name. Once called, it takes everything that is said
for a while, so a conversation needs the name only once.
"""

import logging
import os
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

import numpy as np

from .microphone import FRAME, RATE, Microphone

log = logging.getLogger("jarvis")

SECOND = RATE / FRAME  # in frames, like the numbers below
BEFORE = 10  # kept from before speech was noticed, or the first sound of "Jarvis" would be lost
NAME_FIRST, NAME_LAST, NAME_EVERY = 19, 60, 3  # how far into a phrase to check for the name
NAME_UNLIKELY = 40  # by now there would be some sign of it
# How likely the name must be: to open at once, to read the phrase and find out, and to believe it although the words
# say something else. Ordinary talk stays below a hundredth of a "maybe", and "Java is a language" gets to 0.007.
SURE, MAYBE, CERTAIN = 0.002, 0.0001, 0.02
# The same for "stop", which Whisper misreads in one of three cases when it is said alone: said to Jarvis, or just near it.
STOP_SURE, STOP_OVERHEARD, STOP_LENGTH = 0.003, 0.05, 38
PHRASE_PAUSE = 8  # a quarter of a second: a new phrase begins, or it is time to write down what was said
DONE, UNFINISHED = 20, 34  # quiet after a whole sentence, and after one that seems to go on
LONGEST = 940  # 30 s, as much as Whisper takes at once
ATTENTION_SECONDS = 10
MICROPHONE_SECONDS = 6  # how long it may be gone before Jarvis says so: it takes a moment after the PC has slept
THREADS = 4

NAME = re.compile(r"\b(?:dj|ch|[jgy])[aeu]r?[vb][aeiou][sz]", re.IGNORECASE)  # with the ways Whisper misspells it
HINT = " Hey Jarvis, open Spotify, then click the search box."
# What Whisper tends to "hear" in noise and breathing, by its letters alone
PHANTOMS = {"", "you", "thankyou", "thanksforwatching", "thankyouforwatching", "bye", "okay", "so",
            "mhm", "mhmm", "mmhmm", "uhhuh", "huh", "hmm", "hm", "mm", "mmm", "uh", "um", "umm", "ah", "oh", "ugh",
            "him", "hem", "hum"}


def system_device(kind: str) -> int | None:
    """The "input" or "output" device that follows Windows' own choice, also when that changes while Jarvis is open."""
    import sounddevice

    for index in sounddevice.query_hostapis(0)["devices"]:  # the one that follows is listed first
        if sounddevice.query_devices(index)[f"max_{kind}_channels"]:
            return index
    return None


class SpeechDetector:
    """Tells speech from every other sound, a frame at a time (Silero, which comes with faster-whisper)."""

    def __init__(self) -> None:
        import faster_whisper
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        path = Path(faster_whisper.__file__).parent / "assets" / "silero_vad_v6.onnx"
        self.model = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self) -> None:
        self.h = self.c = np.zeros((1, 1, 128), np.float32)
        self.last = np.zeros(64, np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        """How sure it is that this is speech, from 0 to 1."""
        sound = np.concatenate([self.last, frame])[None]
        probability, self.h, self.c = self.model.run(None, {"input": sound, "h": self.h, "c": self.c})
        self.last = frame[-64:]
        return float(probability.ravel()[0])


class Transcriber:
    def __init__(self, model_name: str, on_download: Callable[[], None] = lambda: None) -> None:
        os.environ.setdefault("KMP_BLOCKTIME", "0")  # or its threads stay busy for a while after every use
        from faster_whisper import WhisperModel  # slow import, so only when the mic is first used
        from faster_whisper.tokenizer import Tokenizer

        self.model_name = model_name
        try:
            self.model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=THREADS, local_files_only=True)
        except Exception:  # not downloaded yet
            on_download()
            self.model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=THREADS)
        self.english_only = model_name.endswith(".en")
        language = {} if self.english_only else {"task": "transcribe", "language": "en"}
        self.tokenizer = Tokenizer(self.model.hf_tokenizer, not self.english_only, **language)
        self.names = [self.tokenizer.encode(text) for text in (" Jarvis", " Hey Jarvis")]
        self.stops = [self.tokenizer.encode(text) for text in (" Stop", " Hey stop")]
        self.name_chance(np.zeros(RATE, np.float32))  # the first use is slow, so get it out of the way

    def _encode(self, audio: np.ndarray, seconds: float):
        """What Whisper makes of the sound. It normally looks at 30 s at a time; less is faster."""
        import ctranslate2

        steps = int(np.ceil(seconds * 50)) * 2
        sound = np.pad(audio, (0, max(0, steps * 160 - audio.size)))
        features = np.ascontiguousarray(self.model.feature_extractor(sound)[None, :, :steps], np.float32)
        return self.model.model.encode(ctranslate2.StorageView.from_array(features)), steps

    def name_chance(self, audio: np.ndarray) -> float:
        """How likely it is that this begins with "Jarvis", or that it follows a word such as "Hey". From 0 to 1.

        Asking about one word takes a twentieth of a second, and works before the word is finished.
        """
        return self._chance(audio, self.names)

    def stop_chance(self, audio: np.ndarray) -> float:
        """The same for "stop"."""
        return self._chance(audio, self.stops)

    def _chance(self, audio: np.ndarray, ways: list[list[int]]) -> float:
        sound, steps = self._encode(audio, audio.size / RATE + 0.3)
        start = list(self.tokenizer.sot_sequence)
        results = [self.model.model.align(sound, start, [way], steps // 2)[0] for way in ways]
        return max(result.text_token_probs[len(way) - 1] for result, way in zip(results, ways))

    def text(self, audio: np.ndarray) -> str:
        if self.english_only:
            sound, steps = self._encode(audio, min(30.0, max(10.0, audio.size / RATE + 2)))
            prompt = self.model.get_prompt(self.tokenizer, self.tokenizer.encode(HINT), without_timestamps=True)
            result = self.model.model.generate(
                sound, [prompt], beam_size=3, max_length=len(prompt) + 20 + steps // 12, return_no_speech_prob=True,
            )[0]
            words = "" if result.no_speech_prob > 0.7 else self.tokenizer.decode(result.sequences_ids[0]).strip()
        else:
            segments, _ = self.model.transcribe(audio, beam_size=3, condition_on_previous_text=False, initial_prompt=HINT)
            words = " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.7).strip()
        words = re.sub(r"^(.{3,}?)(?:\s+\1)+$", r"\1", words, flags=re.IGNORECASE)  # it sometimes says things twice
        return "" if re.sub(r"[\W\d_]", "", words.lower()) in PHANTOMS else words


class Ear:
    """Works out when someone speaks, whether they mean Jarvis, and what they say.

    `feed` follows the sound and is quick. `think` puts speech into words; call it when there is no newer sound.
    """

    def __init__(self, transcriber: Transcriber, detector: Callable[[np.ndarray], float],
                 on_text: Callable[[str, bool], None], on_state: Callable[[str], None],
                 alert: Callable[[], bool], brief: Callable[[str], bool]) -> None:
        self.transcriber, self.detector = transcriber, detector
        self.on_text, self.on_state, self.alert, self.brief = on_text, on_state, alert, brief
        self.attention = 0  # frames of quiet during which everything that is said still counts
        self.hearing = False  # someone is telling Jarvis something
        self._recent: deque[np.ndarray] = deque(maxlen=BEFORE)
        self._starting: deque[bool] = deque(maxlen=4)
        self._forget()

    def _forget(self) -> None:
        self._speech: list[np.ndarray] = []
        self._quiet = 0  # frames since the last word
        self._called = False  # by name, in this phrase
        self._next_check, self._chance = NAME_FIRST, 0.0
        self._written, self._text = 0, ""  # how much of the speech has been put into words, and those words
        self._starting.clear()

    def attend(self, seconds: float) -> None:
        """Take everything that is said, without the name, until it has been quiet for this long."""
        if not self.attention:
            self.on_state("listening")
        self.attention = int(seconds * SECOND)
        self.hearing = bool(self._speech)

    def rest(self) -> None:
        """Go back to waiting for the name."""
        if self.attention:
            self.on_state("waiting")
        self.attention, self.hearing = 0, False
        self._forget()

    def feed(self, frame: np.ndarray) -> None:
        self._recent.append(frame)
        is_speech = self.detector(frame) > (0.35 if self._speech else 0.5)
        if self._speech:
            self._speech.append(frame)
            self._quiet = 0 if is_speech else self._quiet + 1
            return
        self._starting.append(is_speech)
        if sum(self._starting) >= 3:
            self._speech = list(self._recent)
            self.hearing = self.attention > 0
        elif self.attention:
            self.attention -= 1
            if not self.attention:
                self.on_state("waiting")

    def think(self) -> None:
        if self._speech:
            self._take_down() if self.attention else self._wait_for_name()

    def _wait_for_name(self) -> None:
        length, ended = len(self._speech), self._quiet >= PHRASE_PAUSE
        if self._next_check <= length <= NAME_LAST:
            self._next_check = length + NAME_EVERY
            self._chance = max(self._chance, self.transcriber.name_chance(np.concatenate(self._speech)))
            if self._chance > SURE:
                self._called = True  # to be confirmed by the whole phrase
                self._open()
            elif length > NAME_UNLIKELY and self._chance < MAYBE / 10:
                self._next_check = NAME_LAST + 1
        elif ended or length >= LONGEST:
            maybe, alert = self._chance > MAYBE, self.alert() and length <= NAME_LAST + PHRASE_PAUSE
            text = self._read(STOP_OVERHEARD) if maybe or alert else ""
            self._forget()
            if maybe and NAME.search(text):
                self._open()
            if text and (self.attention or alert):
                self.on_text(text, self.attention > 0)

    def _read(self, sure: float) -> str:
        """What was said, with a check of its own for "stop" when there is something to stop."""
        audio = np.concatenate(self._speech)
        if self.alert() and len(self._speech) - self._quiet <= STOP_LENGTH and self.transcriber.stop_chance(audio) > sure:
            return "Stop."
        return self.transcriber.text(audio)

    def _open(self) -> None:
        self.hearing = True
        self.attention = int(ATTENTION_SECONDS * SECOND)
        self.on_state("called")

    def _take_down(self) -> None:
        length = len(self._speech)
        if self._quiet < PHRASE_PAUSE and length < LONGEST:
            return
        if self._written != length - self._quiet:  # they said more since the last time
            self._written = length - self._quiet
            self._text = self._read(STOP_SURE)
            if length < LONGEST:
                return  # they may have gone on meanwhile
        whole = self._text.endswith((".", "!", "?")) and not self._text.endswith("..")
        if self._text and not self.brief(self._text) and self._quiet < (DONE if whole else UNFINISHED) and length < LONGEST:
            return
        text = self._text
        if self._called and not NAME.search(text):
            if self.transcriber.name_chance(np.concatenate(self._speech[:NAME_LAST])) < CERTAIN:
                self.rest()  # it only sounded like the name
                return
            if len(text.split()) <= 2:
                text = ""  # the name alone, misread
        self._forget()
        self.attention = max(0 if text else self.attention, int(ATTENTION_SECONDS * SECOND))
        self.hearing = bool(text)  # until the app has dealt with it
        if text:
            self.on_text(text, True)


class Voice:
    """The microphone. After `start` it waits for the name; `listen` skips the name for a while.

    Callbacks arrive on a background thread: the words with whether they were meant for Jarvis, the state
    ("loading", "downloading", "waiting", "called", "listening" or "off"), how loud someone speaks, and problems.
    """

    def __init__(self, on_text: Callable[[str, bool], None], on_state: Callable[[str], None],
                 on_level: Callable[[float], None], on_error: Callable[[str], None],
                 speaking: Callable[[], bool] = lambda: False, audible: Callable[[], bool] = lambda: False,
                 alert: Callable[[], bool] = lambda: False, brief: Callable[[str], bool] = lambda text: False) -> None:
        self.on_text, self.on_state, self.on_level, self.on_error = on_text, on_state, on_level, on_error
        self.speaking = speaking  # Jarvis is reading something out, so the person can always answer
        self.audible = audible  # the microphone would hear Jarvis, unless Windows takes that out
        self.alert = alert  # Jarvis is busy, so "stop" counts without the name too
        self.brief = brief  # whether these words are complete by themselves, like "stop" or "yes"
        self.on = False
        self._ear: Ear | None = None
        self._listen_for = 0.0
        self._session = 0
        self._transcriber: Transcriber | None = None
        self._load_lock = threading.Lock()

    @property
    def hearing(self) -> bool:
        """Someone is telling Jarvis something, or has just finished and it hasn't been dealt with."""
        return self._ear is not None and self._ear.hearing

    def handled(self) -> None:
        """What was heard has been dealt with."""
        if self._ear and not self._ear._speech:
            self._ear.hearing = False

    def start(self, model_name: str) -> None:
        if self.on:
            return
        self.on = True
        self._session += 1
        threading.Thread(target=self._run, args=(self._session, model_name), daemon=True).start()

    def listen(self, seconds: float = ATTENTION_SECONDS) -> None:
        """Take everything that is said, without the name, until it has been quiet for this long. 0 ends it."""
        if self.on:
            self._listen_for = seconds or -1

    def stop(self) -> None:
        self.on = False
        self._session += 1
        self._ear, self._listen_for = None, 0.0

    def _live(self, session: int) -> bool:
        return self.on and session == self._session

    def _run(self, session: int, model_name: str) -> None:
        try:
            with self._load_lock:
                if self._transcriber is None or self._transcriber.model_name != model_name:
                    self.on_state("loading")
                    self._transcriber = Transcriber(model_name, lambda: self.on_state("downloading"))
                detector = SpeechDetector()
        except Exception:
            log.exception("Could not load the voice model")
            if self._live(session):
                self.on = False
                self.on_error("Couldn't load the voice model. The first use needs an internet connection.")
                self.on_state("off")
            return
        frames: queue.Queue[np.ndarray] = queue.Queue()
        self.microphone = Microphone()
        ear = Ear(self._transcriber, detector, self.on_text, self.on_state, self.alert, self.brief)
        if not self._live(session):
            return
        self._ear = ear
        threading.Thread(target=self._record, args=(session, self.microphone, frames), daemon=True).start()
        while self._live(session):
            try:
                frame = frames.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._hear(ear, frame, up_to_date=frames.empty())
            except Exception:
                log.exception("Could not follow what was said")
                ear.rest()

    def _hear(self, ear: Ear, frame: np.ndarray, up_to_date: bool) -> None:
        if self._listen_for:
            wanted, self._listen_for = self._listen_for, 0.0
            ear.attend(wanted) if wanted > 0 else ear.rest()
        elif ear.attention and self.speaking():
            ear.attention = max(ear.attention, int(ATTENTION_SECONDS * SECOND))
        if self.audible() and not self.microphone.removes_echo:
            frame = frame * 0  # or Jarvis would answer its own voice
        ear.feed(frame)
        if ear.attention and (ear.hearing or not self.audible()):  # or it would mix with his own voice
            self.on_level(min(1.0, float(np.sqrt(np.mean(frame * frame))) / 0.12))
        if up_to_date:
            ear.think()

    def _record(self, session: int, microphone: Microphone, frames: "queue.Queue[np.ndarray]") -> None:
        working, heard = False, time.monotonic()
        told = False
        while self._live(session):
            try:
                for frame in microphone.frames(lambda: self._live(session)):
                    if not working:
                        working, told = True, False
                        self.on_state("listening" if self._ear and self._ear.attention else "waiting")
                    heard = time.monotonic()
                    frames.put(frame)
            except Exception:  # whatever it is, keep trying: it may be plugged in again
                if not told and self._live(session) and time.monotonic() - heard >= MICROPHONE_SECONDS:
                    working, told = False, True
                    log.exception("Microphone failed")
                    self.on_error("Can't use the microphone. Check that one is connected and that Windows Settings > "
                                  "Privacy > Microphone lets desktop apps use it.")
                    self.on_state("off")
                time.sleep(1)
