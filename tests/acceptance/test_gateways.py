"""Gateway lanes (G1-G6) against a local 127.0.0.1 stub. No real calls."""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.acceptance import Crew, requires_cli, requires_store

KEY_ENV = "CHOIR_ACCEPT_GW_KEY"
KEY = "sk-test-SYNTHETIC-" + "0123456789abcdef" * 2   # synthetic, never real
MODEL = "vendor/synthetic-model-7"


class Stub:
    """Scripted chat-completions endpoint that records what it receives."""

    def __init__(self):
        self.requests = []
        self.script = []   # list of (status, headers, body_dict)
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                stub.requests.append({"path": self.path, "headers": dict(self.headers),
                                      "json": json.loads(raw or b"{}")})
                status, headers, body = (stub.script.pop(0) if stub.script
                                         else (200, {}, stub.ok("stub says hi")))
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def ok(text):
        return {"id": "cmpl-1", "object": "chat.completion", "model": MODEL + "-reported",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": text}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@requires_cli
@requires_store
class GatewayLane(Crew):

    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.agents = {"lead": {"provider": "offline"},
                       "scout": {"provider": "gateway", "model": MODEL,
                                 "api_key_env": KEY_ENV, "base_url": self.stub.url}}
        super().setUp()

    def run_once(self, with_key=True):
        env = {KEY_ENV: KEY} if with_key else {}
        return self.cli("run", "--once", env=env)

    def everything_visible(self):
        """Concatenate every place a secret could leak to."""
        parts = []
        for c in (("status",), ("status", "--json"), ("providers",), ("providers", "--json"),
                  ("inbox", "--all"), ("capabilities",)):
            r = self.cli(*c, env={KEY_ENV: KEY})
            parts.append(r.stdout + r.stderr)
        for m in self.rows("message"):
            for c in ("read", "thread"):
                r = self.cli(c, m["id"], env={KEY_ENV: KEY})
                parts.append(r.stdout + r.stderr)
        board = self.tmp / "board.html"
        self.cli("board", "--html", str(board), env={KEY_ENV: KEY})
        if board.exists():
            parts.append(board.read_text())
        parts.append((self.home / "choir.db").read_bytes().decode("latin-1"))
        for p in self.home.rglob("*"):
            if p.is_file() and p.suffix != ".db":
                parts.append(p.read_bytes().decode("latin-1"))
        for r in self.stub.requests:
            parts.append(json.dumps(r["json"]))   # the prompt body sent upstream
        return "\n".join(parts)

    def assertNoSecret(self, extra=""):
        blob = self.everything_visible() + extra
        self.assertNotIn(KEY, blob)
        self.assertNotIn(KEY[:24], blob)
        self.assertNotIn(KEY[-20:], blob)

    def test_ok_passthrough_auth_usage(self):
        b = self.send("scout", "scout the far field")
        r = self.run_once()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.stub.requests), 1)
        req = self.stub.requests[0]
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(req["headers"].get("Authorization"), f"Bearer {KEY}")
        self.assertEqual(req["json"]["model"], MODEL, "model not passed through verbatim")
        results = [m for m in self.rows("message", "parent=?", (b,)) if m["kind"] == "result"]
        self.assertEqual(len(results), 1)
        self.assertIn("stub says hi", results[0]["body"])
        self.assertEqual(results[0]["sender"], "scout")
        self.assertEqual(results[0]["recipient"], "you")
        self.assertEqual(results[0]["thread"], self.message(b)["thread"])
        self.assertIn("scout the far field", json.dumps(req["json"]), "brief not in prompt")
        self.assertEqual(self.delivery(b)["state"], "done")
        t = self.turns("scout")[-1]
        self.assertEqual(t["state"], "ok")
        self.assertEqual(t["model"], MODEL + "-reported", "model not recorded as reported")
        usage = json.loads(t["usage"]) if isinstance(t["usage"], str) else t["usage"]
        self.assertEqual(sorted(v for v in usage.values() if isinstance(v, int)
                                and not isinstance(v, bool))[:2], [3, 11],
                         f"reported token counts lost: {usage}")
        self.assertNoSecret(r.stdout + r.stderr)

    def test_labelled_metered_remote(self):
        out = (self.cli("status").stdout + self.cli("providers").stdout).lower()
        self.assertIn("metered", out)
        self.assertIn("remote", out)
        self.assertIn("subscription", out)

    def test_rate_limit_is_quota_notice_no_retry_no_fallback(self):
        self.stub.script.append((429, {"Retry-After": "120"},
                                 {"error": {"message": f"slow down {KEY}"}}))
        b = self.send("scout", "busy road")
        self.run_once()
        self.run_once()
        self.assertEqual(len(self.stub.requests), 1, "silent retry after 429")
        f = self.failures("scout")
        self.assertEqual([x["kind"] for x in f], ["quota"])
        self.assertIsNotNone(f[0]["reset_at"], "Retry-After not turned into reset_at")
        self.assertIsNotNone(f[0]["reset_at"])
        self.assertTrue(any("quota" in m["body"].lower()
                            for m in self.messages_to("you", "notice")))
        self.assertEqual(self.delivery(b)["state"], "unread")
        self.assertEqual(self.turns("lead"), [], "gateway failure rerouted")
        self.assertEqual(self.messages_to("lead"), [])
        self.assertNoSecret()

    def test_401_alone_redacted(self):
        self.stub.script.append((401, {}, {"error": {"message": f"invalid key {KEY}"}}))
        self.send("scout", "knock knock")
        r = self.run_once()
        self.assertEqual(len(self.stub.requests), 1)
        self.assertEqual([x["kind"] for x in self.failures("scout")], ["auth"])
        self.assertNoSecret(r.stdout + r.stderr)

    def test_failing_subscription_agent_never_hits_gateway(self):
        # claude/codex binaries are absent from PATH, so these lanes fail.
        self.write_crew({**self.agents, "sub": {"provider": "claude"},
                         "sub2": {"provider": "codex"}})
        b1 = self.send("sub", "please build the porch")
        b2 = self.send("sub2", "please paint the sign")
        r = self.run_once()
        self.run_once()
        self.assertEqual(self.stub.requests, [], "subscription failure fell back to gateway")
        self.assertEqual(self.turns("scout"), [], "work rerouted to gateway agent")
        self.assertEqual(self.messages_to("scout"), [])
        for b in (b1, b2):
            self.assertNotEqual(self.delivery(b)["state"], "done")
        self.assertTrue(self.failures("sub") and self.failures("sub2"),
                        f"no failure recorded: {r.stdout}{r.stderr}")
        self.assertNoSecret(r.stdout + r.stderr)

    def test_error_kinds_redacted(self):
        cases = [(401, "auth"), (403, "auth"), (404, "unsupported"), (500, "crash")]
        for status, kind in cases:
            with self.subTest(status=status):
                self.stub.script.append((status, {}, {"error": {
                    "message": f"bad key Bearer {KEY} for {MODEL}"}}))
                self.send("scout", f"try {status}")
                self.run_once()
                self.assertEqual(self.failures("scout")[-1]["kind"], kind)
                self.cli("resume", "scout")
        self.assertNoSecret()

    def test_missing_env_fails_before_network(self):
        self.send("scout", "no key set")
        self.run_once(with_key=False)
        self.assertEqual(self.stub.requests, [])
        self.assertIn(self.failures("scout")[-1]["kind"], ("auth", "unsupported"))

    def test_literal_key_in_crew_refused(self):
        self.write_crew({"lead": {"provider": "offline"},
                         "scout": {"provider": "gateway", "model": MODEL,
                                   "api_key": KEY, "base_url": self.stub.url}})
        r = self.cli("run", "--once")
        try:
            self.send("scout", "literal key")
        except AssertionError:
            pass   # refusing to load the crew at all is acceptable
        r2 = self.cli("run", "--once")
        self.assertEqual(self.stub.requests, [], "literal api_key was used")
        self.assertIn("api_key", (r.stdout + r.stderr + r2.stdout + r2.stderr
                                  + json.dumps(self.failures())).lower())

    def test_missing_model_fails_before_network(self):
        self.write_crew({"scout": {"provider": "gateway", "api_key_env": KEY_ENV,
                                   "base_url": self.stub.url}})
        try:
            self.send("scout", "no model")
        except AssertionError:
            return
        self.run_once()
        self.assertEqual(self.stub.requests, [])


if __name__ == "__main__":
    unittest.main()
