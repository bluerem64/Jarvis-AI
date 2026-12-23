"""The Gemini connection, run against a stand-in for Google's server."""

import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_gemini import KEY, FakeGemini, do, say
from fakes import BrainTestCase, FakeDesktop, FakeUI
from jarvis import gemini
from jarvis.brain import HALTED
from jarvis.config import Settings
from jarvis.win import parse_combo


class GeminiTest(BrainTestCase):
    def start(self, *replies, approve=True, key=KEY, **settings):
        self.fake = FakeGemini(*replies)
        self.addCleanup(self.fake.close)
        self.desktop, self.ui = FakeDesktop(), FakeUI(approve)
        self.brain = gemini.GeminiBrain(Settings(**settings), self.desktop, self.ui, self.fake.url, key)
        self.addCleanup(self.brain.close)

    def finish(self):
        super().finish()
        self.assertEqual(self.fake.problems, [])

    def results(self, request=-1):
        """What Gemini was told after its calls, as (report, number of images)."""
        steps = [s for s in self.fake.requests[request]["input"] if s["type"] == "function_result"]
        return [(json.loads(s["result"][0]["text"]), len(s["result"]) - 1) for s in steps]

    def test_plain_answer(self):
        self.start([say("It is a login page.")], address="Boss")
        self.say("What is on my screen?")
        self.assertEqual(self.ui.reply, "It is a login page.")
        request = self.fake.requests[0]
        self.assertEqual(request["model"], "gemini-helium")
        self.assertIn("'Boss'", request["system_instruction"])
        content = request["input"][0]["content"]
        self.assertIn("What is on my screen?", content[0]["text"])
        self.assertEqual(content[1]["mime_type"], "image/jpeg")
        self.assertAlmostEqual(self.brain.session_cost, (600 * 1.5 + 400 * 0.075 + 100 * 7.5) / 1e6)

    def test_actions_are_translated(self):
        self.start(
            [do("click", x=500, y=250, intent="Open the menu"), do("move", x=999, y=999),
             do("drag_and_drop", start_x=0, start_y=0, end_x=100, end_y=100), do("type", text="hi", press_enter=True)],
            [do("hotkey", keys=["Control", "a"]), do("press_key", key="ArrowDown"), do("press_key", key=" "),
             do("scroll", x=500, y=500, direction="DOWN", magnitude_in_pixels=500), do("wait", seconds=2)],
            [do("zoom", region=[0, 0, 500, 500])],
            [say("Done.")],
        )
        self.say("Go")
        self.assertEqual(self.desktop.done, [
            ("left_click", {"coordinate": [683, 192]}), ("mouse_move", {"coordinate": [1365, 767]}),
            ("left_click_drag", {"start_coordinate": [0, 0], "coordinate": [137, 77]}), ("type", {"text": "hi\n"}),
            ("key", {"text": "Control+a"}), ("key", {"text": "ArrowDown"}), ("key", {"text": "space"}),
            ("scroll", {"coordinate": [683, 384], "scroll_direction": "down", "scroll_amount": 4}), ("wait", {"duration": 2.0}),
        ])
        for _, args in self.desktop.done:  # every key name must mean something to Windows
            if set(args) == {"text"} and args["text"] != "hi\n":
                parse_combo(args["text"])
        self.assertEqual(self.desktop.zoomed, [0, 0, 683, 384])
        self.assertIn(("Open the menu",), self.ui.of("status"))
        self.assertEqual([images for _, images in self.results(1)], [0, 0, 0, 1])  # one fresh screenshot at the end

    def test_failure_and_bad_arguments(self):
        self.start([do("click", x=1, y=1), do("type", text="x")], [do("click", x=5)], [do("fly")], [say("Sorry.")])
        self.desktop.fail_on = "left_click"
        self.say("Go")
        reports = [report["error"] for report, _ in self.results()]
        self.assertEqual(reports[:2], ["that failed", HALTED])
        self.assertIn("missing or wrong argument", reports[2])
        self.assertIn("no tool called fly", reports[3])
        self.assertEqual(self.desktop.done, [])

    def test_google_safety_check(self):
        sensitive = {"decision": "require_confirmation", "explanation": "Accept the cookie banner?"}
        self.start([do("click", x=1, y=1, safety_decision=sensitive)], [say("Accepted.")])
        self.say("Accept it")
        self.assertEqual(self.ui.of("confirm"), [("Allow this step?", "Accept the cookie banner?")])
        self.assertIs(self.results()[0][0]["safety_acknowledgement"], True)
        self.assertEqual(len(self.desktop.done), 1)

        self.start([do("click", x=1, y=1, safety_decision=sensitive)], [say("Hello.")], approve=False)
        self.say("Accept it")
        self.assertEqual((self.desktop.done, len(self.fake.requests)), ([], 1))  # declined: the task ends
        self.assertIn("left that step undone", self.ui.reply)
        self.say("Hi")
        self.assertIn("left that step undone", self.fake.requests[1]["input"][0]["content"][0]["text"])

        self.start([do("click", x=1, y=1, safety_decision={"decision": "blocked", "explanation": "Harmful."})])
        self.say("Go")
        self.assertEqual((self.desktop.done, self.ui.of("confirm")), ([], []))
        self.assertIn("Harmful.", self.ui.reply)

    def test_own_tools(self):
        marks = [{"kind": "circle", "x": 500, "y": 500, "radius": 100, "text": "Here"}]
        self.start([do("open_app", name="Spotify"), do("show_on_screen", marks=marks)],
                   [do("ask_confirmation", action="Send", details="To Sam")], [say("OK.")], approve=False)
        self.say("Show me")
        mark = self.ui.of("marks")[0][0][0]
        self.assertEqual((mark["x"], mark["y"]), (683, 384))
        self.assertAlmostEqual(mark["radius"], 136.6)
        self.assertIn("declined", self.results()[-1][0]["output"])

    def test_terminal_needs_approval_in_code(self):
        self.start([do("type", text="del *", press_enter=True)], [say("Fine.")], approve=False)
        self.desktop.risky = True
        self.say("Clean up")
        self.assertEqual(self.desktop.done, [])
        self.assertIn("did not allow", self.results()[0][0]["error"])

    def test_stop_is_immediate_and_the_next_task_works(self):
        self.start([2.0, say("late")], [say("Second answer.")])
        self.say("First", wait=False)
        self.until(lambda: self.fake.requests)
        started = time.monotonic()
        self.brain.stop()
        self.finish()
        self.assertLess(time.monotonic() - started, 0.5)
        self.say("Second")
        self.assertEqual(self.ui.reply, "Second answer.")
        self.assertIn("User: First", self.fake.requests[1]["input"][0]["content"][0]["text"])

    def test_steering_mid_task(self):
        self.start([0.3, do("wait")], [0.3, say("Switched.")], [say("Bold too.")])
        self.say("Open Word", wait=False)
        self.until(lambda: self.fake.requests)
        self.brain.submit("Actually, open Excel")
        self.until(lambda: len(self.fake.requests) == 2)
        self.brain.submit("And make it bold")
        self.finish()
        self.assertIn("Actually, open Excel", self.fake.requests[1]["input"][-1]["content"][0]["text"])
        self.assertIn("And make it bold", self.fake.requests[2]["input"][-1]["content"][0]["text"])
        self.assertEqual(self.ui.reply, "Bold too.")

    def test_errors_are_explained_and_recovered_from(self):
        with mock.patch.object(gemini, "RETRY_AFTER", (0.01, 0.01)):
            self.start(429, 404, 503, [say("Back.")], 500, 500, 500, [], [say("Fine.")])
            for words in "abcdef":
                self.say(words)
        errors = [e[0] for e in self.ui.of("error")]
        self.assertIn("limit", errors[0])
        self.assertIn("Pick another model", errors[1])
        self.assertIn("having trouble", errors[2])  # the single 503 before it was retried quietly
        self.assertIn("no answer", errors[3])
        self.assertEqual(len(errors), 4)
        self.assertEqual(self.ui.reply, "Fine.")

    def test_wrong_and_missing_keys(self):
        self.start(key="wrong")
        self.say("Hi")
        self.assertIn("rejected your Gemini API key", self.ui.of("error")[0][0])
        self.start(key="")
        with mock.patch.object(gemini, "get_api_key", lambda _: ""):
            self.say("Hi")
        self.assertIn("Add your Gemini API key", self.ui.of("error")[0][0])
        self.assertEqual(gemini.check_key(KEY, "gemini-helium", self.fake.url), "")
        self.assertIn("rejected", gemini.check_key("wrong", "gemini-helium", self.fake.url))
        self.assertIn("can't use Gemini Carbon", gemini.check_key(KEY, "gemini-4-carbon", self.fake.url))
        self.assertIn("doesn't look like a key", gemini.check_key("kéy\n", "gemini-helium", self.fake.url))

    def test_long_task_rolls_over(self):
        self.start(*[[do("click", x=i, y=i)] for i in range(1, 5)], [say("Finished.")])
        self.brain.max_images = 3
        self.say("Long job")
        first = [r["input"][0]["content"][0]["text"] for r in self.fake.requests]
        self.assertTrue(any("<progress>" in words and "Long job" in words for words in first))
        self.assertEqual(self.ui.reply, "Finished.")

    def test_spend_pause(self):
        self.start([do("click", x=1, y=1)], [say("never")], approve=False, pause_every_usd=0.001)
        self.say("Go")
        self.assertEqual(len(self.fake.requests), 1)
        self.assertEqual(self.ui.of("confirm")[0][0], "Keep going?")


if __name__ == "__main__":
    unittest.main()
