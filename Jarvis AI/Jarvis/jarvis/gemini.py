"""Gemini through Google's Interactions API, with the user's own key.

The whole conversation is sent each time and Google is asked not to store it.
Coordinates from Gemini run from 0 to 1000 across and down the screenshot.
"""

from __future__ import annotations

import json
import logging
import queue
import threading

import httpx2 as httpx

from .brain import Brain, BrainError, Call, Image, Outcome, shared_tools
from .config import GEMINI_MODELS, get_api_key
from .desktop import ActionError, Stopped

log = logging.getLogger("jarvis")

URL = "https://generativelanguage.googleapis.com/v1beta"
RETRY_AFTER = (1.0, 3.0)  # seconds; for errors on Google's side
CLICKS = {"click": "left_click", "double_click": "double_click", "triple_click": "triple_click",
          "middle_click": "middle_click", "right_click": "right_click", "move": "mouse_move"}
ZOOM = {
    "name": "zoom",
    "description": "See part of the screen enlarged, to read small text. "
                   "region is [left, top, right, bottom], from 0 to 1000 across and down the screenshot.",
    "schema": {"type": "object", "required": ["region"],
               "properties": {"region": {"type": "array", "items": {"type": "number"}}}},
}


def _simple(schema):
    """Gemini accepts only part of JSON Schema."""
    if isinstance(schema, dict):
        return {k: _simple(v) for k, v in schema.items() if k != "additionalProperties"}
    return [_simple(v) for v in schema] if isinstance(schema, list) else schema


TOOLS = [
    {"type": "computer_use", "environment": "desktop", "enable_prompt_injection_detection": True,
     "excluded_predefined_functions": ["key_down", "key_up", "mouse_down", "mouse_up"]},
    *({"type": "function", "name": t["name"], "description": t["description"], "parameters": _simple(t["schema"])}
      for t in [ZOOM, *shared_tools("from 0 to 1000 across and down the screenshot")]),
]


class GeminiError(Exception):
    """An error answer from Google."""

    def __init__(self, response: httpx.Response) -> None:
        self.status = response.status_code
        try:
            body = response.json()
            body = body[0] if isinstance(body, list) else body
            error = body["error"]
            self.message = str(error.get("message") or "")
        except (ValueError, LookupError, TypeError, AttributeError):
            self.message = response.reason_phrase
        self.bad_key = self.status == 401 or "API_KEY_INVALID" in response.text or "API key not valid" in self.message
        super().__init__(f"{self.status}: {self.message}")

    def explain(self, model: str) -> str:
        name, message = GEMINI_MODELS[model][0].split(" (")[0], self.message[:300]
        if self.bad_key:
            return "Google rejected your Gemini API key. Check it in Settings."
        if self.status == 402:
            return f"Your Google project needs billing or more credit to use {name}. {message}"
        if self.status == 403:
            return f"This key isn't allowed to use {name}. {message}"
        if self.status == 404:
            return f"This key can't use {name}. Pick another model in Settings."
        if self.status == 429:
            return f"You've reached your Gemini key's limit. Wait a little, then try again. {message}"
        if self.status >= 500:
            return "Gemini is having trouble right now. Try again in a minute."
        return f"Gemini returned an error ({self.status}): {message}"


def _headers(key: str) -> dict[str, str]:
    return {"x-goog-api-key": key, "Api-Revision": "2026-05-20"}


def check_key(key: str, model: str, url: str = URL) -> str:
    """Empty when the key works. Looking up a model is free. Slow: call from a worker thread."""
    try:
        response = httpx.get(f"{url}/models/{model}", headers=_headers(key), timeout=15.0)
    except (UnicodeEncodeError, httpx.InvalidURL, httpx.LocalProtocolError):
        return "That doesn't look like a key. Check that you copied only the key."
    except httpx.HTTPError:
        return "Can't reach Google. Check your internet connection."
    return "" if response.is_success else GeminiError(response).explain(model)


