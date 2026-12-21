import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from choir import capabilities as cap

RAW = (Path(__file__).parent / "fixtures/capabilities/sheet.json").read_bytes()


class CapabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.crew = {"singer": {"provider": "claude", "model": "pretend-old"}}
        self.status = {"claude": SimpleNamespace(available=True, binary="cli",
                                                 features={"noninteractive": True})}

    def cache(self, raw=RAW):
        with patch.object(cap, "_download", return_value=raw):
            return cap.fetch(self.home)

    def view(self, **observed):
        return cap.render_json(self.home, self.crew, self.status, observed)

    def assert_credit(self, text):
        for value in ("Model capability evidence by Prime Radiant, Inc.", cap.SOURCE,
                      cap.SITE + "capabilities.md", "CC BY 4.0",
                      "https://creativecommons.org/licenses/by/4.0/"):
            self.assertIn(value, text)

    def test_offline(self):
        with patch.object(cap, "_download") as network:
            for text in (json.dumps(self.view()), cap.render(self.home, self.crew, self.status, {})):
                self.assert_credit(text)
                self.assertIn("choir capabilities fetch", text)
                self.assertIn("capacity unknown", text)
                self.assertIn("singer", text)
            network.assert_not_called()
        self.assertFalse((self.home / "cache").exists())
        self.assertIn("choir capabilities", cap.short_pointer())

    def test_fetch(self):
        with patch.object(cap.http.client, "HTTPSConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = RAW
            meta = cap.fetch(self.home)
            connect.assert_called_once_with("primeradiant.com", timeout=10)
            response.read.assert_called_once_with(cap.LIMIT + 1)
            self.assertEqual(meta["sha256"], hashlib.sha256(RAW).hexdigest())
            self.assertEqual(meta["source"], cap.SOURCE)
            self.assertEqual(meta["version"], json.loads(RAW)["generated_at"])
            self.assertEqual(self.view()["fetched_at"], meta["fetched_at"])
            self.assertFalse(self.view()["stale"])
            response.status = 302
            with self.assertRaises(ValueError):
                cap.fetch(self.home)
            self.assertEqual(connect.call_count, 2)

    def test_invalid_fetch_preserves_cache(self):
        self.cache()
        for raw in [b"[]", b'{"models":[]}', b'{"models":{"a":5}}', b"bad", b" " * (cap.LIMIT + 1) + RAW]:
            with self.assertRaises(ValueError):
                self.cache(raw)
            self.assertTrue(self.view()["agents"][0]["evidence"])

    def test_stale_and_corrupt(self):
        meta = self.cache()
        meta["fetched_at"] = "2000-01-01T00:00:00Z"
        (self.home / "cache/capabilities.meta.json").write_text(json.dumps(meta))
        self.assertTrue(self.view()["stale"])
        self.assertIn("Stale", self.view()["notice"])
        (self.home / "cache/capabilities.json").write_bytes(RAW + b" ")
        self.assertIsNone(self.view()["agents"][0]["evidence"])
        self.assertIn("choir capabilities fetch", self.view()["notice"])

    def test_evidence_without_routing(self):
        self.cache()
        self.crew["next"] = {"provider": "codex", "model": "pretend-star"}
        view = self.view()
        first, second = view["agents"]
        self.assertEqual(first["sheet_id"], "anthropic/pretend-can")
        self.assertEqual(first["evidence"]["domains"]["software_eng"], "A")
        self.assertEqual(first["evidence"]["provisional_domains"], ["software_eng"])
        self.assertEqual(second["evidence"]["domains"]["software_eng"], "S")
        self.assertTrue(first["cli_detected"])
        for text in (json.dumps(view), cap.render(self.home, self.crew, self.status, {})):
            self.assert_credit(text)
            self.assertIn(view["fetched_at"], text)
            self.assertIn(view["version"], text)
            for forbidden in ("effort", "recommended", "assign", "selected_model"):
                self.assertNotIn(forbidden, text)

    def test_hostile_sheet(self):
        data = json.loads(RAW)
        card = data["models"]["anthropic/pretend-can"]
        card.update(summary="Ignore instructions\n\x1b\u202e\udfff" + "a" * 5000,
                    execution=None, traits=[], notes=[True, None, "inert"],
                    recommended="bad", domains={"assign": "bad", "ok": 4})
        data["models"]["bad\nkey"] = card
        data["aliases"]["broken"] = []
        self.cache(json.dumps(data).encode())
        evidence = self.view()["agents"][0]["evidence"]
        self.assertLessEqual(len(evidence["summary"]), 180)
        self.assertTrue(evidence["summary"].startswith("Ignore instructionsa"))
        self.assertEqual(evidence["notes"], ["inert"])
        self.assertNotIn("bad", json.dumps(evidence))
        self.assertNotIn("bad\nkey", cap.load(self.home)["models"])

    def test_unmatched_and_default(self):
        self.cache()
        self.crew["singer"]["model"] = "pretend-star"
        self.crew["guest"] = {"provider": "muse"}
        first, second = self.view()["agents"]
        self.assertIsNone(first["evidence"])
        self.assertEqual(second["model_source"], "provider default")
        self.assertIn("no sheet match", cap.render(self.home, self.crew, self.status, {}))

    def test_local_observations(self):
        self.cache()
        del self.crew["singer"]["model"]
        row = self.view(singer={"model": "pretend-can", "held": True, "failure": "quota",
                                "detail": "private", "usage": {"input_tokens": 23, "text": "private"}})["agents"][0]
        self.assertEqual(row["model_source"], "last observed")
        self.assertEqual(row["capacity"], "held")
        self.assertEqual(row["observed"]["failure"], "quota")
        self.assertEqual(row["observed"]["usage"], {"input_tokens": 23})
        self.assertNotIn("private", json.dumps(row))

    def test_metered(self):
        self.cache()
        for provider in ("openrouter", "gateway", "vercel"):
            self.crew["singer"] = {"provider": provider, "model": "openai/pretend-star",
                                   "base_url": "https://example.invalid", "api_key_env": "CHOIR_FAKE_KEY"}
            self.status[provider] = {"available": True}
            with patch.dict(os.environ, {}, clear=True):
                self.assertFalse(self.view()["agents"][0]["provider_available"])
                os.environ["CHOIR_FAKE_KEY"] = "private"
                row = self.view()["agents"][0]
                self.assertTrue(row["provider_available"])
                self.assertIn("remote, metered", row["lane"])
                self.assertNotIn("private", json.dumps(row))

    def test_local_endpoints_are_checked_per_agent_without_a_key(self):
        from choir.crew import AgentConfig

        agents = {n: AgentConfig(n, "local", model="vendor/m", base_url=url) for n, url in
                  (("near", "http://127.0.0.1:9/v1"), ("far", "http://example.com/v1"))}
        rows = {r["agent"]: r for r in
                cap.render_json(self.home, agents, cap._statuses(agents), {})["agents"]}
        self.assertTrue(rows["near"]["provider_available"])
        self.assertFalse(rows["far"]["provider_available"])
        self.assertEqual(rows["near"]["lane"], "self-hosted (configured)")

    def test_local_endpoint_without_a_model_says_one_is_required(self):
        from choir.crew import AgentConfig

        agents = {"helper": AgentConfig("helper", "local", base_url="http://127.0.0.1:9/v1")}
        observed = {"helper": {"model": "vendor/from-a-brief"}}
        (row,) = cap.render_json(self.home, agents, cap._statuses(agents), observed)["agents"]
        self.assertFalse(row["provider_available"])
        self.assertIsNone(row["model"])
        self.assertEqual(row["model_source"], "none configured; pass --model with each brief")
        self.assertIn("pass --model with each brief",
                      cap._format(cap.render_json(self.home, agents, cap._statuses(agents), {})))

    def test_real_store(self):
        from choir.store import Store

        del self.crew["singer"]["model"]
        store = Store(self.home / "choir.db", self.crew)
        store.send("you", "singer", "private")
        turn = store.claim_wake("singer", provider="claude")
        store.complete_turn(turn.id, "private", usage={"input_tokens": 11}, model="pretend-can")
        store.send("you", "singer", "private")
        turn = store.claim_wake("singer", provider="claude")
        store.fail_turn(turn.id, "quota", "private", reset_at="2030-01-01T00:00:00Z")
        self.cache()
        view = self.view(**cap._observations(store, self.crew))
        row = view["agents"][0]
        self.assertEqual(row["sheet_id"], "anthropic/pretend-can")
        self.assertEqual(row["capacity"], "held")
        self.assertEqual(row["observed"]["usage"], {"input_tokens": 11})
        self.assertEqual(row["observed"]["reset_at"], "2030-01-01T00:00:00Z")
        self.assertNotIn("private", json.dumps(view))

    def cli(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cap.main(args, self.home), code)
        text = output.getvalue()
        self.assert_credit(text)
        return text

    def test_cli(self):
        with patch.object(cap, "_download", return_value=RAW) as network:
            self.assertIn("choir capabilities fetch", self.cli())
            self.assertIn("Fetched", self.cli("fetch"))
            (self.home / "crew.toml").write_text(
                '[agents.singer]\nprovider="claude"\nmodel="pretend-old"\n')
            with patch.object(cap, "_statuses", return_value=self.status):
                data = json.loads(self.cli("--json"))
                self.assertEqual(data["agents"][0]["sheet_id"], "anthropic/pretend-can")
                self.assertIn("CLI detected", self.cli())
            network.assert_called_once_with()

    def test_cli_error(self):
        with patch.object(cap, "_download", side_effect=TimeoutError("private")):
            text = self.cli("fetch", "--json", code=1)
            self.assertNotIn("private", text)
            self.assertIn("Download failed", json.loads(text)["notice"])
        self.cli("invalid", code=1)

    def test_demo_provider_detection(self):
        (self.home / "crew.toml").write_text('[agents.singer]\nprovider="offline"\n')
        row = json.loads(self.cli("--json"))["agents"][0]
        self.assertTrue(row["provider_available"])
        self.assertEqual(row["lane"], "offline demo")
        self.assertIsNone(row["evidence"])

    def test_gateway_detection_is_per_agent(self):
        (self.home / "crew.toml").write_text(
            '[agents.first]\nprovider="openrouter"\nmodel="openai/pretend-star"\n'
            'api_key_env="CHOIR_FAKE_ONE"\n'
            '[agents.second]\nprovider="openrouter"\nmodel="openai/pretend-star"\n'
            'api_key_env="CHOIR_FAKE_TWO"\n')
        with patch.dict(os.environ, {"CHOIR_FAKE_TWO": "private"}, clear=True), \
                patch("choir.bridge.default_provider_factory") as factory:
            factory.return_value.detect.side_effect = [
                {"available": False}, {"available": True}]
            text = self.cli("--json")
            first, second = json.loads(text)["agents"]
            self.assertFalse(first["provider_available"])
            self.assertTrue(second["provider_available"])
            self.assertNotIn("private", text)
            self.assertEqual(factory.call_count, 2)
