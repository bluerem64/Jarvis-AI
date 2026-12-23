"""Listening, with a pretend microphone and spoken test sentences. The real microphone is never opened.

The checks with real speech are skipped until both voice models have been downloaded.
"""

import re
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import speech, voice, win
from jarvis.config import Settings
from jarvis.voice import FRAME, NAME, RATE, SECOND, Ear, SpeechDetector, Transcriber, Voice

QUIET = np.zeros(FRAME, np.float32)


def speak(sentence: str, voice_name: str = "am_michael", speed: float = 1.0) -> np.ndarray:
    """The sentence in one of the free AI voices, as a microphone would record it."""
    if speak.engine is None:
        speak.engine = speech.Engine(lambda message: None)
        speak.engine.load()
    clip = speak.engine.sound(sentence, voice_name).astype(np.float32) / 32768
    loud = np.flatnonzero(np.abs(clip) > 0.01)
    clip = clip[loud[0]: loud[-1]]
    return np.interp(np.arange(0, clip.size / speech.RATE, speed / RATE), np.arange(clip.size) / speech.RATE, clip).astype(np.float32)


speak.engine = None


class PretendTranscriber:
    """Reads "speech" in which every frame carries the number of a word."""

    def __init__(self, *words):
        self.words, self.reads = words, 0

    def _read(self, audio):
        numbers = [int(n) for n in audio[::FRAME] if n]
        return " ".join(self.words[n - 1] for n in dict.fromkeys(numbers))

    def name_chance(self, audio):
        text = self._read(audio)
        return 0.9 if "Jarvis" in text else 0.005 if "Zarvis" in text else 0.0005 if "[mumble]" in text else 0.0

    def stop_chance(self, audio):
        return {"Stop.": 0.9, "Stone.": 0.02}.get(self._read(audio), 0.0)

    def text(self, audio):
        self.reads += 1
        text = self._read(audio)
        return "" if text == "[cough]" else text.replace("Zarvis", "Travis").replace("[mumble]", "Jarvis,")


