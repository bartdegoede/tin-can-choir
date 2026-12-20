"""Remote, metered gateway lanes (openrouter, vercel, gateway).

Every call goes to a local stub on 127.0.0.1. No real network, no charges.
The key below is synthetic.
"""

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "stubs"))

from gateway_server import GatewayStub, completion  # noqa: E402

from choir.providers import METERED_PROVIDERS, TurnRequest, get_provider  # noqa: E402
from choir.providers import base  # noqa: E402
from choir.providers.gateway import GatewayProvider  # noqa: E402

ENV = "CHOIR_TEST_GATEWAY_KEY"
KEY = "sk-or-v1-synthetic-" + "0123456789abcdef" * 2
SLASH_MODEL = "vendor/model-name:variant"
RAW_USAGE = {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14,
             "prompt_tokens_details": {"cached_tokens": 2}, "cost": 0.00012}


class GatewayCase(unittest.TestCase):
    def setUp(self):
        self.stub = GatewayStub()
        self.addCleanup(self.stub.close)
        self._env = os.environ.get(ENV)
        os.environ[ENV] = KEY
        self.addCleanup(self._restore)

    def _restore(self):
        if self._env is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = self._env

    def provider(self, name="gateway", **cfg):
        return get_provider(name, {"base_url": self.stub.url, "api_key_env": ENV, **cfg})

    def turn(self, p, model=SLASH_MODEL, effort=None, timeout_s=10, env=None, options=None):
        return p.run_turn(TurnRequest(agent="scout", prompt="Say ack.", workdir=".",
                                      model=model, effort=effort,
                                      env=env if env is not None else {"CHOIR_AGENT": "scout"},
                                      timeout_s=timeout_s, options=options or {}))

    def assertNoKey(self, *objs):
        for o in objs:
            for s in (repr(o), str(o), json.dumps(o, default=lambda x: vars(x))):
                self.assertNotIn(KEY, s)
                self.assertNotIn(KEY[8:30], s)


class Requests(GatewayCase):
    def test_published_defaults(self):
        self.assertEqual(GatewayProvider("openrouter").base_url, "https://openrouter.ai/api/v1")
        self.assertEqual(GatewayProvider("vercel").base_url, "https://ai-gateway.vercel.sh/v1")
        self.assertIsNone(GatewayProvider("gateway").base_url)
        self.assertEqual(set(METERED_PROVIDERS), {"openrouter", "vercel", "gateway"})

    def test_authorization_header_and_verbatim_model(self):
        for name in METERED_PROVIDERS:
            with self.subTest(name=name):
                self.stub.requests.clear()
                r = self.turn(self.provider(name))
                self.assertTrue(r.ok, r.failure)
                (req,) = self.stub.requests
                self.assertEqual(req["path"], "/v1/chat/completions")
                self.assertEqual(req["headers"]["Authorization"], f"Bearer {KEY}")
                self.assertEqual(req["json"], {"model": SLASH_MODEL, "messages": [
                    {"role": "user", "content": "Say ack."}]}, "only model and messages")

    def test_effort_sent_only_when_set(self):
        self.turn(self.provider("openrouter"), effort="high")
        self.assertEqual(self.stub.requests[-1]["json"]["reasoning"], {"effort": "high"})
        self.turn(self.provider("vercel"), effort="low")
        self.assertEqual(self.stub.requests[-1]["json"]["reasoning_effort"], "low")

    def test_model_and_usage_as_reported(self):
        self.stub.reply(200, completion("hello", "vendor/actual-served", RAW_USAGE))
        r = self.turn(self.provider())
        self.assertEqual(r.text, "hello")
        self.assertEqual(r.model, "vendor/actual-served")
        self.assertEqual(r.usage, RAW_USAGE, "usage stored unchanged")
        self.assertNotIn("metered", r.usage)

    def test_missing_usage_is_none(self):
        self.stub.reply(200, completion("hi", "m"))
        self.assertIsNone(self.turn(self.provider()).usage)

    def test_model_from_crew_table_or_options(self):
        self.turn(self.provider(model="vendor/from-crew"), model=None)
        self.assertEqual(self.stub.requests[-1]["json"]["model"], "vendor/from-crew")
        self.turn(self.provider(), model=None, options={"model": "vendor/from-options"})
        self.assertEqual(self.stub.requests[-1]["json"]["model"], "vendor/from-options")

    def test_options_carry_endpoint_and_key_name(self):
        p = get_provider("gateway")
        r = self.turn(p, options={"base_url": self.stub.url, "api_key_env": ENV})
        self.assertTrue(r.ok, r.failure)
        self.assertEqual(self.stub.requests[-1]["headers"]["Authorization"], f"Bearer {KEY}")

    def test_key_from_request_env(self):
        del os.environ[ENV]
        r = self.turn(self.provider(), env={ENV: KEY})
        self.assertTrue(r.ok, r.failure)


