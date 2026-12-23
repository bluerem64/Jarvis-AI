"""Claude through the API, with the user's own key."""

from __future__ import annotations

import logging
import queue
import sys
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING

from .brain import Brain, BrainError, Call, Image, Outcome, shared_tools
from .config import MODELS, get_api_key
from .desktop import ActionError, Stopped

if TYPE_CHECKING:
    import anthropic  # takes several seconds to load, so at run time only worker threads import it

log = logging.getLogger("jarvis")

TOOLS: list[dict] = [
    {"type": "computer_toolset_20260801"},
    *({"name": t["name"], "description": t["description"], "input_schema": t["schema"]}
      for t in shared_tools("screenshot pixels")),
]


def preload() -> None:
    """Load the Claude library in the background, so the panel can open at once."""
    threading.Thread(target=lambda: __import__("anthropic"), daemon=True).start()


def check_key(key: str, model: str) -> str:
    """Empty when the key works. Looking up a model is free. Slow: call from a worker thread."""
    import anthropic

    try:
        anthropic.Anthropic(api_key=key, timeout=15.0, max_retries=0).models.retrieve(model)
    except anthropic.AuthenticationError:
        return "Claude rejected this key. Check that you copied all of it."
    except anthropic.NotFoundError:
        return f"The key works, but it can't use {MODELS[model][0]}."
    except anthropic.APIStatusError as err:
        return f"Claude returned an error ({err.status_code}): {err.message}"
    except anthropic.APIConnectionError:
        return "Can't reach Claude. Check your internet connection."
    return ""


def text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def image_block(data: str) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