class EarTest(unittest.TestCase):
    def ear(self, *words):
        self.heard, self.states, self.alert = [], [], False
        self.transcriber = PretendTranscriber(*words)
        self.now = 0
        return Ear(self.transcriber, lambda frame: 1.0 if frame[0] else 0.0,
                   lambda text, meant: self.heard.append((text, meant)), self.states.append,
                   lambda: self.alert, lambda text: text.lower().strip(" .!") in ("stop", "yes", "no"))

    def play(self, ear, *parts):
        """Numbers are words of 0.4 s each, texts like "0.5" are seconds of quiet."""
        for part in parts:
            quiet = isinstance(part, str)
            for _ in range(round((float(part) if quiet else 0.4) * SECOND)):
                ear.feed(QUIET if quiet else QUIET + part)
                ear.think()

    def test_ignores_what_is_said_without_the_name(self):
        ear = self.ear("Pass", "me", "the", "salt.")
        self.play(ear, "0.5", 1, 2, 3, 4, "3")
        self.assertEqual((self.heard, self.states, self.transcriber.reads), ([], [], 0))
        self.assertFalse(ear.hearing)

    def test_its_name_opens_it_at_once(self):
        ear = self.ear("Jarvis,", "open", "Spotify.")
        self.play(ear, "0.5", 1)
        self.assertEqual(self.states, ["called"])  # before the sentence is over
        self.assertTrue(ear.hearing)
        self.play(ear, 2, 3, "0.8")
        self.assertEqual(self.heard, [("Jarvis, open Spotify.", True)])

    def test_a_name_that_only_sounded_like_it(self):
        ear = self.ear("Zarvis", "is", "late.")
        self.play(ear, "0.5", 1, 2, 3, "1")
        self.assertEqual((self.heard, self.states), ([], ["called", "waiting"]))
        self.assertFalse(ear.hearing or ear.attention)

    def test_mumbled_name_is_found_by_reading_the_phrase(self):
        ear = self.ear("[mumble]", "you up?")
        self.play(ear, "0.5", 1, 2, "0.5")
        self.assertEqual((self.heard, self.states), ([("Jarvis, you up?", True)], ["called"]))

    def test_misread_name_still_counts(self):
        ear = self.ear("Jarvis", "open", "the door.")
        self.transcriber.text = lambda audio: "Charles, open the door."
        self.play(ear, "0.5", 1, 2, 3, "0.8")
        self.assertEqual(self.heard, [("Charles, open the door.", True)])
        ear.rest()
        self.transcriber.text = lambda audio: "Job isn't."
        self.play(ear, "0.5", 1, "0.8")  # the name alone: nothing to pass on, but it keeps listening
        self.assertEqual((len(self.heard), self.states[-1], ear.hearing, ear.attention > 0), (1, "called", False, True))

    def test_conversation_needs_the_name_only_once(self):
        ear = self.ear("Jarvis.", "Open", "Spotify.", "Louder.")
        self.play(ear, "0.5", 1, "3", 2, 3, "3", 4, "2")
        self.assertEqual(self.heard, [("Jarvis.", True), ("Open Spotify.", True), ("Louder.", True)])
        self.assertEqual(self.states, ["called"])
        self.play(ear, "10")
        self.assertEqual(self.states, ["called", "waiting"])
        self.play(ear, 4, "2")
        self.assertEqual(len(self.heard), 3)

    def test_waits_long_for_an_answer_but_not_after_it(self):
        ear = self.ear("Yes.", "[cough]")
        ear.attend(60)
        self.play(ear, "20", 2, "20")
        self.assertGreater(ear.attention, 0)
        self.play(ear, 1, "9")
        self.assertGreater(ear.attention, 0)
        self.play(ear, "2")
        self.assertEqual((self.heard, self.states), ([("Yes.", True)], ["listening", "waiting"]))

    def test_thinking_pauses_do_not_cut_a_sentence(self):
        ear = self.ear("Email", "Sam", "that I'm late.")
        ear.attend(10)
        self.play(ear, 1, 2, "0.9", 3, "0.8")  # nothing has ended with a full stop at the first pause
        self.assertEqual(self.heard, [("Email Sam that I'm late.", True)])

    def test_stop_needs_no_long_silence(self):
        ear = self.ear("Stop.")
        ear.attend(10)
        self.play(ear, 1, "0.35")
        self.assertEqual(self.heard, [("Stop.", True)])

    def test_stop_without_the_name_only_while_working(self):
        ear = self.ear("Stop.")
        self.play(ear, "0.5", 1, "1")
        self.assertEqual(self.heard, [])
        self.alert = True
        self.play(ear, 1, "1")
        self.assertEqual(self.heard, [("Stop.", False)])

    def test_misread_stop_still_stops(self):
        ear = self.ear("Stone.", "wall")
        self.alert = True
        ear.attend(10)
        self.play(ear, 1, "0.35")
        self.assertEqual(self.heard, [("Stop.", True)])
        self.play(ear, 1, 2, "1.5")  # part of something longer
        self.alert = False  # nothing to stop
        self.play(ear, 1, "1")
        self.assertEqual(self.heard[1:], [("Stone. wall", True), ("Stone.", True)])
        ear.rest()
        self.alert = True  # not said to Jarvis, so it has to be clearer
        self.play(ear, 1, "1")
        self.assertEqual(self.heard[3:], [("Stone.", False)])

    def test_noise_is_dealt_with_quickly(self):
        ear = self.ear("[cough]")
        ear.attend(10)
        self.play(ear, 1)
        self.assertTrue(ear.hearing)
        self.play(ear, "0.35")
        self.assertEqual((ear.hearing, self.heard), (False, []))

    def test_endless_talk_is_not_collected(self):
        ear = self.ear("Blah")
        self.play(ear, *[1] * 150)
        self.assertLess(len(ear._speech), voice.LONGEST + 1)
        ear.attend(10)
        self.play(ear, *[1] * 100)
        self.assertEqual({text for text, _ in self.heard}, {"Blah"})

    def test_misspelled_names(self):
        for text in ("Jarvis?", "hey, JARVIS", "Javis", "Jervis,", "Jarves", "Charvis"):
            self.assertTrue(NAME.search(text), text)
        for text in ("Travis is here", "The service", "Drive us home", "The harvest", "Jars", "I'm nervous", "Charles is late",
                     "It curves", "Java is a language", "Jabs", "The Cubs", "gives"):
            self.assertFalse(NAME.search(text), text)