class GeminiBrain(Brain):
    max_images = 40  # the whole history is uploaded each time, so keep it smaller

    def __init__(self, settings, desktop, ui, url: str = URL, key: str = "") -> None:
        self._url, self._fixed_key = url, key
        self._http = httpx.Client(timeout=httpx.Timeout(120.0, connect=15.0))
        super().__init__(settings, desktop, ui)

    def _new_conversation(self) -> None:
        super()._new_conversation()
        self._model = self.settings.gemini_model
        self.steps: list[dict] = []

    def _after_stop(self) -> None:
        # Gemini expects an answer to every request. The text transcript carries over instead.
        self._new_conversation()

    def close(self) -> None:
        self._http.close()

    def _image_count(self) -> int:
        return sum(
            part.get("type") == "image"
            for step in self.steps if step["type"] in ("user_input", "function_result")
            for part in step.get("content") or step.get("result") or []
        )

    def _say(self, text: str, look: bool = True) -> None:
        content = [{"type": "text", "text": text}]
        if look:
            content.append(_picture(self.desktop.screenshot()))
        self.steps.append({"type": "user_input", "content": content})
        self._started = True

    # --- one task --------------------------------------------------------------------

    def _work(self, text: str) -> None:
        self._say(self._opening(text))
        while True:
            self._count_step()
            answer = self._ask()
            steps = answer.get("steps") or []
            self.steps.extend(steps)  # sent back exactly as they came, thoughts included
            requests = [step for step in steps if step.get("type") == "function_call"]
            said = "\n".join(
                part["text"].strip()
                for step in steps if step.get("type") == "model_output"
                for part in step.get("content") or [] if part.get("type") == "text" and part.get("text", "").strip()
            )
            if said:
                self.ui.reply_start()
                self.ui.reply_text(said)

            if not requests:
                if not said:
                    log.error("Empty answer from Gemini, status %s", answer.get("status"))
                    raise BrainError("Gemini gave no answer. Try asking a different way.")
                follow_up = self._take_queued()
                if not follow_up:
                    self._finished(said)
                    return
                self._transcript.append(f"Jarvis: {said}")
                self._say(follow_up)
                continue

            if said:
                self._actions.append(f"said: {said}")
            self._approved: set[str] = set()  # calls Google asked about and the person allowed
            self._refusal = ""
            outcomes, stopped = self._execute([self._call(step) for step in requests])
            if stopped:
                raise Stopped
            if self._refusal:  # Google requires the task to end here
                self._new_conversation()
                self.ui.reply_start()
                self.ui.reply_text(self._refusal)
                self._finished(self._refusal)
                return
            self.steps.extend(self._result(step, outcome) for step, outcome in zip(requests, outcomes))
            follow_up = self._take_queued()
            if follow_up:
                self._say(follow_up, look=False)
            if self._image_count() > self.max_images:
                self._new_conversation()
                self._say(self._progress())

    def _result(self, step: dict, outcome: Outcome) -> dict:
        words = "\n".join(part for part in outcome.parts if isinstance(part, str)) or "OK"
        report: dict = {"error" if outcome.error else "output": words}
        if step["id"] in self._approved:
            report["safety_acknowledgement"] = True
        pictures = [_picture(part.data) for part in outcome.parts if isinstance(part, Image)]
        return {"type": "function_result", "name": step["name"], "call_id": step["id"],
                "result": [{"type": "text", "text": json.dumps(report)}, *pictures]}

    # --- from Gemini's actions to Jarvis's ------------------------------------------------

    def _call(self, step: dict) -> Call:
        name, args = str(step.get("name")), step.get("arguments")
        args = dict(args) if isinstance(args, dict) else {}
        note = str(args.pop("intent", "") or "")
        decision = args.pop("safety_decision", None)
        try:
            name, args = self._translate(name, args)
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            problem = ActionError(f"{name} has a missing or wrong argument: {err}")

            def explain() -> None:
                raise problem

            return Call(name, {}, note, explain)
        check = (lambda: self._ask_for_google(step["id"], decision)) if decision else None
        return Call(name, args, note, check)

    def _translate(self, name: str, args: dict) -> tuple[str, dict]:
        width, height = self.desktop.shot_size()

        def point(x: str = "x", y: str = "y") -> list[int]:
            across, down = float(args[x]) / 1000, float(args[y]) / 1000
            return [min(width - 1, round(across * width)), min(height - 1, round(down * height))]

        if name in CLICKS:
            return CLICKS[name], {"coordinate": point()}
        if name == "type":
            return "type", {"text": str(args["text"]) + ("\n" if args.get("press_enter") else "")}
        if name == "press_key":
            return "key", {"text": _key(args["key"])}
        if name == "hotkey":
            keys = args["keys"]
            return "key", {"text": "+".join(_key(k) for k in (keys.split("+") if isinstance(keys, str) else keys))}
        if name == "drag_and_drop":
            return "left_click_drag", {"start_coordinate": point("start_x", "start_y"), "coordinate": point("end_x", "end_y")}
        if name == "scroll":
            direction = str(args["direction"]).lower()
            length = height if direction in ("up", "down") else width
            pixels = float(args.get("magnitude_in_pixels") or 300) / 1000 * length
            return "scroll", {"coordinate": point(), "scroll_direction": direction,
                              "scroll_amount": min(50, max(1, round(pixels / 100)))}
        if name == "wait":
            return "wait", {"duration": min(30.0, float(args.get("seconds") or 1))}
        if name == "take_screenshot":
            return "screenshot", {}
        if name == "zoom":
            x0, y0, x1, y1 = (min(1.0, max(0.0, float(v) / 1000)) for v in args["region"])
            return "zoom", {"region": [x0 * width, y0 * height, x1 * width, y1 * height]}
        if name == "show_on_screen":
            scale = {"x": width / 1000, "x2": width / 1000, "radius": width / 1000, "y": height / 1000, "y2": height / 1000}
            return name, {"marks": [{k: float(v) * scale[k] if k in scale and v is not None else v for k, v in mark.items()}
                                    for mark in args["marks"]]}
        return name, args

    def _ask_for_google(self, call_id: str, decision: dict) -> None:
        """Gemini's own safety check wants the person to decide, or has blocked the step."""
        decision = decision if isinstance(decision, dict) else {}
        reason = str(decision.get("explanation") or "Gemini marked this step as sensitive.")
        if decision.get("decision") == "blocked":
            self._refusal = f"Gemini's safety check blocked this step, so I stopped. {reason}"
            raise ActionError("blocked")
        if not self._confirm("Allow this step?", reason, may_auto_continue=False).approved:
            self._refusal = "Understood. I stopped there and left that step undone."
            raise ActionError("declined")
        self.desktop._return_focus()
        self._approved.add(call_id)

    # --- talking to Gemini -------------------------------------------------------------------

    def _request(self) -> dict:
        return {
            "model": self._model,
            "system_instruction": self._system,
            "input": self.steps,
            "tools": TOOLS,
            "generation_config": {"thinking_level": self._effort},
            "store": False,
        }

    def _ask(self) -> dict:
        key = self._fixed_key or get_api_key("gemini")
        if not key:
            raise ActionError("Add your Gemini API key in Settings to get started.")
        self.ui.status("Thinking")
        body = json.dumps(self._request()).encode()
        for pause in (*RETRY_AFTER, None):
            response = self._send(key, body)
            if response.is_success:
                break
            if response.status_code < 500 or pause is None:
                raise GeminiError(response)
            self.desktop.sleep(pause)
        answer = response.json()
        self._add_cost(answer.get("usage") or {})
        if answer.get("status") == "failed":
            raise BrainError(f"Gemini couldn't finish this. {answer.get('error') or ''}".strip())
        return answer

    def _send(self, key: str, body: bytes) -> httpx.Response:
        """Post in another thread, so Stop takes effect at once. An abandoned answer is ignored."""
        inbox: queue.Queue = queue.Queue()

        def post() -> None:
            try:
                headers = {**_headers(key), "Content-Type": "application/json"}
                inbox.put(self._http.post(f"{self._url}/interactions", content=body, headers=headers))
            except Exception as err:  # raised again in the task's own thread
                inbox.put(err)

        threading.Thread(target=post, daemon=True).start()
        while True:
            if self.desktop.cancel.is_set():
                raise Stopped
            try:
                item = inbox.get(timeout=0.05)
            except queue.Empty:
                continue
            if isinstance(item, Exception):
                raise item
            return item

    def _add_cost(self, usage: dict) -> None:
        def count(name: str) -> int:
            return usage.get(f"total_{name}_tokens") or 0

        _, price_in, price_out, price_cached = GEMINI_MODELS[self._model]
        cached = count("cached")
        self._spent((
            max(0, count("input") - cached) * price_in + cached * price_cached
            + (count("output") + count("thought")) * price_out
        ) / 1_000_000, "Estimated Gemini API cost since Jarvis started. Google doesn't charge for free tier use.")

    def _explain(self, err: Exception) -> str | None:
        if isinstance(err, GeminiError):
            log.error("Gemini error %s", err)
            return err.explain(self._model)
        if isinstance(err, httpx.TimeoutException):
            return "Gemini took too long to answer. Try again."
        if isinstance(err, httpx.HTTPError):
            return "Can't reach Google. Check your internet connection."
        return None


def _picture(data: str) -> dict:
    return {"type": "image", "data": data, "mime_type": "image/jpeg"}


def _key(name) -> str:
    return "space" if str(name) == " " else str(name).strip()
