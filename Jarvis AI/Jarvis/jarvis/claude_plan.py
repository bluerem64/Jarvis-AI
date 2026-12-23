"""Claude through the user's own Claude plan.

Jarvis runs Anthropic's unmodified Claude Code program, signed in by the user,
with all of its own tools turned off. Claude Code talks to Claude; Jarvis only
supplies the screen, mouse and keyboard tools. Jarvis never sees the sign-in.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path

from . import config
from .brain import Brain, BrainError, Call, Image, Outcome, shared_tools
from .desktop import ActionError, Stopped
from .tool_server import ToolServer

log = logging.getLogger("jarvis")

SIGN_IN = "You're not signed in to Claude. Open Settings and click Sign in."
NOT_INSTALLED = "Claude Code isn't installed. Get it from claude.com/code, or switch to an API key in Settings."
HOUR_MS = "3600000"  # approvals can wait a long time for the person

_point = {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}
COMPUTER_TOOL = {
    "name": "computer",
    "description": (
        "Use the mouse and keyboard, and look at the screen. The actions run in order and stop at the first one that "
        "fails. A fresh screenshot comes back at the end. Coordinates are [x, y] pixels in the latest screenshot."
    ),
    "schema": {
        "type": "object",
        "properties": {
            "note": {"type": "string", "description": "What you're doing, in a few words the user sees while it runs, "
                                                      "such as 'Opening the File menu'"},
            "actions": {"type": "array", "minItems": 1, "items": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": [
                        "left_click", "right_click", "middle_click", "double_click", "triple_click", "left_click_drag",
                        "mouse_move", "scroll", "type", "key", "hold_key", "wait", "zoom", "screenshot"]},
                    "coordinate": {**_point, "description": "Where to click, scroll or move to, or where a drag ends"},
                    "start_coordinate": {**_point, "description": "Where a drag starts"},
                    "text": {"type": "string", "description": (
                        "type: the text. key and hold_key: a key or combination such as Return, ctrl+s or alt+Tab. "
                        "Clicks and scroll: a modifier to hold, such as ctrl")},
                    "scroll_direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                    "scroll_amount": {"type": "integer", "description": "Wheel notches, 1 to 50"},
                    "repeat": {"type": "integer", "description": "key: how many times to press it"},
                    "duration": {"type": "number", "description": "wait and hold_key: seconds"},
                    "region": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
                               "description": "zoom: [x0, y0, x1, y1] to see enlarged"},
                },
                "required": ["action"],
            }},
        },
        "required": ["note", "actions"],
    },
}
TOOLS = [COMPUTER_TOOL, *shared_tools("screenshot pixels")]


# --- the Claude Code program ---------------------------------------------------------

def find_claude() -> str:
    """Path of the installed Claude Code, or an empty string."""
    installed = Path.home() / ".local" / "bin" / "claude.exe"
    return str(installed) if installed.exists() else shutil.which("claude.exe") or ""


def _environment(**extra: str) -> dict[str, str]:
    """The user's environment without anything that would redirect or re-bill Claude Code.

    An API key found here would be used, and charged, instead of the plan.
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ANTHROPIC", "CLAUDE"))}
    if "CLAUDE_CONFIG_DIR" in os.environ:  # where the user keeps their sign-in
        env["CLAUDE_CONFIG_DIR"] = os.environ["CLAUDE_CONFIG_DIR"]
    env["NO_PROXY"] = ",".join(filter(None, [env.get("NO_PROXY"), "127.0.0.1"]))
    env.update(extra)
    return env


