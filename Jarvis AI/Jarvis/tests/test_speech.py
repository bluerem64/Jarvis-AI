"""Spoken replies, with a pretend sound card. The real voice is checked too once it is installed. Makes no sound."""

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import sounddevice

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import config, speech, win
from jarvis.speech import RATE, Speaker, spoken


class PretendEngine:
    """Half a second of tone per sentence."""

    def __init__(self):
        self.said, self.fail, self.slow, self.clip = [], None, 0.0, np.full(RATE // 2, 9000, np.int16)

    def load(self):
        if self.fail:
            raise self.fail

    def sound(self, text, voice):
        self.said.append((text, voice))
        time.sleep(self.slow)
        return self.clip


class PretendCard:
    """Takes sound in real time, as a sound card does."""

    played, fail, latency = 0, False, 0.0

    def __init__(self, **options):
        if PretendCard.fail:
            raise sounddevice.PortAudioError("no speakers")
        self.rate, self.stopped = options["samplerate"], True

    def start(self): self.stopped = False
    def stop(self): self.stopped = True
    def abort(self): self.stopped = True
    def close(self): pass

    def write(self, data):
        if self.stopped:
            raise sounddevice.PortAudioError("Stream is stopped")
        time.sleep(len(data) / self.rate)
        PretendCard.played += np.count_nonzero(data)


class SpeechTest(unittest.TestCase):
    def setUp(self):
        PretendCard.played, PretendCard.fail = 0, False
        self.enterContext(mock.patch.object(sounddevice, "OutputStream", PretendCard))
        self.playing, self.messages, self.talking = [], [], False
        self.engine = PretendEngine()
        self.speaker = Speaker(lambda level: None, self.playing.append, self.messages.append,
                               lambda: self.talking, self.engine)

    def tearDown(self):
        self.speaker.stop()
        self.quiet()  # or its last sound would count in the next test

    def ready(self):
        self.speaker.prepare()
        self.until(lambda: self.speaker._ready)

    def until(self, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.005)

    def quiet(self):
        self.until(lambda: not self.speaker.speaking and not self.speaker._sounding)

    def said(self):
        return [text for text, _ in self.engine.said]

    def test_text_is_cleaned_for_listening(self):
        for text, heard in {
            "It's **KX-4182**, Boss.": "It's KX-4182, Boss.",
            "See [the page](https://a.com/b).": "See the page.",
            "Go to https://www.example.com/a/b?c=1 now": "Go to example.com now",
            "- First\n- Second": "First Second",
            "Saved. 🎉": "Saved.",
            "`notepad.exe` is 3.5 MB": "notepad.exe is 3.5 MB",
            "---": "",
        }.items():
            self.assertEqual(spoken(text), heard)

    def test_reply_is_spoken_sentence_by_sentence(self):
        self.ready()
        self.speaker.begin()
        for piece in ("The plan is ", "saved, Boss. The code", " is **KX", "-4182.** Anything", " else"):
            self.speaker.add(piece)
        self.until(lambda: len(self.engine.said) == 2)  # spoken before the reply is complete
        self.assertEqual(self.said(), ["The plan is saved, Boss.", "The code is KX-4182."])
        self.speaker.flush()
        self.quiet()
        self.assertEqual(self.said()[2], "Anything else")
        self.assertEqual(self.engine.said[0][1], "bm_george")
        self.assertEqual(PretendCard.played, 3 * (RATE // 2))
        self.assertEqual(self.playing, [True, False])  # no gaps in between

    def test_stop_is_immediate(self):
        self.ready()
        self.speaker.begin()
        self.speaker.add("One sentence here. Two sentences here. Three sentences here. ")
        self.until(lambda: PretendCard.played)
        self.speaker.stop()
        self.assertFalse(self.speaker.speaking)
        started = time.monotonic()
        self.until(lambda: not self.speaker._sounding)
        self.assertLess(time.monotonic() - started, 0.15)
        self.assertLess(PretendCard.played, RATE // 2)
        self.speaker.add("More of the old reply. And more. ")
        self.speaker.flush()
        time.sleep(0.1)
        self.assertFalse(self.speaker.speaking)
        self.speaker.begin()  # the next reply is spoken again
        self.speaker.add("A new reply.")
        self.speaker.flush()
        self.quiet()
        self.assertEqual(self.said()[-1], "A new reply.")

    def test_stop_between_two_sentences(self):
        self.ready()
        self.speaker.say("The first sentence.")
        self.until(lambda: self.engine.said)
        self.engine.slow = 1.5
        self.speaker.say("The second takes long to make.")
        self.until(lambda: PretendCard.played == RATE // 2)
        time.sleep(0.05)
        self.assertTrue(self.speaker.audible())
        self.speaker.stop()
        started = time.monotonic()
        self.until(lambda: not self.speaker._sounding)
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertEqual(self.playing, [True, False])

    def test_waits_for_the_person_to_finish(self):
        self.ready()
        self.talking = True
        self.speaker.say("Certainly.")
        time.sleep(0.25)
        self.assertFalse(self.speaker.audible())
        self.talking = False
        self.until(self.speaker.audible)
        self.quiet()
        self.assertTrue(self.speaker.audible())  # the room still echoes for a moment
        self.until(lambda: not self.speaker.audible(), 1)

    def test_person_can_talk_over_it(self):
        self.ready()
        self.engine.clip = np.concatenate([np.full(n, value, np.int16) for n, value in ((RATE, 9000), (RATE // 10, 0), (RATE, 9000))])
        self.speaker.say("First part, second part.")
        self.speaker.say("And one more.")
        self.until(lambda: PretendCard.played > 1.7 * RATE)
        self.talking = True
        started = time.monotonic()
        self.until(lambda: self.playing == [True, False])
        self.assertLess(time.monotonic() - started, 0.1)
        before = PretendCard.played
        time.sleep(0.3)
        self.assertEqual(PretendCard.played, before)  # silent, but not finished
        self.assertTrue(self.speaker.speaking)
        self.talking = False  # it was nothing for Jarvis
        self.quiet()
        self.assertEqual(self.playing, [True, False, True, False])
        self.assertAlmostEqual(PretendCard.played - before, 3 * RATE, delta=RATE // 25)  # from the second part on

    def test_talking_over_it_and_then_stop(self):
        self.ready()
        self.speaker.say("One sentence here.")
        self.speaker.say("Two sentences here.")
        self.until(lambda: PretendCard.played)
        self.talking = True
        self.until(lambda: len(self.playing) == 2)
        self.speaker.stop()
        self.talking = False
        played = PretendCard.played
        time.sleep(0.2)
        self.assertEqual((PretendCard.played, self.playing, self.speaker.speaking), (played, [True, False], False))
        self.speaker.say("Something new.")
        self.quiet()
        self.assertEqual(PretendCard.played, played + RATE // 2)

    def test_picks_up_at_a_pause(self):
        clip = np.full(3 * RATE, 9000, np.int16)
        clip[RATE: RATE + RATE // 10] = clip[2 * RATE: 2 * RATE + RATE // 10] = 0
        self.assertAlmostEqual(speech._phrase_start(clip, int(2.9 * RATE)) / RATE, 2.08, delta=0.03)
        self.assertAlmostEqual(speech._phrase_start(clip, int(2.3 * RATE)) / RATE, 1.08, delta=0.03)  # too soon after
        self.assertEqual([speech._phrase_start(clip, at) for at in (int(0.8 * RATE), 0, -500)], [0, 0, 0])

    def test_long_replies_are_cut_short(self):
        self.ready()
        self.speaker.begin()
        with mock.patch.object(self.speaker, "say") as say:
            for number in range(100):
                self.speaker.add(f"This is line number {number}.\n")
        heard = [call.args[0] for call in say.call_args_list]
        self.assertEqual(heard[-1], "The rest is on your screen.")
        self.assertLess(sum(map(len, heard)), 800)

    def test_long_sentences_are_spoken_in_parts(self):
        self.speaker._ready = self.speaker._started = True  # without the threads, so the parts stay in the queue
        with_commas = "The meeting has moved to Thursday, which leaves your morning free, " * 5 + "and that is all."
        for text in (with_commas, "word " * 100 + "end", "x" * 400, "Short, and whole."):
            self.speaker.say(text)
            parts = [self.speaker._texts.get()[1] for _ in range(self.speaker._left)]
            self.speaker.stop()
            self.assertEqual("".join(parts).replace(" ", ""), text.replace(" ", ""))
            self.assertLessEqual(max(map(len, parts)), 160)
            if text == with_commas:
                self.assertTrue(all(part.endswith(",") for part in parts[:-1]), parts)
        self.assertEqual(len(parts), 1)

    def test_every_voice_is_equally_loud(self):
        times = np.arange(RATE) / RATE
        syllables = np.sin(times * 1400) * (np.sin(times * 9) > 0)  # sound half of the time
        for volume in (0.05, 0.2, 0.9):
            samples = speech._even((volume * syllables).astype(np.float32))
            self.assertLessEqual(np.abs(samples).max(), 1.0)
            decibels = 20 * np.log10(np.sqrt(np.mean(samples[syllables != 0] ** 2)) / speech.LOUDNESS)
            self.assertAlmostEqual(decibels, 0, delta=1)
        self.assertFalse(speech._even(np.zeros(100, np.float32)).any())

    def test_silent_until_the_voice_is_ready(self):
        self.speaker.say("Too early.")
        self.assertFalse(self.speaker.speaking)
        self.speaker.say("A sample.", "bf_emma", wait=True)
        self.until(lambda: self.engine.said)
        self.quiet()
        self.assertEqual(self.engine.said, [("A sample.", "bf_emma")])

    def test_problems_are_explained(self):
        self.engine.fail = ModuleNotFoundError("kokoro_onnx")
        self.speaker.prepare()
        self.until(lambda: self.messages)
        self.assertIn("isn't installed yet", self.messages[0])
        self.engine.fail = None
        self.ready()
        PretendCard.fail = True
        self.speaker.say("Hello.")
        self.until(lambda: len(self.messages) == 2)
        self.assertIn("speakers", self.messages[1])
        self.assertFalse(self.speaker.speaking or self.speaker.audible())
        PretendCard.fail = False
        self.speaker.say("Hello again.")
        self.until(lambda: PretendCard.played)

    @unittest.skipUnless(speech.installed(), "voice not downloaded yet")
    def test_real_voice_says_the_words(self):
        from jarvis.voice import RATE as HEARING_RATE, Transcriber

        win.full_speed()
        engine = speech.Engine(lambda message: None)
        started = time.monotonic()
        engine.load()
        print(f"\nvoice loaded in {time.monotonic() - started:.1f} s")
        transcriber = Transcriber(config.Settings().voice_model)
        for voice in ("bm_george", "bm_fable"):
            started = time.monotonic()
            clip = engine.sound("Good evening. The party plan is saved, and the Harbour Room is booked.", voice)
            took, length = time.monotonic() - started, clip.size / RATE
            print(f"{voice}: {length:.1f} s of speech in {took:.2f} s, peak {np.abs(clip).max()}")
            self.assertLess(took, length / 2.5)
            times = np.arange(0, length, 1 / HEARING_RATE)
            heard = transcriber.text(np.interp(times, np.arange(clip.size) / RATE, clip / 32768).astype(np.float32)).lower()
            for word in ("good evening", "party plan", "saved", "room is booked"):
                self.assertIn(word, heard)


if __name__ == "__main__":
    unittest.main()
