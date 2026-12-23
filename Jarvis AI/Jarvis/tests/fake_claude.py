"""A local stand-in for the Claude API: streams scripted replies and checks each request."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def text(value: str) -> dict:
    return {"type": "text", "text": value}


def note(value: str) -> dict:
    return {"type": "thinking", "thinking": value, "signature": "sig"}


def computer(name: str, /, **args) -> dict:
    return {"type": "tool_use", "name": name, "toolset_name": "computer", "input": args}


def tool(name: str, /, **args) -> dict:
    return {"type": "tool_use", "name": name, "input": args}


def check_history(messages: list[dict]) -> None:
    """The rules the real API enforces on tool calls and results."""
    assert messages[0]["role"] == "user"
    for i, message in enumerate(messages):
        calls = [b for b in message["content"] if b["type"] == "tool_use"]
        if not calls:
            continue
        assert i + 1 < len(messages), "tool calls without results"
        answer = messages[i + 1]
        assert answer["role"] == "user"
        results = [b for b in answer["content"] if b["type"] == "tool_result"]
        assert answer["content"][: len(results)] == results, "results must come first"
        assert [r["tool_use_id"] for r in results] == [c["id"] for c in calls]
        for call, result in zip(calls, results):
            assert result.get("toolset_name") == call.get("toolset_name")
            assert result["content"], "empty result"


class FakeClaude:
    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.problems: list[str] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                fake.headers.append(dict(self.headers))
                try:
                    check_history(body["messages"])
                except AssertionError as err:
                    fake.problems.append(str(err))
                reply = fake.replies.pop(0) if fake.replies else [text("(no more replies)")]
                if isinstance(reply, int):
                    error = {"type": "error", "error": {"type": "invalid_request_error", "message": "scripted error"}}
                    self._send(reply, "application/json", json.dumps(error).encode())
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    for event in fake.events(reply):
                        if isinstance(event, float):
                            time.sleep(event)
                            continue
                        self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                        self.wfile.flush()
                except OSError:
                    pass  # the client hung up, as it does on Stop

            def _send(self, status, kind, data):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def events(self, reply):
        """`reply` is a list of blocks; a float is a delay; a trailing str sets stop_reason."""
        number = len(self.requests)
        blocks = [b for b in reply if not isinstance(b, str)]
        stop = next((b for b in reply if isinstance(b, str)), None)
        if stop is None:
            has_calls = any(isinstance(b, dict) and b["type"] == "tool_use" for b in blocks)
            stop = "tool_use" if has_calls else "end_turn"
        usage = {"input_tokens": 1000, "output_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        yield {"type": "message_start", "message": {
            "id": f"msg_{number}", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
            "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}
        index = 0
        for block in blocks:
            if isinstance(block, float):
                yield block
                continue
            block = dict(block)
            if block["type"] == "tool_use":
                block["id"] = f"toolu_{number}_{index}"
                start = {**block, "input": {}}
                deltas = [{"type": "input_json_delta", "partial_json": json.dumps(block["input"])}]
            elif block["type"] == "text":
                start = {"type": "text", "text": ""}
                deltas = [{"type": "text_delta", "text": word + " "} for word in block["text"].split(" ")]
            else:
                start = {"type": "thinking", "thinking": "", "signature": ""}
                deltas = [{"type": "thinking_delta", "thinking": block["thinking"]},
                          {"type": "signature_delta", "signature": block["signature"]}]
            yield {"type": "content_block_start", "index": index, "content_block": start}
            for delta in deltas:
                yield {"type": "content_block_delta", "index": index, "delta": delta}
            yield {"type": "content_block_stop", "index": index}
            index += 1
        yield {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
               "usage": {"output_tokens": 100}}
        yield {"type": "message_stop"}
