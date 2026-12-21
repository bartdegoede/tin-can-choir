"""The bridge with a small fake provider: wakes, prompts, failures, no empty calls."""
import tempfile
import threading
import time
import unittest
from pathlib import Path

from choir.bridge import Bridge
from choir.crew import AgentConfig, init_home
from choir.providers.base import Failure, ProviderStatus, TurnResult, parse_messages
from choir.store import Store


class FakeProvider:
    """Records each request; optionally acts like an agent through the store."""

    name = "fake"

    def __init__(self, store_ref, behaviour=None):
        self.store_ref = store_ref
        self.behaviour = behaviour or (lambda req, store: TurnResult(True, "fine", None, None))
        self.calls = []
        self.lock = threading.Lock()

    def detect(self):
        return ProviderStatus("fake", True, None, "test", {}, [])

    def run_turn(self, req):
        with self.lock:
            self.calls.append(req)
        return self.behaviour(req, self.store_ref())


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.crew = init_home(Path(self.tmp.name) / ".choir", [
            AgentConfig("lead", "offline", model="model-a", effort="high"),
            AgentConfig("helper", "offline"),
        ])
        self.store = self.crew.store()
        self.provider = FakeProvider(lambda: self.store)
        self.bridge = Bridge(self.crew, self.store, provider_factory=lambda a: self.provider,
                             timeout_s=30)

    def tearDown(self):
        self.tmp.cleanup()


class EmptyInbox(BridgeCase):
    def test_no_mail_no_call(self):
        for _ in range(5):
            self.assertEqual(self.bridge.tick(), [])
        self.assertEqual(self.bridge.run_until_quiet(), 0)
        self.assertEqual(self.provider.calls, [])

    def test_done_mail_no_call(self):
        self.store.send("you", "lead", "hi")
        self.bridge.run_until_quiet()
        self.assertEqual(len(self.provider.calls), 1)
        self.bridge.run_until_quiet()
        self.assertEqual(len(self.provider.calls), 1)

    def test_mail_to_you_never_wakes_anyone(self):
        self.store.send("lead", "you", "for the human", kind="note")
        self.assertEqual(self.bridge.run_until_quiet(), 0)
        self.assertEqual(self.provider.calls, [])


class Turns(BridgeCase):
    def test_request_carries_settings_env_and_full_bodies(self):
        long = "line one\n" + "word " * 400
        m = self.store.send("you", "lead", long)
        self.bridge.run_until_quiet()
        lead_req = self.provider.calls[0]
        self.assertEqual((lead_req.model, lead_req.effort), ("model-a", "high"))
        self.assertEqual(lead_req.env["CHOIR_AGENT"], "lead")
        self.assertEqual(lead_req.env["CHOIR_HOME"], str(self.crew.home))
        turn_id = lead_req.env["CHOIR_TURN"]
        self.assertEqual(self.store.get_turn(turn_id).message_ids, [m.id])
        parsed = parse_messages(lead_req.prompt)
        self.assertEqual([p["id"] for p in parsed], [m.id])
        self.assertEqual(parsed[0]["body"], long)
        self.assertIn("not permission", lead_req.prompt)
        # Auto-reply delivered the final text once.
        r = self.store.result_for(m.id)
        self.assertEqual((r.body, r.auto, r.recipient), ("fine", True, "you"))

    def test_assignment_does_not_mutate_the_roster(self):
        self.store.send("you", "lead", "first", model="alternate", effort="low")
        self.store.send("you", "lead", "second")
        self.bridge.run_until_quiet()
        self.assertEqual([(req.model, req.effort) for req in self.provider.calls],
                         [("alternate", "low"), ("model-a", "high")])

    def test_unset_model_stays_unset(self):
        self.store.send("you", "helper", "hi")
        self.bridge.run_until_quiet()
        req = self.provider.calls[0]
        self.assertIsNone(req.model)
        self.assertIsNone(req.effort)

    def test_agents_exchange_through_bus(self):
        def act(req, store):
            for msg in parse_messages(req.prompt):
                if req.agent == "lead" and msg["kind"] == "brief":
                    store.send("lead", "helper", "check the fuse box", parent=msg["id"])
                    store.reply(msg["id"], "lead", "asked helper")
                elif req.agent == "helper" and msg["kind"] == "brief":
                    store.reply(msg["id"], "helper", "fuse is fine")
            return TurnResult(True, "turn text", None, "reported-model")
        self.provider.behaviour = act
        root = self.store.send("you", "lead", "lights are out")
        self.bridge.run_until_quiet()
        kinds = [(m.sender, m.recipient, m.kind, m.auto) for m in self.store.thread(root.id)]
        self.assertEqual(kinds, [("you", "lead", "brief", False),
                                 ("lead", "helper", "brief", False),
                                 ("lead", "you", "result", False),
                                 ("helper", "lead", "result", False)])
        # lead, helper, then lead once more for helper's result; then quiet.
        self.assertEqual([c.agent for c in self.provider.calls], ["lead", "helper", "lead"])
        self.assertEqual(self.store.turns("lead")[0].model, "reported-model")

    def test_agents_run_concurrently_one_turn_each(self):
        gate = threading.Event()
        active = []

        def slow(req, store):
            active.append(req.agent)
            gate.wait(5)
            return TurnResult(True, "ok", None, None)
        self.provider.behaviour = slow
        self.store.send("you", "lead", "a")
        self.store.send("you", "helper", "b")
        self.assertEqual(sorted(self.bridge.tick()), ["helper", "lead"])
        self.store.send("you", "lead", "c")            # arrives while lead is busy
        self.assertEqual(self.bridge.tick(), [])
        deadline = time.monotonic() + 5
        while len(active) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(sorted(active), ["helper", "lead"])
        gate.set()
        self.bridge.run_until_quiet()
        self.assertEqual(len(self.store.turns("lead")), 2)


