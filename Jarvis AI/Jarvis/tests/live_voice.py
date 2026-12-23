"""Talks to the real app in a pretend room. Run by hand:

    .venv\\Scripts\\python.exe tests\\live_voice.py

Needs both voice models, for hearing and for speaking. Takes two minutes. Nothing is shown or played and the
microphone is never opened: a synthesized voice does the talking, and what Jarvis says comes back through the pretend
microphone, late and with an echo, as in a real room.
"""

import atexit
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

import numpy as np
import sounddevice
from PySide6.QtCore import Qt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_claude import FakeClaude, note, text, tool

LONG = ("Here is a summary of your day. First, the meeting with the design team has moved to three in the afternoon, "
        "which leaves your morning free. Then there is dinner with your sister at eight, at the usual place by the river.")
fake = FakeClaude(
    [text("Playing jazz.")],
    [text(LONG)],
    [text(LONG)],
    [tool("ask_confirmation", action="Send this email to Sam", details="See you Friday.")],
    [text("Sent.")],
    [0.3, note("Working on it."), 40.0, text("This must never show.")],
    [text("Yes, I am here.")],
    [text(LONG)],
    [text("Nothing else today.")],
    [text(LONG)],
)
os.environ["ANTHROPIC_BASE_URL"], os.environ["ANTHROPIC_API_KEY"] = fake.url, "test"

from jarvis import app as app_module
from jarvis import config, voice, win
from jarvis.voice import FRAME, RATE
from test_voice import speak

scratch = tempfile.TemporaryDirectory(prefix="jarvis-test-")
config.DATA, config.SETTINGS_FILE = Path(scratch.name), Path(scratch.name) / "settings.json"
config.Settings(connection="claude_api", speak_replies=True).save()
config.keyring.get_password = lambda *_: None

failures = 0


class Room:
    """All sound in the room, by the clock. What the speakers play comes a little late and echoes off the walls,
    and the microphone passes on what it hears later still, as real sound cards do."""

    SPEAKERS_LATE, MICROPHONE_LATE = 0.12, 0.05

    def __init__(self) -> None:
        self.began = time.monotonic()
        self.people, self.speakers = np.zeros(RATE * 400, np.float32), np.zeros(RATE * 400, np.float32)
        times = np.arange(int(0.4 * RATE)) / RATE
        self.walls = np.random.default_rng(3).normal(0, 0.03, times.size) * np.exp(-17 * times)  # gone after 0.4 s
        self.walls[0] = 1.0

    def now(self) -> int:
        return int((time.monotonic() - self.began) * RATE)

    def say(self, clip: np.ndarray) -> float:
        """Someone speaks. Gives back when they will be done."""
        at = self.now()
        self.people[at:at + clip.size] += clip * 0.5
        return time.monotonic() + clip.size / RATE


room = Room()


class RoomMicrophone:
    """Hears the room, with faint noise. Windows removes all but a trace of what the speakers play."""

    removes_echo = True

    def frames(self, live):
        rng, at = np.random.default_rng(2), room.now()
        while live():
            time.sleep(max(0.0, (at + FRAME - room.now()) / RATE + room.MICROPHONE_LATE))
            played = room.speakers[at:at + FRAME] * (0.003 if RoomMicrophone.removes_echo else 1)
            yield (room.people[at:at + FRAME] + played + rng.normal(0, 0.002, FRAME)).astype(np.float32)
            at += FRAME


class RoomSpeakers:
    """Stands in for sounddevice.OutputStream: whatever is played can be heard in the room."""

    latency = 0.1

    def __init__(self, samplerate, **_options):
        self.rate, self.at, self.end, self.stopped = samplerate, 0, 0.0, True

    def write(self, data):
        now = time.monotonic()
        if now > self.end:  # nothing was playing
            self.end, self.at = now, room.now() + int(room.SPEAKERS_LATE * RATE)
        sound = data.ravel() / 32768 * 0.6
        times = np.arange(0, sound.size / self.rate, 1 / RATE)
        sound = np.convolve(np.interp(times, np.arange(sound.size) / self.rate, sound), room.walls)
        room.speakers[self.at:self.at + sound.size] += sound.astype(np.float32)
        self.at += times.size
        self.end += data.size / self.rate
        time.sleep(max(0.0, self.end - time.monotonic() - self.latency))

    def start(self): self.stopped = False

    def stop(self):
        time.sleep(max(0.0, self.end - time.monotonic()))
        self.stopped = True

    def abort(self):
        room.speakers[room.now():] = 0
        self.end, self.stopped = 0.0, True

    def close(self): pass


