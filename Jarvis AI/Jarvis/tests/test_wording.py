"""What Jarvis takes as a command to himself, and what he leaves to the AI."""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.wording import command, leaving

UNDERSTOOD = {
    "dismiss": """All right, that will be all, thank you. | That will be all. | Alright, that'll be all. | Okay so that will be all for today, thank you so much.
        Like, that'll be all, bro. | That would be all, thanks Jarvis. | That's all I need, thanks. | No, that's all. | That's all for now. | That is everything, thank you.
        Yeah that's it, thank you. | Nothing else, thanks. | I'm done with you for today. | No thanks, I'm good. | We're done here. | Goodbye, Jarvis. | Okay, bye.
        See you later, man. | You can go now. | Thank you, you're dismissed. | I don't need you anymore. | That'll do, Jarvis. | Stop, that will be all.
        Great job, that will be all I need from you. | Hide yourself, that'll be all. | I think that will be all, have a good night. | Go to sleep.""",
    "hide": """Please hide yourself, thank you. | Hide. | Can you hide for a bit? | All right, go hide now, please. | Okay hide yourself real quick, thanks.
        Get out of my way, please. | Could you disappear for a minute? | I need you to hide right now. | Hide from my screen. | Go away.""",
    "quit": """Turn off. | All right, turn off, thank you. | Please shut down now. | Okay Jarvis, quit. | Can you turn yourself off, please? | Shut yourself down completely.
        Close yourself. | Okay, power down. | Thanks, that will be all, shut down. | Quit Jarvis. | You can turn off now.""",
    "mute": """Turn off TTS. | All right, turn off your voice, thank you. | Mute yourself please, thanks. | Can you turn the TTS off for now? | Okay, mute. | Stop talking out loud.""",
    "unmute": "Turn TTS back on. | Okay, you can talk again, thank you. | Unmute. | Can you turn your voice on again, please? | Alright, turn on TTS.",
    "stop": """Stop. | Okay okay, stop talking. | All right, that's enough. | Please stop, thank you. | Never mind. | Shut up, man. | Stop stop stop. | Can you be quiet, please?
        Forget it. | No, stop that right now. | Cancel that, please.""",
    "": """Turn off the music. | Turn off the lights, please. | Turn off Bluetooth. | Shut down my computer. | Shut down Discord. | Quit Spotify. | Close the window.
        Hide the taskbar. | Hide this window, thank you. | Mute Discord. | Turn off my microphone. | Turn it off. | Stop the video. | Stop the timer and thank you. | Cancel my meeting.
        Don't stop. | Don't hide. | I don't want you to turn off. | That will be all right. | That's all wrong. | That's not all. | That's all? | Is that all? | Yes, shut down.
        Open Spotify and that will be all. | Write an email that says that will be all. | I'm done. | I'm finished. | I'm good at chess. | That's it. | Bye bye birdie lyrics.
        Thank you. | Okay. | Good job. | All right. | What does goodbye mean in French? | Say goodbye to Sam. | How do I turn off notifications? | Turn off the voice assistant on my TV.
        When will that be all done? | Stop by the store reminder. | Turn off? | Why did you stop? | I need everything for now. | """,
}


class WordingTest(unittest.TestCase):
    def test_commands(self):
        for name, sentences in UNDERSTOOD.items():
            for text in (t.strip() for line in sentences.splitlines() for t in line.split("|")):
                for said in (text, text.replace(",", "").rstrip("."), f"Hey Jarvis, {text}", text.replace("'", "\u2019")):
                    with self.subTest(said):
                        self.assertEqual(command(said), name)

    def test_without_his_name(self):
        """While he works, this much is enough. Everyday words are not."""
        for text in ("All right, that will be all, thank you.", "That'll be all."):
            self.assertTrue(leaving(text), text)
        for text in ("Bye.", "That's all.", "See you later.", "Hide.", "Stop."):
            self.assertFalse(leaving(text), text)

    def test_quick(self):
        began = time.perf_counter()
        for text in ("okay so " * 24, "good job man thanks a lot " * 7 + "x", "that will be all for now " * 7 + "music"):
            self.assertEqual(command(text), "")
        self.assertLess(time.perf_counter() - began, 0.1)


if __name__ == "__main__":
    unittest.main()