def account() -> tuple[bool, str]:
    """(ready, what to tell the person). Slow: call from a worker thread."""
    claude = find_claude()
    if not claude:
        return False, NOT_INSTALLED
    try:
        output = subprocess.run([claude, "auth", "status"], env=_environment(), capture_output=True, timeout=30,
                                stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        status = json.loads(output)
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        log.warning("Could not check the Claude sign-in: %s", err)
        return False, "Couldn't check your Claude sign-in. Try again in a moment."
    if not status.get("loggedIn") or status.get("authMethod") != "claude.ai":
        return False, "Not signed in yet. Click Sign in and approve it in your browser."
    plan = str(status.get("subscriptionType") or "").title()
    return True, f"Signed in to your Claude {plan} plan." if plan else "Signed in to Claude."


def sign_in() -> tuple[bool, str]:
    """Open Anthropic's sign-in page in the browser and wait. Slow: call from a worker thread."""
    claude = find_claude()
    if not claude:
        return False, NOT_INSTALLED
    try:  # stdin stays open: at end of input the program would stop waiting for the browser
        with subprocess.Popen([claude, "auth", "login", "--claudeai"], env=_environment(), stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=subprocess.CREATE_NO_WINDOW) as process:
            try:
                process.wait(300)
            except subprocess.TimeoutExpired:
                process.kill()
    except OSError as err:
        return False, f"Couldn't open the sign-in page: {err}"
    return account()


class ClaudeCode:
    """One running Claude Code conversation."""

    def __init__(self, command: list[str], env: dict[str, str]) -> None:
        folder = config.DATA / "claude"  # an empty folder, so no project files are picked up
        folder.mkdir(parents=True, exist_ok=True)
        self.events: queue.Queue[dict | None] = queue.Queue()  # None: the program has ended
        self.errors: deque[str] = deque(maxlen=20)
        self.process = subprocess.Popen(
            command, env=env, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
        )
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_errors, daemon=True).start()

    def _read(self) -> None:
        with self.process.stdout as lines:
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    self.events.put(event)
        self.events.put(None)

    def _read_errors(self) -> None:
        with self.process.stderr as lines:
            self.errors.extend(lines)

    def send(self, message: dict) -> None:
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as err:
            raise RuntimeError(f"Claude Code stopped. {self.last_error()}".strip()) from err

    def last_error(self) -> str:
        return " ".join(line.strip() for line in list(self.errors)[-3:])[:300]

    def close(self) -> None:
        self.process.kill()
        self.process.wait()
        try:
            self.process.stdin.close()
        except OSError:
            pass  # unsent input for a program that has gone