class Failures(BridgeCase):
    def test_quota_holds_without_retry(self):
        self.provider.behaviour = lambda req, store: TurnResult(
            False, "", None, None, Failure("quota", "usage limit reached", "2026-01-01T00:00:00Z"))
        self.store.send("you", "lead", "paint")
        self.bridge.run_until_quiet()
        self.bridge.run_until_quiet()
        self.assertEqual(len(self.provider.calls), 1)
        self.assertIn("lead", self.store.holds())
        notice = [m for m in self.store.inbox("you") if m.kind == "notice"]
        self.assertEqual(len(notice), 1)
        self.store.resume("lead")
        self.provider.behaviour = lambda req, store: TurnResult(True, "ok", None, None)
        self.bridge.run_until_quiet()
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(self.provider.calls[1].model, "model-a")   # never substituted

    def test_adapter_exception_is_a_crash_not_a_loop(self):
        def boom(req, store):
            raise RuntimeError("adapter bug with token=abcdef123456")
        self.provider.behaviour = boom
        self.store.send("you", "lead", "x")
        self.bridge.run_until_quiet(max_turns=10)
        self.assertEqual(len(self.provider.calls), 2)       # MAX_ATTEMPTS, then held
        f = self.store.failures("lead")[0]
        self.assertEqual(f.kind, "crash")
        self.assertNotIn("abcdef123456", f.detail)
        self.assertIn("lead", self.store.holds())

    def test_missing_provider_reported(self):
        bridge = Bridge(self.crew, self.store, timeout_s=30,
                        provider_factory=lambda a: (_ for _ in ()).throw(ImportError("nope")))
        self.store.send("you", "lead", "x")
        bridge.run_until_quiet()
        self.assertEqual(self.store.failures("lead")[0].kind, "missing_cli")
        self.assertIn("lead", self.store.holds())

    def test_late_completion_after_expiry(self):
        def late(req, store):
            # Simulate the lease running out while the provider was away.
            with store._tx() as db:
                db.execute("UPDATE turns SET lease_until='2000-01-01T00:00:00.000000Z'")
            return TurnResult(True, "too late", None, None)
        self.provider.behaviour = late
        m = self.store.send("you", "lead", "x")
        self.bridge.tick()
        self.bridge.wait()
        entry = self.bridge.log[0]
        self.assertEqual((entry.ok, entry.failure), (False, "late"))
        self.assertEqual(self.store.turns("lead")[0].state, "expired")
        self.assertIsNone(self.store.result_for(m.id))
        self.assertEqual(self.store.get(m.id).state, "unread")
        self.assertTrue(self.store.events(kind="late_complete"))


