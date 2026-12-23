"""The Claude plan connection, run against a stand-in for the Claude Code program."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fakes import BrainTestCase, FakeDesktop, FakeUI
from jarvis import brain as brain_module
from jarvis import config
from jarvis.brain import HALTED
from jarvis.claude_plan import ClaudePlanBrain
from jarvis.config import Settings

STAND_IN = str(Path(__file__).with_name("fake_claude_code.py"))
LIMITS = {"status": "allowed", "isUsingOverage": False, "unifiedWindows": {
    "five_hour": {"utilization": 0.26, "resetsAt": 1797988200}, "seven_day": {"utilization": 0.18, "resetsAt": 1798045200}}}


def act(*actions, note="Working on it"):
    return {"tool": "computer", "args": {"note": note, "actions": list(actions)}}


class ClaudePlanTest(BrainTestCase):
    def start(self, *turns, approve=True, **settings):
        folder = tempfile.TemporaryDirectory(prefix="jarvis-test-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        script, self.record = Path(folder.name, "script.json"), Path(folder.name, "record")
        script.write_text(json.dumps(turns), "utf-8")
        self.enterContext(mock.patch.object(config, "DATA", Path(folder.name)))
        self.desktop, self.ui = FakeDesktop(), FakeUI(approve)
        command = [sys.executable, STAND_IN, str(script), str(self.record)]
        self.brain = ClaudePlanBrain(Settings(**settings), self.desktop, self.ui, command)
        self.addCleanup(self.close)

    def close(self):
        process = self.brain._claude and self.brain._claude.process
        self.brain.close()
        if process:
            process.wait(5)

    def recorded(self, key):
        entries = [json.loads(line) for line in self.record.read_text("utf-8").splitlines()]
        return [entry[key] for entry in entries if key in entry]

    def results(self):
        """What Claude was told after each tool call, as (texts, number of images, is_error)."""
        return [([p["text"] for p in r["content"] if p["type"] == "text"],
                 sum(p["type"] == "image" for p in r["content"]), r["isError"]) for r in self.recorded("result")]

    def test_answer_and_safe_launch(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "would-be-billed", "CLAUDE_CODE_SESSION_ID": "x"}):
            self.start([{"limits": LIMITS}, {"text": "It is a login page."}])
            self.say("What is on my screen?")
        self.assertEqual(self.ui.reply.strip(), "It is a login page.")
        self.assertIn("What is on my screen?", self.recorded("user")[0])
        self.assertEqual(self.recorded("blocks")[0], ["text", "image"])
        options = self.recorded("options")[0]
        self.assertEqual(options[options.index("--model") + 1], "claude-opus-5-6")
        self.assertEqual(options[options.index("--tools") + 1], "")  # none of Claude Code's own tools
        self.assertIn("--strict-mcp-config", options)
        leaked = [k for k in self.recorded("environment")[0] if not k.startswith(("CLAUDE_CODE_DISABLE", "CLAUDE_CODE_MCP"))]
        self.assertEqual(leaked, [])  # above all, no API key that would be billed instead of the plan
        self.assertEqual(self.recorded("without_token"), [401])
        self.assertNotIn(self.brain._server.token, " ".join(options))
        text, details = self.ui.of("usage")[-1]
        self.assertEqual(text, "26% of plan limit")
        self.assertIn("Weekly limit: 18% used", details)

    def test_group_of_actions(self):
        self.start([{"text": "Typing it now."},
                    act({"action": "left_click", "coordinate": [10, 20]}, {"action": "type", "text": "hi"},
                        note="Typing a greeting"),
                    {"text": "Done."}])
        self.say("Type hi")
        self.assertEqual(self.desktop.done, [("left_click", {"coordinate": [10, 20]}), ("type", {"text": "hi"})])
        texts, images, error = self.results()[0]
        self.assertEqual((texts, images, error), (["1. left_click: OK", "2. type: OK"], 1, False))
        self.assertIn(("Typing a greeting",), self.ui.of("status"))
        self.assertEqual(self.ui.reply.strip(), "Done.")

    def test_failure_halts_rest_of_group(self):
        self.start([act({"action": "left_click", "coordinate": [1, 1]}, {"action": "type", "text": "x"}), {"text": "Sorry."}])
        self.desktop.fail_on = "left_click"
        self.say("Go")
        texts, images, error = self.results()[0]
        self.assertTrue(error)
        self.assertEqual(texts, ["1. left_click: that failed", f"2. type: {HALTED}"])
        self.assertEqual(images, 1)
        self.assertEqual(self.desktop.done, [])

    def test_malformed_calls_are_explained(self):
        self.start([{"tool": "computer", "args": {"note": "x"}}, act({"action": "fly"}), {"tool": "open_app"}, {"text": "OK."}])
        self.say("Go")
        words = [" ".join(texts) for texts, _, error in self.results() if error]
        self.assertEqual(len(words), 3)
        self.assertIn("actions must be a list", words[0])
        self.assertIn("no tool called fly", words[1])

    def test_decline_reaches_claude(self):
        self.start([{"tool": "ask_confirmation", "args": {"action": "Send email", "details": "To Sam"}},
                    {"text": "OK, not sent."}], approve=False)
        self.say("Email Sam")
        self.assertEqual(self.ui.of("confirm"), [("Send email", "To Sam")])
        self.assertIn("declined", self.results()[0][0][0])

    def test_terminal_needs_approval_in_code(self):
        self.start([act({"action": "type", "text": "del *"}), {"text": "Fine."}], approve=False)
        self.desktop.risky = True
        self.say("Clean up")
        self.assertEqual(self.desktop.done, [])
        self.assertTrue(self.results()[0][2])

    def test_stop_is_immediate_and_keeps_the_conversation(self):
        self.start([{"sleep": 8}, {"text": "late"}], [{"text": "Second answer."}])
        self.say("First", wait=False)
        self.until(lambda: self.record.exists() and self.recorded("user"))
        started = time.monotonic()
        self.brain.stop()
        self.finish()
        self.assertLess(time.monotonic() - started, 0.7)
        self.say("Second")
        self.assertEqual(self.ui.reply.strip(), "Second answer.")
        self.assertEqual(len(self.recorded("options")), 1)  # still the same Claude Code

    def test_stop_during_question(self):
        self.start([{"tool": "ask_confirmation", "args": {"action": "A", "details": "B"}}, act({"action": "left_click"})],
                   [{"text": "Hello."}], approve=None)
        self.say("Do it", wait=False)
        self.until(lambda: self.ui.of("confirm"))
        self.brain.stop()
        self.finish()
        self.assertEqual(self.desktop.done, [])
        self.say("Hello")
        self.assertEqual(self.ui.reply.strip(), "Hello.")

    def test_steering_during_an_action(self):
        self.start([{"tool": "ask_confirmation", "args": {"action": "A", "details": "B"}}, {"text": "Switched."}], approve=None)
        self.say("Open Word", wait=False)
        self.until(lambda: self.ui.of("confirm"))
        self.brain.submit("Actually, open Excel")
        self.until(lambda: len(self.recorded("user")) == 2)
        self.ui.approve = True
        self.desktop_question().answer(True)
        self.finish()
        self.assertIn("Actually, open Excel", self.recorded("user")[1])
        self.assertEqual(self.ui.reply.strip(), "Switched.")

    def desktop_question(self):
        import gc
        return next(o for o in gc.get_objects() if isinstance(o, brain_module.Confirmation) and not o._done.is_set())

    def test_late_steering_gets_its_own_turn(self):
        self.start([{"sleep": 0.6}, {"text": "First."}], [{"text": "Second."}])
        self.say("One", wait=False)
        self.until(lambda: self.record.exists() and self.recorded("user"))
        self.brain.submit("Two")
        self.finish()
        self.assertEqual(self.ui.reply.strip(), "Second.")

    def test_problems_are_explained_and_recovered_from(self):
        rejected = {**LIMITS, "status": "rejected", "resetsAt": time.time() + 60}
        self.start([{"error": "authentication_failed", "result": "Not logged in"}])
        self.say("a")
        self.assertIn("Sign in", self.ui.of("error")[0][0])
        self.start([{"limits": rejected}, {"error": "rate_limit", "result": "limit"}])
        self.say("b")
        self.assertIn("reached your Claude plan's limit", self.ui.of("error")[0][0])
        self.start([{"exit": True}])
        self.say("c")
        self.assertIn("scripted crash", self.ui.of("error")[0][0])
        self.say("d")  # a new Claude Code starts by itself
        self.assertEqual(len(self.recorded("options")), 2)

    def test_extra_usage_is_never_spent_silently(self):
        extra = {**LIMITS, "isUsingOverage": True}
        self.start([{"limits": extra}, act({"action": "left_click", "coordinate": [1, 1]}), {"text": "never"}], approve=False)
        self.say("Go")
        self.assertIn("extra usage", self.ui.of("confirm")[0][0])
        self.assertEqual(self.desktop.done, [])
        self.assertIn(("Stopped",), self.ui.of("status"))

    def test_fresh_conversation_after_many_screenshots(self):
        with mock.patch.object(brain_module, "TASK_IMAGES", 2):
            self.start([act({"action": "left_click", "coordinate": [i, i]}) for i in range(3)] + [{"text": "Clicked."}])
            self.say("Click around")
            self.say("What did you do?")
        self.assertEqual(len(self.recorded("options")), 2)
        self.assertIn("Jarvis: Clicked.", self.recorded("user")[1])  # the earlier exchange comes along as text


if __name__ == "__main__":
    unittest.main()
