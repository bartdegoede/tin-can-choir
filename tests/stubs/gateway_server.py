"""A local OpenAI-compatible chat-completions endpoint for tests.

Binds 127.0.0.1 on an ephemeral port. It records every request it receives
and answers from a script of (status, headers, body) tuples, or with a plain
success when the script is empty. Nothing here talks to a real gateway.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def completion(text: str, model: str, usage: dict | None = None) -> dict:
    body = {"id": "gen-synthetic-1", "object": "chat.completion", "model": model,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": text}}]}
    if usage is not None:
        body["usage"] = usage
    return body


class GatewayStub:
    def __init__(self):
        self.requests: list[dict] = []
        self.script: list[tuple] = []   # (status, headers, body_dict, delay_s)
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                # Recorded too, so a redirect that turned POST into GET is visible.
                stub.requests.append({"path": self.path, "headers": dict(self.headers),
                                      "method": "GET", "json": None})
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stub.requests.append({"path": self.path, "headers": dict(self.headers),
                                      "method": "POST", "json": json.loads(raw or b"{}")})
                if stub.script:
                    status, headers, body, delay = (tuple(stub.script.pop(0)) + (0,))[:4]
                else:
                    status, headers, body, delay = 200, {}, completion(
                        "ack", "stub/served-model",
                        {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}), 0
                if delay:
                    time.sleep(delay)
                data = json.dumps(body).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass   # the client gave up (timeout tests)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self._closed = False
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    def reply(self, status: int, body: dict, headers: dict | None = None, delay: float = 0):
        self.script.append((status, headers or {}, body, delay))

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.server.shutdown()
        self.server.server_close()
