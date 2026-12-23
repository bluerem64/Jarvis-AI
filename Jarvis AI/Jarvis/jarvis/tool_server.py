"""A tiny MCP server, so Claude Code can use Jarvis's tools.

It controls the PC, so it listens on this computer only and refuses any request
without the random token that Jarvis hands to the Claude Code it started.
"""

import json
import secrets
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .brain import Image, Outcome


class ToolServer:
    def __init__(self, tools: list[dict], call: Callable[[str, dict], Outcome]) -> None:
        self.token = secrets.token_urlsafe(32)
        listing = [{"name": t["name"], "description": t["description"], "inputSchema": t["schema"]} for t in tools]
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:  # no server-sent stream here; the protocol allows this answer
                self._send(405)

            do_DELETE = do_GET

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if not secrets.compare_digest(self.headers.get("Authorization") or "", f"Bearer {server.token}"):
                    return self._send(401)
                try:
                    request = json.loads(body)
                    method, params = request["method"], request.get("params") or {}
                except (ValueError, KeyError, TypeError, AttributeError):
                    return self._send(400)
                if "id" not in request:  # a notification
                    return self._send(202)
                if method == "initialize":
                    result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                              "capabilities": {"tools": {}}, "serverInfo": {"name": "jarvis", "version": "1"}}
                elif method == "tools/list":
                    result = {"tools": listing}
                elif method == "tools/call":
                    outcome = call(str(params.get("name")), params.get("arguments") or {})
                    result = {"content": [_content(part) for part in outcome.parts], "isError": outcome.error}
                elif method == "ping":
                    result = {}
                else:
                    error = {"code": -32601, "message": f"{method} is not supported"}
                    return self._send(200, {"jsonrpc": "2.0", "id": request["id"], "error": error})
                self._send(200, {"jsonrpc": "2.0", "id": request["id"], "result": result})

            def _send(self, status: int, body: dict | None = None) -> None:
                data = json.dumps(body).encode() if body is not None else b""
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    self.close_connection = True  # Claude Code hung up, as it does on Stop

        self._http = _QuietServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._http.server_port}/mcp"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, _request, _client_address) -> None:
        pass  # dropped connections; tool errors are reported by the tool itself


def _content(part: str | Image) -> dict:
    if isinstance(part, Image):
        return {"type": "image", "data": part.data, "mimeType": "image/jpeg"}
    return {"type": "text", "text": part}