def check(name: str, ok: bool, detail: object = "") -> None:
    global failures
    failures += not ok
    print("PASS" if ok else "FAIL", name, f"({detail})" if detail != "" else "", flush=True)


def main() -> int:
    win.full_speed()  # as the app does
    say = {name: speak(sentence, who) for name, (sentence, who) in {
        "chat": ("Yeah, I told him that already, but he never listens.", "af_heart"),
        "jazz": ("Hey Jarvis, open Spotify and play some jazz.", "am_michael"),
        "day": ("What does my day look like?", "am_michael"), "again": ("Say that again, please.", "am_michael"),
        "stop": ("Stop.", "am_michael"), "cough": ("Mhm.", "am_michael"),
        "nod": ("Right.", "am_michael"),
        "email": ("Email Sam that I will see him on Friday.", "am_michael"), "yes": ("Yes, go ahead.", "am_michael"),
        "flight": ("Find me a cheap flight to Denver.", "am_michael"), "name": ("Jarvis?", "am_michael"),
        "there": ("Are you there?", "am_michael"), "hide": ("Please hide yourself, thank you.", "am_michael"),
        "done": ("All right, that will be all, thank you.", "am_michael"),
        "quit": ("Jarvis, shut down.", "am_michael"),
        "mute": ("Jarvis, turn off TTS.", "am_michael"), "unmute": ("Turn your voice back on.", "am_michael"),
    }.items()}
    import anthropic  # noqa: F401  the real app has loaded this by the time anyone speaks

    voice.Microphone, sounddevice.OutputStream = RoomMicrophone, RoomSpeakers
    qt = app_module.QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    qt.setWindowIcon(app_module.make_icon())
    jarvis = app_module.JarvisApp(qt)
    panel, states, speaker = jarvis.panel, [], jarvis.speaker
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    speaker.prepare()
    jarvis.bridge.voice_state.connect(lambda state: states.append((time.monotonic(), state)))

    def until(condition, seconds: float = 12.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            qt.processEvents()
            if condition():
                return True
            time.sleep(0.005)
        return False

    def shown() -> str:
        return panel.reply_label.text().strip()

    def requests() -> int:
        return len(fake.requests)

    def finished() -> bool:
        return until(lambda: not speaker.speaking and not speaker.audible() and not jarvis.brain.running, 30)

    jarvis.start_listening()  # as it does when it starts hidden
    check("waits for its name while hidden", until(lambda: states and states[-1][1] == "waiting", 30) and not panel.isVisible())
    until(lambda: speaker._ready, 30)

    room.say(say["chat"])
    until(lambda: False, say["chat"].size / RATE + 1)
    check("ignores other talk", not panel.isVisible() and not panel.listening and requests() == 0)

    began, done = time.monotonic(), room.say(say["jazz"])
    opened = until(panel.isVisible, 5)
    check("opens when it hears its name", opened and panel.listening, f"{time.monotonic() - began:.2f} s after the first sound of 'Hey Jarvis'")
    check("gets the rest of the sentence", until(lambda: requests() == 1), panel.heard_label.text())
    print(f"  understood {time.monotonic() - done:.2f} s after the last word")
    check("heard the right words", "spotify" in str(fake.requests[0]["messages"][0]["content"][0]).lower())
    check("answers out loud", until(speaker.audible) and shown() == "Playing jazz.")
    print(f"  first word {time.monotonic() - done:.2f} s after the last word")
    finished()

    done = room.say(say["day"])
    check("needs its name only once", until(lambda: requests() == 2), panel.heard_label.text())
    until(speaker.audible)
    until(lambda: False, 2.5)
    began = time.monotonic()
    room.say(say["stop"])
    check("goes quiet when talked over", until(lambda: not speaker._sounding, 2), f"{time.monotonic() - began:.2f} s after the first sound")
    check("stop stops it", until(lambda: not speaker.speaking, 3), f"{time.monotonic() - began:.2f} s after the first sound")
    until(lambda: False, 1.5)
    check("and it stays quiet", not speaker.audible() and requests() == 2)

    room.say(say["again"])
    until(lambda: requests() == 3)
    until(speaker.audible)
    until(lambda: False, 1.5)
    room.say(say["cough"])
    paused = until(lambda: not speaker._sounding, 2)
    check("carries on after a mere 'mhm'", paused and until(lambda: speaker._sounding, 3) and requests() == 3, panel.heard_label.text())
    until(lambda: False, 1.5)
    room.say(say["nod"])
    paused = until(lambda: not speaker._sounding, 2)
    check("and after 'right'", paused and until(lambda: speaker._sounding, 3) and requests() == 3, panel.heard_label.text())
    finished()

    room.say(say["email"])
    check("asks before sending", until(lambda: panel.question is not None), panel.heard_label.text())
    until(speaker.audible)
    until(lambda: False, 0.5)
    room.say(say["yes"])
    check("a yes over its voice approves", until(lambda: shown() == "Sent." and not panel.busy), shown())
    finished()

    room.say(say["flight"])
    until(lambda: "Working on it" in panel.status_label.text())
    check("stops listening while it works", until(lambda: states[-1][1] == "waiting", 14) and panel.isVisible())
    count = requests()
    room.say(say["chat"])
    until(lambda: False, say["chat"].size / RATE + 1)
    check("other talk doesn't reach it", requests() == count and jarvis.brain.running)
    room.say(say["stop"])
    check("stop ends the task without its name", until(lambda: not jarvis.brain.running, 4) and "never" not in shown())

    finished()
    check("disappears after the conversation", until(lambda: not panel.isVisible(), 20) and states[-1][1] == "waiting")
    room.say(say["name"])
    check("comes back when called", until(panel.isVisible, 4) and panel.listening)
    until(lambda: False, 1.5)
    room.say(say["there"])
    check("and hears what comes next", until(lambda: shown() == "Yes, I am here."), panel.heard_label.text())
    finished()

    room.say(say["again"])
    until(speaker.audible)
    until(lambda: False, 1.5)
    room.say(say["mute"])
    check("turns his voice off when told to", until(lambda: not jarvis.settings.speak_replies, 5) and not speaker.speaking)
    check("and keeps the words on screen", shown() == LONG and "voice is off" in panel.status_label.text())
    until(lambda: not speaker.audible(), 2)
    heard = []
    listening = jarvis.bridge.speaking.connect(heard.append)
    room.say(say["day"])
    check("then answers without a sound", until(lambda: shown() == "Nothing else today." and not jarvis.brain.running)
          and not until(lambda: heard or speaker.speaking, 1.5))
    jarvis.bridge.speaking.disconnect(listening)
    room.say(say["unmute"])
    check("and speaks again when told to", until(speaker.audible, 6) and jarvis.settings.speak_replies, shown())
    finished()

    room.say(say["again"])
    until(speaker.audible)
    until(lambda: False, 1.5)
    count, done = requests(), room.say(say["done"])
    check("that will be all ends it", until(lambda: not panel.isVisible() and not speaker.speaking, 6), f"{time.monotonic() - done:.2f} s after the last word")
    check("without a reply", not until(lambda: speaker.audible() and not speaker._echo_until or speaker.speaking or requests() > count, 2.5))
    panel.appear(activate=False)
    jarvis.voice.listen()
    room.say(say["hide"])
    check("hides when told to", until(lambda: not panel.isVisible(), 5) and requests() == count)
    room.say(say["chat"])
    until(lambda: False, say["chat"].size / RATE + 1)
    check("and doesn't listen in while hidden", requests() == count and not panel.listening)
    panel.appear(activate=False)

    # Where Windows can't remove the echo, it must not listen to itself.
    RoomMicrophone.removes_echo, count = False, requests()
    jarvis.voice.listen()
    speaker.say("Jarvis, open the calendar for today.")
    until(speaker.audible)
    interrupted = until(lambda: jarvis.voice.hearing or not speaker.speaking, 20) and jarvis.voice.hearing
    until(lambda: False, 2)
    check("doesn't hear itself", not interrupted and requests() == count, panel.heard_label.text())
    jarvis.voice.audible = lambda: False
    speaker.say("Open the calendar for today.")
    check("(it would have, without that care)", until(lambda: jarvis.voice.hearing, 8))
    jarvis.stop()
    until(lambda: not jarvis.brain.running)

    jarvis.voice.stop()
    jarvis.on_voice_state("off")
    count = requests()
    room.say(say["jazz"])
    until(lambda: False, 4)
    check("hears nothing with the microphone off", requests() == count and not panel.listening)
    check("requests were valid", not fake.problems, fake.problems or "")
    jarvis.start_listening()
    until(lambda: states[-1][1] == "waiting", 10)
    done = room.say(say["quit"])
    with mock.patch.object(jarvis.app, "quit") as closed:
        check("quits when told to", until(lambda: closed.called, 12) and not jarvis.voice.on, f"{time.monotonic() - done:.1f} s after the last word")
    check("after saying goodbye", shown() == "Goodbye." and requests() == count)
    atexit._run_exitfuncs()  # os._exit skips these, and the voice would leave a temporary folder behind
    return failures


if __name__ == "__main__":
    code = main()
    scratch.cleanup()
    sys.stdout.flush()
    os._exit(1 if code else 0)
