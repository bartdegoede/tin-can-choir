"""Subscription observations are advice to agents. All providers here are local fakes."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from choir import capabilities, quota
from choir.board import snapshot, render_html
from choir.bridge import Bridge
from choir.crew import AgentConfig, init_home
from choir.providers.base import Completed, TurnRequest
from choir.providers.claude import ClaudeProvider


class QuotaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / ".choir"
        self.crew = init_home(self.home, [
            AgentConfig("producer", "claude", "pretend-old"),
            AgentConfig("build", "codex"), AgentConfig("review", "codex"),
            AgentConfig("external", "openrouter", "vendor/model", api_key_env="CUSTOM_KEY")])
        self.store = self.crew.store()
        self.now = int(time.time())

    def event(self, **kw):
        return json.dumps(dict(type="rate_limit_event", rate_limit_info=kw))

    def test_claude_stream_result_and_both_windows(self):
        lines = [self.event(unifiedWindows={
            "five_hour": dict(utilization=0, resetsAt=self.now+9000),
            "seven_day": dict(utilization=.75, resetsAt=self.now+302400)}),
            json.dumps(dict(type="result", subtype="success", result="ok"))]
        req = TurnRequest("producer", "request", ".", env={"CHOIR_HOME": str(self.home)})
        with patch("choir.providers.claude.run_cli", return_value=Completed(0, "\n".join(lines), "")):
            result = ClaudeProvider(binary="/bin/echo").run_turn(req)
        self.assertEqual(result.text, "ok")
        data = quota.read(self.home)["claude"]
        self.assertEqual(data["5h"]["remaining_pct"], 100)
        self.assertEqual(data["7d"]["remaining_pct"], 25)
        self.assertAlmostEqual(data["7d"]["elapsed_pct"], 50, places=1)
        raw = (Path(__file__).parent / "fixtures/capabilities/sheet.json").read_bytes()
        with patch.object(capabilities, "_download", return_value=raw):
            capabilities.fetch(self.home)
        row = capabilities.render_json(self.home, self.crew, {}, {})["agents"][0]
        self.assertTrue(row["evidence"])
        self.assertIn("25% left", row["capacity"])

    def test_stale_expired_and_malformed(self):
        event = self.event(rateLimitType="seven_day", utilization=1, resetsAt=self.now+1000)
        with patch.object(quota.time, "time", return_value=self.now):
            self.assertTrue(quota.observe_claude(self.home, event))
        self.assertEqual(quota.read(self.home)["claude"]["7d"]["remaining_pct"], 0)
        old = quota.read(self.home, self.now+300)["claude"]
        self.assertIn("stale", quota.describe(old))
        self.assertIsNone(old["7d"]["remaining_pct"])
        self.assertEqual(quota.read(self.home, self.now+1000), {})
        for raw in ("bad", "{}", json.dumps({"type":"result","result":event}),
                    self.event(unifiedWindows="bad"),
                    self.event(rateLimitType="five_hour", utilization=True, resetsAt=self.now+500),
                    self.event(rateLimitType="five_hour", utilization=1.1, resetsAt=self.now+500)):
            self.assertFalse(quota.observe_claude(self.home, raw))

    def test_codex_once_for_shared_pool_no_work_on_idle(self):
        limits = dict(limitId="codex",
                      primary=dict(usedPercent=98, resetsAt=self.now+1000, windowDurationMins=10080),
                      secondary=dict(usedPercent=80, resetsAt=self.now+500, windowDurationMins=300))
        bridge = Bridge(self.crew, self.store)
        with patch("choir.providers.base.find_binary", return_value="codex"), \
                patch.object(quota, "_codex_request", return_value=limits) as rpc:
            bridge.run_until_quiet()
            rpc.assert_not_called()
            self.store.send("you", "review", "review this")
            msg = self.store.send("you", "producer", "check this")
            for _ in range(2):
                prompt = bridge._prompt("producer", [msg.id])
                self.assertIn("review (default, idle, 1 queued)", prompt)
                self.assertEqual(prompt.count("7d 2% left"), 1)
                self.assertIn("5h 20% left", prompt)
            rpc.assert_called_once_with("codex", ["CUSTOM_KEY"])
            self.assertNotIn("2% left", bridge._planning("external"))
            self.assertEqual(self.store.holds(), {})
            self.assertEqual(self.store.turns(), [])
            view = snapshot(self.crew, self.store)
            self.assertIn("7d 2% left", render_html(view))
            self.assertEqual(list(view["quota"]), ["codex"])
            self.assertEqual(view["agents"][1]["capacity"], view["agents"][2]["capacity"])

    def test_telemetry_failure_does_not_block_dispatch(self):
        bridge = Bridge(self.crew, self.store)
        msg = self.store.send("you", "producer", "test")
        with patch("choir.providers.base.find_binary", return_value="codex"), \
                patch.object(quota, "_codex_request", side_effect=OSError("private detail")):
            prompt = bridge._prompt("producer", [msg.id])
            self.assertIn("capacity unknown", prompt)
            self.assertNotIn("private detail", prompt)
            self.assertEqual(self.store.holds(), {})

    def test_switching_plan_drops_old_window(self):
        with patch("choir.providers.base.find_binary", return_value="codex"), \
                patch.object(quota, "_codex_request") as rpc:
            rpc.return_value = dict(limitId="codex", primary=dict(
                usedPercent=1, resetsAt=self.now+1000, windowDurationMins=300))
            self.assertTrue(quota.refresh_codex(self.crew))
            rpc.return_value = dict(limitId="codex", primary=dict(
                usedPercent=40, resetsAt=self.now+10000, windowDurationMins=10080))
            self.assertTrue(quota.refresh_codex(self.crew))
            self.assertEqual(list(quota.read(self.home)["codex"]), ["7d"])
            rpc.return_value = dict(limitId="other", primary=dict(
                usedPercent=12, resetsAt=self.now+1000, windowDurationMins=300))
            self.assertFalse(quota.refresh_codex(self.crew))