class PretendMicrophone:
    removes_echo, broken, sound = True, False, []

    def frames(self, live):
        while live():
            if PretendMicrophone.broken:
                raise OSError("unplugged")
            time.sleep(0.002)
            yield PretendMicrophone.sound.pop(0) if PretendMicrophone.sound else QUIET


class VoiceTest(unittest.TestCase):
    """The threads around it."""

    def setUp(self):
        PretendMicrophone.removes_echo, PretendMicrophone.broken, PretendMicrophone.sound = True, False, []
        self.heard, self.states, self.errors, self.audible, self.speaking = [], [], [], False, False
        for name, stand_in in (("Microphone", PretendMicrophone), ("Transcriber", self.transcriber),
                               ("SpeechDetector", lambda: lambda frame: 1.0 if frame[0] else 0.0)):
            self.enterContext(mock.patch.object(voice, name, stand_in))
        self.voice = Voice(lambda text, meant: self.heard.append(text), self.states.append, lambda level: None,
                           self.errors.append, speaking=lambda: self.speaking, audible=lambda: self.audible)

    def tearDown(self):
        self.voice.stop()

    @staticmethod
    def transcriber(model_name, on_download):
        on_download()
        made = PretendTranscriber("Jarvis,", "stop.")
        made.model_name = model_name
        return made

    def until(self, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.005)

    def say(self, *words):
        PretendMicrophone.sound += [QUIET + n for n in words for _ in range(12)] + [QUIET] * 25

    def test_called_and_dealt_with(self):
        self.voice.start("small.en")
        self.until(lambda: self.states == ["loading", "downloading", "waiting"])
        self.say(1, 2)
        self.until(lambda: self.heard)
        self.assertEqual((self.heard, self.states[3:]), (["Jarvis, stop."], ["called"]))
        self.assertTrue(self.voice.hearing)  # Jarvis stays quiet until the app has acted on it
        self.voice.handled()
        self.assertFalse(self.voice.hearing)

    def test_listens_as_long_as_jarvis_speaks(self):
        self.voice.start("small.en")
        self.speaking = True
        self.voice.listen(0.5)
        self.until(lambda: "listening" in self.states)
        time.sleep(1)  # some 15 seconds of sound
        self.assertNotIn("waiting", self.states[self.states.index("listening"):])
        self.speaking = False
        self.until(lambda: self.states[-1] == "waiting")

    def test_does_not_hear_itself_without_echo_removal(self):
        PretendMicrophone.removes_echo, self.audible = False, True
        self.voice.start("small.en")
        self.voice.listen()
        self.until(lambda: "listening" in self.states)
        self.say(2)
        self.until(lambda: not PretendMicrophone.sound)
        time.sleep(0.05)
        self.assertEqual(self.heard, [])
        PretendMicrophone.removes_echo = True
        self.say(2)
        self.until(lambda: self.heard)

    def test_microphone_comes_back(self):
        PretendMicrophone.broken = True
        waited = threading.Event()
        with (mock.patch.object(voice.time, "sleep", lambda seconds: waited.wait(0.01) if seconds == 1 else None),
              mock.patch.object(voice, "MICROPHONE_SECONDS", 0.05)):
            self.voice.start("small.en")
            self.until(lambda: "off" in self.states)
            waited.wait(0.05)
            self.assertEqual(len(self.errors), 1)  # says so once, not every few seconds
            self.assertIn("Privacy", self.errors[0])
            PretendMicrophone.broken = False
            self.until(lambda: self.states[-1] == "waiting")

    def test_a_short_break_goes_unmentioned(self):
        waited = threading.Event()
        with mock.patch.object(voice.time, "sleep", lambda seconds: waited.wait(0.01 if seconds == 1 else seconds)):
            self.voice.start("small.en")
            self.until(lambda: "waiting" in self.states)
            PretendMicrophone.broken = True  # as when the PC has slept
            waited.wait(0.1)
            PretendMicrophone.broken = False
            self.say(1, 2)
            self.until(lambda: self.heard)
        self.assertEqual((self.errors, self.states[-1]), ([], "called"))

    def test_off_is_off(self):
        self.voice.start("small.en")
        self.until(lambda: "waiting" in self.states)
        self.voice.stop()
        self.voice.listen()
        self.say(1, 2)
        time.sleep(0.1)
        self.assertEqual((self.heard, self.voice.hearing), ([], False))