class Refusals(GatewayCase):
    def test_unset_env_var_sends_nothing(self):
        del os.environ[ENV]
        r = self.turn(self.provider())
        self.assertEqual(r.failure.kind, "auth")
        self.assertIn(ENV, r.failure.detail)
        self.assertEqual(self.stub.requests, [])

    def test_missing_model_is_unsupported(self):
        r = self.turn(self.provider(), model=None)
        self.assertEqual(r.failure.kind, "unsupported")
        self.assertEqual(self.stub.requests, [])

    def test_literal_key_refused(self):
        for p, opts in ((self.provider(api_key=KEY), None),
                        (self.provider(), {"api_key": KEY})):
            r = self.turn(p, options=opts)
            self.assertFalse(r.ok)
            self.assertIn("api_key", r.failure.detail)
            self.assertNoKey(r, r.failure, p)
        self.assertFalse(self.provider(api_key=KEY).detect().available)
        self.assertEqual(self.stub.requests, [])

    def test_http_only_for_localhost(self):
        for url in ("http://example.invalid/v1", "http://10.0.0.5/v1"):
            r = self.turn(self.provider(base_url=url))
            self.assertEqual(r.failure.kind, "unsupported")
            self.assertIn("https", r.failure.detail)
        self.assertEqual(self.stub.requests, [])

    def test_generic_gateway_needs_base_url(self):
        p = get_provider("gateway", {"api_key_env": ENV})
        self.assertFalse(p.detect().available)
        self.assertEqual(self.turn(p).failure.kind, "unsupported")


class Errors(GatewayCase):
    def err(self, status, headers=None, message=None):
        self.stub.reply(status, {"error": {"message": message or f"bad Bearer {KEY}"}},
                        headers)
        r = self.turn(self.provider())
        self.assertFalse(r.ok)
        self.assertNoKey(r, r.failure)
        return r.failure

    def test_429_retry_after_seconds(self):
        before = datetime.now(timezone.utc)
        f = self.err(429, {"Retry-After": "120"})
        self.assertEqual(f.kind, "quota")
        reset = datetime.fromisoformat(f.reset_at.replace("Z", "+00:00"))
        self.assertAlmostEqual((reset - before).total_seconds(), 120, delta=5)
        self.assertEqual(len(self.stub.requests), 1, "never retried")

    def test_429_ratelimit_reset_epoch_ms(self):
        f = self.err(429, {"X-RateLimit-Reset": "1797700000000"})
        self.assertEqual(f.reset_at, base.iso(datetime.fromtimestamp(1797700000, timezone.utc)))

    def test_429_without_reset(self):
        f = self.err(429, message="slow down")
        self.assertEqual(f.kind, "quota")
        self.assertIsNone(f.reset_at)

    def test_kinds(self):
        for status, kind in ((401, "auth"), (403, "auth"), (400, "unsupported"),
                             (404, "unsupported"), (500, "crash"), (502, "crash")):
            with self.subTest(status=status):
                f = self.err(status)
                self.assertEqual(f.kind, kind)
                self.assertIn(f"HTTP {status}", f.detail)

    def test_key_echo_without_bearer_prefix_is_scrubbed(self):
        f = self.err(500, message=f"upstream echoed {KEY} back")
        self.assertIn("[redacted]", f.detail)

    def test_timeout(self):
        self.stub.reply(200, completion("late", "m"), delay=2.5)
        r = self.turn(self.provider(), timeout_s=1)
        self.assertEqual(r.failure.kind, "timeout")

    def test_unreadable_body_is_crash(self):
        self.stub.reply(200, {"nothing": "useful"})
        self.assertEqual(self.turn(self.provider()).failure.kind, "crash")

    def test_unreachable_is_crash(self):
        url = self.stub.url
        self.stub.close()
        r = self.turn(get_provider("gateway", {"base_url": url, "api_key_env": ENV}))
        self.assertEqual(r.failure.kind, "crash")
        self.assertNoKey(r)


