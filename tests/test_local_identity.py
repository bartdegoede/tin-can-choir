"""Keep local configuration, capability references and provider observations distinct."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from choir import capabilities
from choir.board import render_html, snapshot
from choir.bridge import Bridge
from choir.crew import AgentConfig, init_home
from choir.store import ChoirError
from tests.stubs.gateway_server import GatewayStub, completion
from tests.test_cli import run


class LocalIdentity(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / ".choir"

    def cli(self, *args):
        code, out, err = run(*args, env={"CHOIR_HOME": str(self.home), "CHOIR_AGENT": "", "CHOIR_TURN": ""})
        self.assertEqual(code, 0, (out, err))
        return out

    def test_same_served_name_and_reported_name_different_variants(self):
        server = GatewayStub()
        self.addCleanup(server.close)
        for quant, override in [("Q4_K_M", None), ("Q8_0", None), ("Q8_0", "other")]:
            agent = AgentConfig("helper", "local", model="served", base_url=server.url,
                                upstream_model="anthropic/pretend-old", quantization=quant)
            crew = init_home(self.home, [agent], force=True)
            store = crew.store()
            server.reply(200, completion("answer", "backend"))
            brief = store.send("you", "helper", "extract", model=override)
            Bridge(crew, store).run_until_quiet()
            self.cli("report", brief.id, "--task", "extract", "--outcome", "ok", "--evidence", "checked")
            payload = server.requests[-1]["json"]
            self.assertEqual(payload["model"], override or "served")
            self.assertNotIn(quant, str(payload))
            self.assertNotIn("pretend-old", str(payload))

        rows = json.loads(self.cli("memory", "--model", "backend"))
        self.assertEqual([r.get("quantization") for r in rows], [None, "Q8_0", "Q4_K_M"])
        self.assertEqual(rows[0]["local_model"], "other")
        self.assertNotIn("upstream_model", rows[0])
        self.assertEqual(json.loads(self.cli("memory", "--model", "served")), [])
        self.assertEqual(json.loads(self.cli("memory", "--local-model", "served",
                                             "--upstream-model", "anthropic/pretend-old",
                                             "--quantization", "Q4_K_M")), rows[2:])
        history = json.loads(self.cli("status", "--json"))["model_history"]
        self.assertCountEqual([r.get("quantization") for r in history], [None, "Q4_K_M", "Q8_0"])
        self.assertIn("Q4_K_M", self.cli("work", "--id", rows[2]["id"]))
        sheet = Path(__file__).parent / "fixtures/capabilities/sheet.json"
        with patch.object(capabilities, "_download", return_value=sheet.read_bytes()):
            capabilities.fetch(self.home)
        card = json.loads(self.cli("capabilities", "--json"))["agents"][0]
        self.assertEqual(card["sheet_id"], "anthropic/pretend-can")
        self.assertEqual(card["model"], "served")
        self.assertEqual(card["quantization"], "Q8_0")
        self.assertIn("Local performance can differ", self.cli("capabilities"))
        self.assertEqual(len([r for r in server.requests if r["method"] == "POST"]), 3)

    def test_waiting_variant_keeps_its_identity_through_dispatch(self):
        server = GatewayStub()
        self.addCleanup(server.close)
        crew = init_home(self.home, [
            AgentConfig("lead", "claude"),
            AgentConfig("first", "local", model="shared", base_url=server.url, quantization="Q4"),
            AgentConfig("second", "local", model="shared", base_url=server.url, quantization="Q8")])
        store = crew.store()
        bridge = Bridge(crew, store)
        store.send("you", "first", "work")
        active = store.claim_wake("first", provider="local",
                                  local_identity=crew.agents["first"].local_identity)
        store.send("you", "second", "extract")
        self.assertEqual(bridge.tick(), [])
        self.assertEqual(server.requests, [])
        plan = bridge._planning("lead")
        self.assertIn("second (shared · quantization Q8, waiting", plan)
        self.assertNotIn(server.url, plan)
        snap = snapshot(crew, store)
        second = next(a for a in snap["agents"] if a["name"] == "second")
        self.assertEqual((second["state"], second["quantization"]), ("waiting", "Q8"))
        page = render_html(snap, live=True)
        self.assertIn('data-key="second"', page)
        self.assertIn("Q8", page)
        store.complete_turn(active.id, "answer", model="backend")
        server.reply(200, completion("reply", "backend"))
        self.assertEqual(bridge.run_until_quiet(), 1)
        history = snapshot(crew, store)["model_history"]
        self.assertCountEqual([(r["quantization"], r["ok"]) for r in history], [("Q4", 1), ("Q8", 1)])

    def test_earlier_turns_stay_unlabelled(self):
        agent = AgentConfig("helper", "local", model="served", quantization="Q4")
        store = init_home(self.home, [agent]).store()
        brief = store.send("you", "helper", "extract")
        turn = store.claim_wake("helper", provider="local")
        store.complete_turn(turn.id, "answer", model="backend")
        with store._db() as db:
            db.execute("DROP TABLE local_runs")
        self.cli("report", brief.id, "--task", "extract", "--outcome", "ok", "--evidence", "checked")
        self.assertNotIn("quantization", json.loads(self.cli("memory"))[0])
        self.assertEqual(json.loads(self.cli("memory", "--quantization", "Q4")), [])

    def test_invalid_configuration(self):
        for provider, model, label in [("claude", "opus", "Q4"), ("local", None, "Q4"),
                                       ("local", "served", "bad label")]:
            with self.subTest(provider=provider, label=label), self.assertRaises(ChoirError):
                init_home(self.home, [AgentConfig("helper", provider, model=model, quantization=label)])
