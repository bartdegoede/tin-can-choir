"""`choir board --serve` shows current state and changes nothing."""
import base64
import hashlib
import http.client
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from choir.board import render_html, snapshot
from choir.cli import main
from choir.crew import AgentConfig, init_home

ROOT = Path(__file__).resolve().parent.parent


class LivePageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.crew = init_home(Path(tmp.name) / ".choir", [AgentConfig("lead", "offline")])
        self.store = self.crew.store()

    def page(self, **kw):
        return render_html(snapshot(self.crew, self.store), generated_at="now", **kw)

    def test_live_page_says_so_and_static_page_has_no_script(self):
        live = self.page(live=True)
        self.assertEqual(live.count("<script>"), 1)
        self.assertIn("Live · now", live)
        self.assertNotIn("Static snapshot", live)
        static = self.page()
        self.assertNotIn("<script", static)
        self.assertIn("Snapshot · now", static)
        self.assertIn("Static snapshot", static)

    def test_expandable_rows_have_stable_keys(self):
        self.store.send("you", "lead", "go")
        turn = self.store.claim_wake("lead")
        failure = self.store.fail_turn(turn.id, "crash", "stopped")
        page = self.page(live=True)
        for key in ("lead", turn.id, failure.id):
            self.assertIn(f'data-key="{key}"', page)


class ServerTests(unittest.TestCase):
    def serve(self, render=lambda: "<!doctype html><p>board</p>", **kw):
        from choir.board_server import BoardServer
        self.errors = []
        server = BoardServer(render, port=0, on_error=self.errors.append, **kw)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        return server

    def request(self, path="/", method="GET", host="localhost"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.putrequest(method, path, skip_host=True)
        if host is not None:
            conn.putheader("Host", host)
        conn.endheaders()
        response = conn.getresponse()
        return response, response.read().decode()

    def test_listens_only_on_this_computer(self):
        self.assertEqual(self.serve().server_address[0], "127.0.0.1")

    def test_each_request_renders_again(self):
        pages = iter(["first", "second"])
        self.serve(lambda: next(pages))
        self.assertEqual([self.request()[1], self.request()[1]], ["first", "second"])

    def test_head_sends_headers_without_a_body(self):
        self.serve()
        response, body = self.request(method="HEAD")
        self.assertEqual((response.status, body), (200, ""))

    def test_only_the_board_is_served(self):
        self.serve()
        self.assertEqual(self.request("/?x=1")[0].status, 200)
        for path in ("/choir.db", "/../crew.toml"):
            self.assertEqual(self.request(path)[0].status, 404, path)
        self.assertEqual(self.request(method="POST")[0].status, 501)

    def test_other_host_names_are_refused_before_reading_state(self):
        renders = []
        self.serve(lambda: renders.append(1) or "page", allow_hosts=["Mini.example.ts.net"])
        for host in ("localhost", "LOCALHOST:80", "127.0.0.1:8765", "mini.example.ts.net"):
            self.assertEqual(self.request(host=host)[0].status, 200, host)
        renders.clear()
        for host in ("evil.example", "localhost.evil.example", "ts.net", "[::1", "", None):
            response, body = self.request(host=host)
            self.assertEqual(response.status, 403, host)
            self.assertNotIn("page", body)
        self.assertEqual(renders, [])

    def test_headers_block_caching_framing_and_other_scripts(self):
        from choir.board_server import LIVE_SCRIPT
        self.serve()
        headers = self.request()[0].headers
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
        digest = base64.b64encode(hashlib.sha256(LIVE_SCRIPT.encode()).digest()).decode()
        policy = headers["Content-Security-Policy"]
        for rule in ("default-src 'none'", "frame-ancestors 'none'", "connect-src 'self'",
                     f"script-src 'sha256-{digest}'"):
            self.assertIn(rule, policy)

    def test_a_failed_read_is_reported_and_the_server_keeps_running(self):
        results = iter([ValueError("private detail"), "recovered"])

        def render():
            value = next(results)
            if isinstance(value, Exception):
                raise value
            return value

        self.serve(render)
        response, body = self.request()
        self.assertEqual(response.status, 500)
        self.assertNotIn("private detail", body)
        self.assertIn("private detail", str(self.errors))
        self.assertEqual(self.request()[1], "recovered")


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / ".choir"
        self.crew = init_home(self.home, [AgentConfig("lead", "offline")])

    def fails(self, *args):
        err = io.StringIO()
        with redirect_stderr(err):
            try:
                code = main(["--home", str(self.home), "board", *args])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, 2)
        return err.getvalue()

    def test_command_serves_changes_without_a_restart(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        proc = subprocess.Popen([sys.executable, "-m", "choir", "--home", str(self.home),
                                 "board", "--serve", "0"], stdout=subprocess.PIPE, text=True, env=env)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", proc.stdout.readline())[1])

        def page():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(conn.close)
            conn.request("GET", "/")
            return conn.getresponse().read().decode()

        self.assertIn("Queued messages</dt><dd>0", page())
        store = self.crew.store()
        store.send("you", "lead", "private task")
        before = store.counts()
        after = page()
        self.assertIn("Queued messages</dt><dd>1", after)
        self.assertNotIn("private task", after)
        self.assertEqual(store.counts(), before)

    def test_option_mistakes_are_explained(self):
        self.assertIn("not allowed with", self.fails("--serve", "--html", "x.html"))
        self.assertIn("--serve", self.fails("--allow-host", "mini.example.ts.net"))
        self.assertIn("host name", self.fails("--serve", "0", "--allow-host", "https://mini.example/"))
        self.assertIn("port", self.fails("--serve", "70000"))

    def test_a_port_in_use_is_explained(self):
        import socket
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            self.assertIn(f"port {port}", self.fails("--serve", str(port)))


if __name__ == "__main__":
    unittest.main()
