"""A stand-in for the Claude Code program: same input and output lines, scripted answers, real tool calls.

Run as: python fake_claude_code.py <script.json> <record file> [Claude Code's options]
Each turn in the script is a list of steps:
  {"text": ...}  {"tool": name, "args": {...}}  {"sleep": s}  {"error": ..., "result": ...}
  {"limits": {...}}  {"exit": true}
"""

import json
import os
import queue
import sys
import threading
import time
import urllib.request

script, record, options = sys.argv[1], sys.argv[2], sys.argv[3:]
turns = json.load(open(script, encoding="utf-8"))
inbox: queue.Queue = queue.Queue()
interrupted = threading.Event()
write_lock = threading.Lock()
interrupts: list[str] = []


def emit(**event) -> None:
    with write_lock:
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()


def note(**entry) -> None:
    with write_lock, open(record, "a", encoding="utf-8") as file:
        file.write(json.dumps(entry) + "\n")


def lifecycle(message: dict, state: str) -> None:
    emit(type="command_lifecycle", command_uuid=message.get("uuid"), state=state)


def read_input() -> None:
    for line in sys.stdin:
        message = json.loads(line)
        if message["type"] == "control_request":
            interrupts.append(message["request_id"])
            interrupted.set()
            continue
        note(user=message["message"]["content"][0]["text"], blocks=[b["type"] for b in message["message"]["content"]])
        lifecycle(message, "queued")
        inbox.put(message)
    os._exit(0)  # Jarvis closed the pipe


config = json.loads(options[options.index("--mcp-config") + 1])["mcpServers"]["jarvis"]
token = config["headers"]["Authorization"].replace("${JARVIS_TOOL_TOKEN}", os.environ["JARVIS_TOOL_TOKEN"])


def rpc(method: str, params: dict, authorization: str = token) -> tuple[int, dict]:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(config["url"], body, {"Authorization": authorization, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as err:
        return err.code, {}


def run_step(step: dict) -> str | None:
    """Returns the final text of a step that says something."""
    if "sleep" in step:
        interrupted.wait(step["sleep"])
    elif "limits" in step:
        emit(type="rate_limit_event", rate_limit_info=step["limits"])
    elif "exit" in step:
        sys.stderr.write("scripted crash\n")
        sys.stderr.flush()
        os._exit(3)
    elif "tool" in step:
        done: queue.Queue = queue.Queue()
        call = {"name": step["tool"], "arguments": step.get("args", {})}
        threading.Thread(target=lambda: done.put(rpc("tools/call", call)[1]["result"]), daemon=True).start()
        while not interrupted.is_set():
            try:
                note(result=done.get(timeout=0.02))
                break
            except queue.Empty:
                pass
    elif "text" in step:
        emit(type="stream_event", event={"type": "message_start", "message": {}})
        for word in step["text"].split(" "):
            delta = {"type": "text_delta", "text": word + " "}
            emit(type="stream_event", event={"type": "content_block_delta", "index": 0, "delta": delta})
        emit(type="assistant", message={"content": [{"type": "text", "text": step["text"]}]})
        return step["text"]
    return None


note(options=options, environment=sorted(k for k in os.environ if k.startswith(("ANTHROPIC", "CLAUDE"))),
     tools=[t["name"] for t in rpc("tools/list", {})[1]["result"]["tools"]],
     without_token=rpc("tools/list", {}, "Bearer wrong")[0])
threading.Thread(target=read_input, daemon=True).start()
emit(type="system", subtype="init")
while True:
    message = inbox.get()
    active = [message]
    lifecycle(message, "started")
    said = ""
    failure = None
    for step in turns.pop(0) if turns else [{"text": "(no more turns)"}]:
        if interrupted.is_set():
            break
        if "error" in step:
            failure = step
            emit(type="assistant", error=step["error"], message={"content": [{"type": "text", "text": step["result"]}]})
            break
        said = run_step(step) or said
        while "tool" in step and not inbox.empty():  # messages sent during a tool call join this turn
            active.append(inbox.get())
            lifecycle(active[-1], "started")
    if interrupted.is_set():
        for request_id in interrupts:
            emit(type="control_response", response={"subtype": "success", "request_id": request_id})
        interrupts.clear()
        interrupted.clear()
        said = ""
        note(interrupted=True)
    for extra in active[1:]:
        lifecycle(extra, "completed")
    if failure:
        emit(type="result", subtype="success", is_error=True, result=failure["result"], stop_reason="stop_sequence")
    else:
        emit(type="result", subtype="success", is_error=False, result=said, stop_reason="end_turn")
    lifecycle(active[0], "completed")