def ready() -> bool:
    from faster_whisper.utils import download_model

    try:
        download_model(Settings().voice_model, local_files_only=True)
    except Exception:
        return False
    return speech.installed()


@unittest.skipUnless(ready(), "voice models not downloaded yet")
class RealSpeechTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        win.full_speed()
        cls.transcriber, cls.rng = Transcriber(Settings().voice_model), np.random.default_rng(1)

    def listen(self, *parts, attentive=False, alert=False):
        """Plays sentences and pauses to it, and gives back what happened."""
        events, clock = [], 0.0
        ear = Ear(self.transcriber, SpeechDetector(), lambda text, meant: events.append((clock, text)),
                  lambda state: events.append((clock, state)), lambda: alert, lambda text: text == "Stop.")
        if attentive:
            ear.attend(10)
        sound = np.concatenate([np.zeros(int(p * RATE)) if isinstance(p, float) else p * 0.4 for p in parts])
        sound = (sound + self.rng.normal(0, 0.002, sound.size)).astype(np.float32)
        for at in range(0, sound.size - FRAME, FRAME):
            clock = (at + FRAME) / RATE
            ear.feed(sound[at:at + FRAME])
            ear.think()
        return events

    def test_called_in_one_breath(self):
        for voice_name in ("am_michael", "af_heart", "bf_emma"):
            sentence = speak("Hey Jarvis, open Spotify and play some jazz.", voice_name)
            events = self.listen(0.8, sentence, 1.5)
            self.assertEqual([state for _, state in events][:1], ["called"], voice_name)
            self.assertLess(events[0][0], 0.8 + 1.3)  # long before the sentence is over
            for word in ("spotify", "jazz"):
                self.assertIn(word, events[1][1].lower())

    def test_other_talk_is_ignored(self):
        talk = [speak(text, "af_heart") for text in ("I think the meeting went pretty well, actually.",
                                                     "Can you pass me the salt?")]
        self.assertEqual(self.listen(0.8, talk[0], 1.0, talk[1], 1.0), [])
        self.assertEqual(self.listen(5.0), [])

    def test_stop_is_never_misread(self):
        for voice_name in ("am_liam", "bm_lewis", "af_sky", "am_santa"):  # Whisper reads "Stone.", "Start." or "Snow!"
            events = self.listen(0.8, speak("Stop.", voice_name), 1.0, attentive=True, alert=True)
            self.assertEqual([text for _, text in events], ["listening", "Stop."], voice_name)
            events = self.listen(0.8, speak("Stop.", voice_name), 1.0, alert=True)  # without having been called
            self.assertEqual([text for _, text in events], ["Stop."], voice_name)

    def test_small_sounds_are_no_request(self):
        for sound in ("Mhm.", "Hmm.", "Uh."):
            for alert in (False, True):
                events = self.listen(0.8, speak(sound), 1.5, attentive=True, alert=alert)
                self.assertEqual([text for _, text in events], ["listening"], sound)

    def test_two_requests_in_a_row(self):
        events = self.listen(0.5, speak("Open the calendar for today."), 1.4, speak("Then turn the volume down a little."),
                             1.4, attentive=True)
        said = [text.lower() for _, text in events if text != "listening"]
        self.assertEqual(len(said), 2, said)
        self.assertIn("calendar", said[0])
        self.assertIn("volume", said[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