class Detect(GatewayCase):
    def test_offline_honest_labels(self):
        for name in METERED_PROVIDERS:
            st = self.provider(name).detect()
            self.assertTrue(st.available, st.notes)
            self.assertIs(st.features["metered"], True)
            self.assertIs(st.features["remote"], True)
            text = " ".join(st.notes)
            for phrase in ("billed", "not a subscription", "never as a fallback",
                           "given agent"):
                self.assertIn(phrase, text)
        self.assertEqual(self.stub.requests, [], "detect makes no network call")

    def test_unset_key_not_available(self):
        del os.environ[ENV]
        st = self.provider().detect()
        self.assertFalse(st.available)
        self.assertIn(ENV, st.notes[0])

    def test_provider_holds_no_key(self):
        p = self.provider(model=SLASH_MODEL)
        self.turn(p)
        self.assertNoKey(p, vars(p), p.detect())


class Redirects(GatewayCase):
    """A 3xx must never carry the key anywhere: not followed, one request."""

    def test_redirect_is_not_followed(self):
        target = GatewayStub()
        self.addCleanup(target.close)
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                self.stub.requests.clear()
                self.stub.reply(status, {"error": {"message": f"moved, Bearer {KEY}"}},
                                {"Location": f"{target.url}/chat/completions?k=secretish"})
                r = self.turn(self.provider())
                self.assertFalse(r.ok)
                self.assertEqual(r.failure.kind, "unsupported")
                self.assertIn(f"HTTP {status}", r.failure.detail)
                self.assertIn("127.0.0.1", r.failure.detail)
                self.assertNotIn("secretish", r.failure.detail)
                self.assertNotIn("chat/completions", r.failure.detail)
                self.assertIsNone(r.failure.reset_at)
                self.assertNoKey(r, r.failure)
                self.assertEqual(len(self.stub.requests), 1, "never retried")
                self.assertEqual(target.requests, [], "redirect target got a request")

    def test_redirect_without_location(self):
        self.stub.reply(302, {})
        f = self.turn(self.provider()).failure
        self.assertEqual(f.kind, "unsupported")
        self.assertIn("unnamed location", f.detail)


