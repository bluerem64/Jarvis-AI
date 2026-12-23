"""A local stand-in for Google's Interactions API: scripted answers, and a check of each request."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "test-key"


def say(value: str) -> dict:
    return {"type": "model_output", "content": [{"type": "text", "text": value}]}


def do(name: str, /, **args) -> dict:
    return {"type": "function_call", "name": name, "arguments": args}


def check_request(body: dict) -> None:
    """The rules from Google's documentation for conversations that it doesn't store."""
    assert body["store"] is False and "previous_interaction_id" not in body
    assert body["system_instruction"] and body["generation_config"]["thinking_level"] in ("low", "medium", "high")
    assert body["tools"][0]["type"] == "computer_use" and "additionalProperties" not in json.dumps(body["tools"])
    steps = body["input"]
    assert steps[0]["type"] == "user_input"
    waiting: list[tuple[str, str]] = []
    after_call = False
    for step in steps:
        kind = step["type"]
        if kind == "function_call":
            waiting.append((step["id"], step["name"]))
            after_call = True
        elif kind == "function_result":
            assert waiting and (step["call_id"], step["name"]) == waiting.pop(0), "results must match the calls"
            assert step["result"] and isinstance(json.loads(step["result"][0]["text"]), dict)
        else:
            assert not waiting or not after_call, "calls without results"
            after_call = False
            if kind == "thought":
                assert step["signature"], "thoughts must come back unchanged"
    assert not waiting, "calls without results"


class FakeGemini:
    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.problems: list[str] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def do_GET(self):  # looking up a model, as "Test key" does
                if self._key_ok():
                    known = "gemini-helium" in self.path
                    self._send(200 if known else 404, {} if known else _error(404, "no such model"))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if not self._key_ok():
                    return
                fake.requests.append(body)
                try:
                    check_request(body)
                except (AssertionError, KeyError, ValueError) as err:
                    fake.problems.append(repr(err))
                reply = fake.replies.pop(0) if fake.replies else [say("(no more replies)")]
                if isinstance(reply, int):
                    return self._send(reply, _error(reply, "scripted error"))
                self._send(200, fake.answer(reply))

            def _key_ok(self) -> bool:
                if self.headers["x-goog-api-key"] == KEY and KEY not in self.path:
                    return True
                error = _error(400, "API key not valid. Please pass a valid API key.")
                error["error"]["details"] = [{"reason": "API_KEY_INVALID"}]
                self._send(400, [error])
                return False

            def _send(self, status, body):
                data = json.dumps(body).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the client hung up, as it does on Stop

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *_: None  # connections dropped on Stop
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, reply) -> dict:
        """`reply` is a list of steps; a float is a delay."""
        number = len(self.requests)
        steps = [{"type": "thought", "signature": f"sig{number}"}]
        for index, step in enumerate(reply):
            if isinstance(step, float):
                time.sleep(step)
            else:
                steps.append({**step, "id": f"call_{number}_{index}"} if step["type"] == "function_call" else step)
        calls = any(step["type"] == "function_call" for step in steps)
        usage = {"total_input_tokens": 1000, "total_cached_tokens": 400, "total_output_tokens": 60, "total_thought_tokens": 40}
        return {"id": f"v1_{number}", "status": "requires_action" if calls else "completed", "steps": steps, "usage": usage}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _error(code: int, message: str) -> dict:
    return {"error": {"code": code, "message": message}}