class ClaudePlanBrain(Brain):
    def __init__(self, settings, desktop, ui, command: list[str] | None = None) -> None:
        self._command = command  # tests run a stand-in for Claude Code
        self._claude: ClaudeCode | None = None
        self._server: ToolServer | None = None
        self._images = 0
        self._in_turn = False  # Claude is working on a request
        self._sent: dict[str, str] = {}  # message id -> how far Claude Code has got with it
        self._one_at_a_time = threading.Lock()
        self._limits: dict = {}
        self._extra_usage_approved = False
        super().__init__(settings, desktop, ui)

    def _new_conversation(self) -> None:
        super()._new_conversation()
        self._end()

    def close(self) -> None:
        self._end()
        server, self._server = self._server, None
        if server:
            server.close()

    def _end(self) -> None:
        """Close this conversation's Claude Code, if it is running."""
        claude, self._claude = self._claude, None
        self._in_turn = False
        self._images = 0
        self._sent.clear()
        if claude:
            claude.close()

    def _image_count(self) -> int:
        return self._images

    # --- running Claude Code --------------------------------------------------------------

    def _start(self) -> ClaudeCode:
        if self._server is None:
            self._server = ToolServer(TOOLS, self._call_tool)
        command = self._command or [find_claude()]
        if not command[0]:
            raise ActionError(NOT_INSTALLED)
        prompt = config.DATA / "system-prompt.txt"  # a file, since a Windows command line has a length limit
        prompt.parent.mkdir(parents=True, exist_ok=True)
        prompt.write_text(self._system, "utf-8")
        server = {"type": "http", "url": self._server.url, "alwaysLoad": True, "timeout": int(HOUR_MS),
                  "headers": {"Authorization": "Bearer ${JARVIS_TOOL_TOKEN}"}}
        options = [
            "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages",
            "--model", self._model, "--effort", self._effort, "--system-prompt-file", str(prompt),
            # Only Jarvis's tools: none of Claude Code's own, and none of the user's Claude Code setup.
            "--tools", "", "--mcp-config", json.dumps({"mcpServers": {"jarvis": server}}), "--strict-mcp-config",
            "--allowedTools", "mcp__jarvis", "--permission-mode", "dontAsk", "--restricted", "--disable-slash-commands",
            # Conversations with screenshots stay small and are not saved to disk.
            "--autocompact", "100000", "--no-session-persistence",
        ]
        return ClaudeCode(command + options, _environment(
            JARVIS_TOOL_TOKEN=self._server.token,
            CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT=HOUR_MS,
            CLAUDE_CODE_DISABLE_CLAUDE_MDS="1",
            CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        ))

    def _say(self, text: str, picture: str = "") -> None:
        content: list[dict] = [{"type": "text", "text": text}]
        if picture:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": picture}})
            self._images += 1
        message_id = str(uuid.uuid4())
        self._sent[message_id] = "sent"
        self._claude.send({"type": "user", "uuid": message_id, "message": {"role": "user", "content": content},
                           "parent_tool_use_id": None})

    def _work(self, text: str) -> None:
        opening, picture = self._opening(text), self.desktop.screenshot()
        if self._claude is None:
            self._claude = self._start()
        claude = self._claude  # closing Jarvis clears the attribute
        self._sent.clear()
        self._in_turn = self._started = True
        self.ui.status("Thinking")
        self._say(opening, picture)
        error, talking = "", False
        while True:
            if self.desktop.cancel.is_set():
                raise Stopped
            follow_up = self._take_queued()
            if follow_up:  # Claude reads it as soon as the current action is done
                self._say(follow_up)
            try:
                event = claude.events.get(timeout=0.05)
            except queue.Empty:
                continue
            if event is None:
                if self.desktop.cancel.is_set():
                    raise Stopped
                raise RuntimeError(f"Claude Code stopped unexpectedly. {claude.last_error()}".strip())

            kind = event.get("type")
            if kind == "stream_event":
                part = event.get("event", {})
                if part.get("type") == "message_start":
                    talking = False
                elif part.get("type") == "content_block_delta" and part["delta"].get("type") == "text_delta":
                    if not talking:
                        self.ui.reply_start()
                        talking = True
                    self.ui.reply_text(part["delta"]["text"])
            elif kind == "command_lifecycle" and event.get("command_uuid") in self._sent:
                self._sent[event["command_uuid"]] = event.get("state", "")
            elif kind == "rate_limit_event":
                self._show_limits(event.get("rate_limit_info") or {})
            elif kind == "assistant":
                error = event.get("error") or error
                said = [b["text"] for b in event["message"].get("content", []) if b.get("type") == "text"]
                self._actions.extend(f"said: {words}" for words in said if words.strip())
            elif kind == "result":
                if event.get("is_error"):
                    raise BrainError(self._explain_result(error, str(event.get("result") or "")))
                if event.get("stop_reason") == "refusal":
                    raise BrainError("Claude declined this request. Try asking a different way.")
                if any(state in ("sent", "queued") for state in self._sent.values()):
                    self._sent = {k: v for k, v in self._sent.items() if v in ("sent", "queued")}
                    continue  # a message arrived too late for this turn, so another turn follows
                self._in_turn = False
                self._finished(str(event.get("result") or "").strip())
                return

    def _after_stop(self) -> None:
        """Interrupt Claude but keep the conversation. If that doesn't work, start over."""
        if not self._in_turn or not self._claude:
            return
        if any(state in ("sent", "queued") for state in self._sent.values()):
            return self._new_conversation()  # an unread message would start another turn
        self._in_turn = False
        try:
            self._claude.send({"type": "control_request", "request_id": str(uuid.uuid4()),
                               "request": {"subtype": "interrupt"}})
            deadline = time.monotonic() + 2
            while True:
                event = self._claude.events.get(timeout=max(0.01, deadline - time.monotonic()))
                if event is None:
                    break
                if event.get("type") == "result":
                    return
        except (queue.Empty, RuntimeError):
            pass
        self._new_conversation()

    # --- limits and errors ----------------------------------------------------------------------

    def _show_limits(self, info: dict) -> None:
        self._limits = info
        windows = info.get("unifiedWindows") or {}
        lines = []
        for key, name in (("five_hour", "5-hour limit"), ("seven_day", "Weekly limit")):
            window = windows.get(key) or {}
            if window.get("utilization") is not None:
                lines.append((window["utilization"], f"{name}: {window['utilization']:.0%} used, "
                                                     f"resets {_clock(window.get('resetsAt'))}"))
        if info.get("isUsingOverage"):
            self.ui.usage("Extra usage", "You're past your plan's limits. Anthropic bills extra usage separately.")
        elif lines:
            most = max(lines)[0]
            self.ui.usage(f"{most:.0%} of plan limit", "\n".join(line for _, line in lines))

    def _explain_result(self, error: str, text: str) -> str:
        if error in ("authentication_failed", "oauth_org_not_allowed"):
            return SIGN_IN
        if error == "rate_limit" and self._limits.get("status") == "rejected":
            return (f"You've reached your Claude plan's limit. It resets {_clock(self._limits.get('resetsAt'))}. "
                    "Until then, you can switch to an API key in Settings.")
        log.error("Claude Code error %s: %s", error, text)
        return text or "Claude couldn't finish this. Try again."

    # --- tools: called from the server's threads ----------------------------------------------------

    def _call_tool(self, name: str, args: dict) -> Outcome:
        with self._one_at_a_time:
            if not self._in_turn or self.desktop.cancel.is_set():
                return Outcome(["Not executed: the user pressed Stop."], error=True)
            try:
                self._count_step()
                if self._limits.get("isUsingOverage") and not self._extra_usage_approved:
                    question = "You're past your Claude plan's limits. Anthropic bills extra usage separately."
                    if not self._confirm("Keep going on extra usage?", question, may_auto_continue=False).approved:
                        raise Stopped
                    self._extra_usage_approved = True
                outcomes, stopped = self._execute(self._calls(name, args))
                if stopped:
                    raise Stopped
            except Stopped:
                self.stop()
                return Outcome(["The user pressed Stop."], error=True)
            except ActionError as err:
                return Outcome([str(err)], error=True)
            except Exception as err:
                log.exception("Tool %s failed", name)
                return Outcome([f"{name} failed: {err}"], error=True)
            self.ui.status("Thinking")
            combined = self._combine(name, args, outcomes)
            self._images += sum(isinstance(part, Image) for part in combined.parts)
            return combined

    @staticmethod
    def _calls(name: str, args: dict) -> list[Call]:
        if name != "computer":
            return [Call(name, args)]
        actions = args.get("actions")
        if not isinstance(actions, list) or not actions or not all(isinstance(a, dict) for a in actions):
            raise ActionError("actions must be a list with at least one action")
        note = str(args.get("note") or "")
        return [Call(str(a.get("action")), {k: v for k, v in a.items() if k != "action"}, note) for a in actions]

    @staticmethod
    def _combine(name: str, args: dict, outcomes: list[Outcome]) -> Outcome:
        """One answer for the whole group, saying what happened to each action."""
        if len(outcomes) == 1:
            return outcomes[0]
        parts: list[str | Image] = []
        for number, (action, outcome) in enumerate(zip(args["actions"], outcomes), 1):
            words = " ".join(part for part in outcome.parts if isinstance(part, str))
            parts.append(f"{number}. {action.get('action')}: {words or 'OK'}")
            parts.extend(part for part in outcome.parts if isinstance(part, Image))
        return Outcome(parts, any(outcome.error for outcome in outcomes))


def _clock(timestamp) -> str:
    """'at 6:50 PM', or 'on Tuesday at 6:50 PM' when that isn't today."""
    if not timestamp:
        return "later"
    when = datetime.fromtimestamp(timestamp)
    time_of_day = when.strftime("%I:%M %p").lstrip("0")
    return f"at {time_of_day}" if when.date() == datetime.now().date() else f"on {when:%A} at {time_of_day}"