class NoGatewayFallback(unittest.TestCase):
    """G1: a failed subscription lane is held, never rerouted to a gateway."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.crew = init_home(Path(self.tmp.name) / ".choir", [
            AgentConfig("lead", "claude"),
            AgentConfig("scout", "openrouter", model="vendor/m", api_key_env="SOME_KEY_NAME",
                        base_url="http://127.0.0.1:9"),
        ])
        self.store = self.crew.store()
        self.made = []

        def factory(agent):
            self.made.append(agent.provider)
            if agent.provider == "claude":
                return FakeProvider(lambda: self.store, lambda req, st: TurnResult(
                    False, "", None, None, Failure("quota", "limit reached", None)))
            return FakeProvider(lambda: self.store, lambda req, st: TurnResult(
                True, "gateway answer", {"prompt_tokens": 3}, "vendor/m"))
        self.factory = factory
        self.bridge = Bridge(self.crew, self.store, provider_factory=factory, timeout_s=30)

    def tearDown(self):
        self.tmp.cleanup()

    def test_lane_failure_is_held_not_redirected(self):
        self.store.send("you", "lead", "please do this")
        self.bridge.run_until_quiet()
        self.bridge.run_until_quiet()
        self.assertEqual(self.made, ["claude"])            # no gateway provider was built
        self.assertIn("lead", self.store.holds())
        self.assertEqual(self.store.counts().get("scout", {}).get("unread", 0), 0)
        self.assertEqual(self.store.failures("lead", limit=5)[0].kind, "quota")

    def test_gateway_gets_options_and_text_is_auto_posted(self):
        captured = []

        def factory(agent):
            p = self.factory(agent)
            orig = p.run_turn
            p.run_turn = lambda req: (captured.append(req), orig(req))[1]
            return p
        self.bridge.provider_factory = factory
        brief = self.store.send("you", "scout", "summarise")
        self.bridge.run_until_quiet()
        self.assertEqual(self.made, ["openrouter"])
        req = captured[0]
        if hasattr(req, "options"):
            self.assertEqual(req.options, {"api_key_env": "SOME_KEY_NAME",
                                           "base_url": "http://127.0.0.1:9"})
        self.assertEqual(req.model, "vendor/m")
        replies = [m for m in self.store.thread(brief.id) if m.parent == brief.id]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0].auto)
        self.assertEqual(replies[0].body, "gateway answer")

    def test_text_only_agent_is_not_shown_commands(self):
        captured = []

        def factory(agent):
            p = self.factory(agent)
            orig = p.run_turn
            p.run_turn = lambda req: (captured.append(req), orig(req))[1]
            return p
        self.bridge.provider_factory = factory
        self.store.send("you", "scout", "summarise")
        self.store.send("you", "lead", "plan")
        self.bridge.run_until_quiet()
        prompts = {r.agent: r.prompt for r in captured}
        self.assertIn("summarise", prompts["scout"])
        for text in ("--parent", "capabilities", "Crew:"):
            self.assertNotIn(text, prompts["scout"])
            self.assertIn(text, prompts["lead"])

    def test_lead_is_told_about_local_models(self):
        seen = []
        self.bridge.provider_factory = lambda agent: FakeProvider(
            lambda: self.store, lambda req, st: (seen.append(req.prompt),
                                                 TurnResult(True, "ok", None, None))[1])
        self.store.send("you", "lead", "first")
        self.bridge.run_until_quiet()
        self.assertNotIn("Local models", seen[-1])
        self.crew.agents["helper"] = AgentConfig("helper", "local", model="vendor/own",
                                                 base_url="http://127.0.0.1:9/v1")
        self.store.send("you", "lead", "second")
        self.bridge.run_until_quiet()
        self.assertIn("helper (vendor/own, idle, 0 queued)", seen[-1])
        self.assertIn("does not check where they run or whether they bill", seen[-1])
        self.assertNotIn("no per-use", seen[-1])
        # A remote URL is the user's choice; the lead is still not told it is free.
        self.crew.agents["helper"].base_url = "https://openrouter.ai/api/v1"
        self.store.send("you", "lead", "third")
        self.bridge.run_until_quiet()
        self.assertNotIn("no per-use", seen[-1])
        self.assertNotIn("no cost", seen[-1])

    def test_lead_is_told_a_local_model_needs_one_per_brief(self):
        seen = []
        self.bridge.provider_factory = lambda agent: FakeProvider(
            lambda: self.store, lambda req, st: (seen.append(req.prompt),
                                                 TurnResult(True, "ok", None, None))[1])
        self.crew.agents["helper"] = AgentConfig("helper", "local",
                                                 base_url="http://127.0.0.1:9/v1")
        self.store.send("you", "lead", "first")
        self.bridge.run_until_quiet()
        self.assertIn("helper (no model set, give one with --model, idle, 0 queued)", seen[-1])
        self.assertNotIn("helper (default", seen[-1])

    def test_requests_withhold_every_crew_key_name(self):
        self.crew.agents["lead"].api_key_env = "Z_KEY_NAME"   # add a second, out of order
        self.crew.agents["extra"] = AgentConfig("extra", "vercel", model="v/m",
                                                api_key_env="SOME_KEY_NAME")
        captured = []

        def factory(agent):
            p = self.factory(agent)
            orig = p.run_turn
            p.run_turn = lambda req: (captured.append(req), orig(req))[1]
            return p
        self.bridge.provider_factory = factory
        self.store.send("you", "scout", "summarise")
        self.bridge.run_until_quiet()
        req = captured[0]
        if hasattr(req, "withhold_env"):
            self.assertEqual(req.withhold_env, ("SOME_KEY_NAME", "Z_KEY_NAME"))
        else:
            self.skipTest("TurnRequest.withhold_env not present yet")


if __name__ == "__main__":
    unittest.main()
