"""`choir board --serve`: the HTML board, rendered again for each request.

Read-only, one page, loopback only. Loopback alone does not keep other websites
out: a page open in the same browser can point its own host name at 127.0.0.1.
Requests naming a host the user did not allow are refused before any state is
read. To reach the board from another device, put an authenticated proxy in
front of it and allow the name it uses.
"""
from __future__ import annotations

import base64
import hashlib
import re
import socketserver
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

from .board import LIVE_SCRIPT

_LOOPBACK = "127.0.0.1"
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(LIVE_SCRIPT.encode()).digest()).decode()
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; connect-src 'self'; "
        f"script-src 'sha256-{_SCRIPT_HASH}'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def host_name(value: str) -> str:
    """A bare host name, lowercased. Raises ValueError for a URL or a port."""
    if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?", value):
        raise ValueError(f"{value!r} is not a host name. Leave out https://, the port and any path")
    return value.lower()


class _Handler(BaseHTTPRequestHandler):
    timeout = 30

    def do_GET(self):
        if not self._host_allowed():
            return self._send(403, "This board does not answer to that host name. "
                                   "Start it with --allow-host NAME to allow one.\n")
        if urlsplit(self.path).path != "/":
            return self._send(404, "Not found.\n")
        try:
            page = self.server.render()
        except Exception as exc:  # keep serving: the next read may work
            self.server.on_error(exc)
            return self._send(500, "The board could not be read. See the terminal running it.\n")
        self._send(200, page, "text/html")

    do_HEAD = do_GET

    def _host_allowed(self) -> bool:
        try:
            host = urlsplit("//" + self.headers.get("Host", "")).hostname
        except ValueError:
            return False
        return host in self.server.allowed_hosts

    def _send(self, status: int, text: str, kind: str = "text/plain"):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in _HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, format, *args):
        """An open page asks every few seconds; do not log each request."""


class BoardServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, render, *, port: int, allow_hosts=(), on_error=print):
        self.render = render
        self.on_error = on_error
        self.allowed_hosts = {_LOOPBACK, "localhost", *map(host_name, allow_hosts)}
        super().__init__((_LOOPBACK, port), _Handler)

    def handle_error(self, request, client_address):
        """A browser that closed the connection early is not worth a traceback."""