class ClaudeBrain(Brain):
    def __init__(self, settings, desktop, ui, client: anthropic.Anthropic | None = None) -> None:
        self._client, self._client_key = client, None
        self._fixed_client = client is not None
        super().__init__(settings, desktop, ui)

    def _new_conversation(self) -> None:
        super()._new_conversation()
        self.messages: list[dict] = []

    def _image_count(self) -> int:
        return sum(
            1
            for message in self.messages if message["role"] == "user"
            for block in message["content"]
            for part in (block["content"] if block["type"] == "tool_result" else [block])
            if part["type"] == "image"
        )

    def _say(self, text: str) -> None:
        """A user message with the current screen."""
        self.messages.append({"role": "user", "content": [text_block(text), image_block(self.desktop.screenshot())]})
        self._started = True

    def _work(self, text: str) -> None:
        self._say(self._opening(text))
        while True:
            self._count_step()
            message = self._ask()
            if message.stop_reason == "refusal":
                raise BrainError("Claude declined this request. Try asking a different way.")
            if message.content:
                self.messages.append({"role": "assistant", "content": message.content})
            calls = [block for block in message.content if block.type == "tool_use"]
            said = "".join(block.text for block in message.content if block.type == "text").strip()

            if message.stop_reason != "tool_use":
                if calls:  # cut off mid-call: answer the calls so the history stays valid
                    cut_off = Outcome(["Not executed: the response was cut off."], error=True)
                    self.messages.append({"role": "user", "content": [self._result(c, cut_off) for c in calls]})
                follow_up = self._take_queued()
                if not follow_up:
                    self._finished(said)
                    return
                if said:
                    self._transcript.append(f"Jarvis: {said}")
                self._say(follow_up)
                continue

            if said:
                self._actions.append(f"said: {said}")
            outcomes, stopped = self._execute(
                [Call(c.name, c.input if isinstance(c.input, dict) else {}) for c in calls])
            results = [self._result(call, outcome) for call, outcome in zip(calls, outcomes)]
            follow_up = "" if stopped else self._take_queued()
            if follow_up:
                results.append(text_block(follow_up))
            self.messages.append({"role": "user", "content": results})
            if stopped:
                raise Stopped
            if self._image_count() > self.max_images:
                self._new_conversation()
                self._say(self._progress())

    @staticmethod
    def _result(call, outcome: Outcome) -> dict:
        content = [image_block(p.data) if isinstance(p, Image) else text_block(p) for p in outcome.parts]
        result = {"type": "tool_result", "tool_use_id": call.id, "content": content}
        if call.toolset_name:
            result["toolset_name"] = call.toolset_name
        if outcome.error:
            result["is_error"] = True
        return result

    # --- talking to Claude -------------------------------------------------------------

    def _get_client(self) -> anthropic.Anthropic:
        if self._fixed_client:
            return self._client
        key = get_api_key("anthropic")
        if not key:
            raise ActionError("Add your Claude API key in Settings to get started.")
        if key != self._client_key:
            if not hasattr(sys.modules.get("anthropic"), "Anthropic"):
                self.ui.status("Starting up")
            import anthropic

            self._client, self._client_key = anthropic.Anthropic(api_key=key, timeout=120.0), key
        return self._client

    def _request(self) -> dict:
        request = {
            "model": self._model,
            "max_tokens": 32000,
            "system": [{"type": "text", "text": self._system, "cache_control": {"type": "ephemeral"}}],
            "cache_control": {"type": "ephemeral"},
            "output_config": {"effort": self._effort},
            "tools": TOOLS,
            "messages": list(self.messages),
        }
        if self._model == "claude-haiku-5-5":
            request["thinking"] = {"type": "adaptive", "display": "summarized"}
        else:
            # "updates" returns Claude's short progress notes between actions. The
            # fallback re-runs a wrongly declined request on another Claude model.
            request["thinking"] = {"type": "adaptive", "display": "updates"}
            request["fallbacks"] = "default"
            request["betas"] = ["thinking-display-updates-2026-08-18", "server-side-fallback-2026-07-01"]
        return request

    def _ask(self):
        client = self._get_client()
        self.ui.status("Thinking")
        note, started = "", False
        for event in self._events(client, self._request()):
            if event.type == "content_block_start":
                note = ""
            elif event.type == "content_block_delta" and event.delta.type == "text_delta":
                if not started:
                    self.ui.reply_start()
                    started = True
                self.ui.reply_text(event.delta.text)
            elif event.type == "content_block_delta" and event.delta.type == "thinking_delta":
                note += event.delta.thinking
                if note.strip():
                    self.ui.status(note.strip())
            elif event.type == "final_message":
                self._add_cost(event.message.usage)
                return event.message
        raise RuntimeError("Claude's reply ended early.")

    def _events(self, client: anthropic.Anthropic, request: dict):
        """Stream events, then one "final_message".

        The network read has its own thread, so Stop takes effect at once even
        while Claude is silent. An abandoned read closes itself at its next event.
        """
        inbox: queue.Queue = queue.Queue()
        abandoned = threading.Event()

        def read() -> None:
            try:
                with client.beta.messages.stream(**request) as stream:
                    for event in stream:
                        if abandoned.is_set():
                            return
                        inbox.put(event)
                    inbox.put(SimpleNamespace(type="final_message", message=stream.get_final_message()))
            except Exception as err:  # raised again in the task's own thread
                inbox.put(err)

        threading.Thread(target=read, daemon=True).start()
        try:
            while True:
                if self.desktop.cancel.is_set():
                    raise Stopped
                try:
                    item = inbox.get(timeout=0.05)
                except queue.Empty:
                    continue
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            abandoned.set()

    def _add_cost(self, usage) -> None:
        _, price_in, price_out, price_cached = MODELS[self._model]
        self._spent((
            usage.input_tokens * price_in
            + (usage.cache_creation_input_tokens or 0) * price_in * 1.25
            + (usage.cache_read_input_tokens or 0) * price_cached
            + usage.output_tokens * price_out
        ) / 1_000_000, "Estimated Claude API cost since Jarvis started")

    def _explain(self, err: Exception) -> str | None:
        import anthropic

        if isinstance(err, anthropic.AuthenticationError):
            return "Your API key was rejected. Check it in Settings."
        if isinstance(err, anthropic.PermissionDeniedError):
            return f"This API key isn't allowed to use {MODELS[self._model][0]}. {err.message}"
        if isinstance(err, anthropic.RateLimitError):
            return "Claude is rate limiting this key. Wait a minute, then try again."
        if isinstance(err, anthropic.APIStatusError):
            log.error("API error %s, request %s: %s", err.status_code, err.request_id, err.message)
            if "credit balance" in err.message:
                return ("Your Anthropic account is out of API credits. Add some at platform.claude.com, under Billing, "
                        "or switch to your Claude plan in Settings.")
            return f"Claude returned an error ({err.status_code}): {err.message}"
        if isinstance(err, anthropic.APIConnectionError):
            return "Can't reach Claude. Check your internet connection."
        return None