class LocalServer(GatewayCase):
    """``local``: the user's own model server. No key needed, nothing billed."""

    def local(self, **cfg):
        return get_provider("local", {"base_url": self.stub.url, **cfg})

    def test_no_key_sends_no_authorization(self):
        r = self.turn(self.local(), effort="none")
        self.assertTrue(r.ok, r.failure)
        (req,) = self.stub.requests
        self.assertNotIn("Authorization", req["headers"])
        self.assertEqual(req["json"], {"model": SLASH_MODEL, "reasoning_effort": "none",
                                       "messages": [{"role": "user", "content": "Say ack."}]})

    def test_optional_key(self):
        self.assertTrue(self.turn(self.local(api_key_env=ENV)).ok)
        self.assertEqual(self.stub.requests[-1]["headers"]["Authorization"], f"Bearer {KEY}")
        self.stub.requests.clear()
        del os.environ[ENV]
        r = self.turn(self.local(api_key_env=ENV))
        self.assertEqual(r.failure.kind, "auth", "a named key that is unset is a mistake")
        self.assertEqual(self.stub.requests, [])

    def test_needs_base_url_and_model(self):
        self.assertEqual(self.turn(get_provider("local")).failure.kind, "unsupported")
        self.assertEqual(self.turn(self.local(), model=None).failure.kind, "unsupported")
        self.assertEqual(self.stub.requests, [])

    def test_plain_http_stays_on_the_local_network(self):
        for url in ("http://localhost:1234/v1", "http://127.0.0.1/v1", "http://127.8.8.8/v1",
                    "http://[::1]:1234/v1", "http://10.0.0.5/v1", "http://172.16.0.1/v1",
                    "http://172.31.255.1/v1", "http://192.168.1.5:1234/v1",
                    "http://169.254.1.1/v1", "http://100.64.0.1/v1", "http://100.127.0.1/v1",
                    "http://[fd00::1]/v1", "http://[fe80::1]/v1",
                    "http://model-server.local:1234/v1", "http://MODEL-SERVER.LOCAL/v1",
                    "https://models.example.com/v1"):
            with self.subTest(accepted=url):
                self.assertTrue(self.local(base_url=url).detect().available)
        for url in ("http://example.com/v1", "http://8.8.8.8/v1", "http://172.32.0.1/v1",
                    "http://100.128.0.1/v1", "http://10.0.0.1.example.com/v1",
                    "http://model-server.local.example.com/v1", "http://local/v1",
                    "http://10.0.0.1@example.com/v1", "http://[2001:db8::1]/v1",
                    "ftp://localhost/v1"):
            with self.subTest(refused=url):
                r = self.turn(self.local(base_url=url))
                self.assertEqual(r.failure.kind, "unsupported")
                self.assertIn("https", r.failure.detail)

    def test_proxy_settings_are_ignored(self):
        code = ("import sys; from choir.providers import TurnRequest, get_provider; "
                "r = get_provider('local', {'base_url': sys.argv[1]}).run_turn("
                "TurnRequest('a', 'hi', '.', model='m', timeout_s=10)); "
                "print(r.ok, r.failure)")
        env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
        out = subprocess.run([sys.executable, "-c", code, self.stub.url], cwd=ROOT, text=True,
                             env={**env, "http_proxy": "http://127.0.0.1:9"},
                             capture_output=True, timeout=30)
        self.assertEqual(out.stdout.strip(), "True None", out.stderr)

    def test_detect_describes_access_without_a_call(self):
        st = self.local().detect()
        self.assertTrue(st.available, st.notes)
        self.assertIs(st.features["metered"], False)
        self.assertIs(st.features["remote"], False)
        text = " ".join(st.notes)
        self.assertIn("127.0.0.1", text)
        self.assertNotIn("billed by", text)
        self.assertNotIn("unencrypted", text)
        lan = self.local(base_url="http://10.0.0.5/v1", api_key_env=ENV).detect()
        self.assertIn("unencrypted", " ".join(lan.notes))
        self.assertEqual(self.stub.requests, [])

    def test_unfinished_answers_say_so(self):
        cut = completion("half an ans", "m", RAW_USAGE)
        cut["choices"][0]["finish_reason"] = "length"
        self.stub.reply(200, cut)
        r = self.turn(self.local())
        self.assertTrue(r.ok, "the sender decides what a partial answer is worth")
        note, _, text = r.text.partition("\n\n")
        self.assertIn("token limit", note)
        self.assertEqual(text, "half an ans")
        self.assertEqual(r.usage, RAW_USAGE)
        self.stub.reply(200, completion("", "m"))
        self.assertIn("no answer text", self.turn(self.local()).text)
        self.stub.reply(200, completion("whole", "m"))
        self.assertEqual(self.turn(self.local()).text, "whole")

    def test_unreachable_names_the_host(self):
        url = self.stub.url
        self.stub.close()
        f = self.turn(self.local(base_url=url)).failure
        self.assertEqual(f.kind, "crash")
        self.assertIn("127.0.0.1", f.detail)


class ResetDurations(GatewayCase):
    def reset_secs(self, header, value):
        before = datetime.now(timezone.utc)
        self.stub.reply(429, {"error": {"message": "slow down"}}, {header: value})
        f = self.turn(self.provider()).failure
        self.assertEqual(f.kind, "quota")
        self.assertIsNotNone(f.reset_at, value)
        reset = datetime.fromisoformat(f.reset_at.replace("Z", "+00:00"))
        return (reset - before).total_seconds()

    def test_openai_style_durations(self):
        for value, secs in (("30s", 30), ("1m30s", 90), ("250ms", 0), ("2h", 7200),
                            ("1m", 60), ("6m0s", 360), ("1.5s", 1)):
            with self.subTest(value=value):
                self.assertAlmostEqual(self.reset_secs("x-ratelimit-reset-requests", value),
                                       secs, delta=3)

    def test_tokens_header(self):
        self.assertAlmostEqual(self.reset_secs("x-ratelimit-reset-tokens", "45s"), 45, delta=3)

    def test_nonsense_duration_is_none(self):
        self.stub.reply(429, {"error": {"message": "slow down"}},
                        {"x-ratelimit-reset-requests": "soonish"})
        self.assertIsNone(self.turn(self.provider()).failure.reset_at)


if __name__ == "__main__":
    unittest.main()
