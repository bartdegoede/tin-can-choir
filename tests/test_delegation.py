"""A lead delegates, is woken by the result or a failure notice, and answers the original."""
import unittest

from choir.board import render_text, snapshot
from choir.providers.base import Failure, TurnResult, parse_messages
from choir.crew import AgentConfig, init_home
from choir.bridge import Bridge

from tests.test_bridge import FakeProvider

import tempfile
from pathlib import Path

GOAL = ("Plan the fundraiser flyer.\nKeep it to one page, list the pickup times, "
        "and have someone check the prices before we print.")


class DelegationCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.crew = init_home(Path(self.tmp.name) / ".choir", [
            AgentConfig("lead", "offline"),
            AgentConfig("reviewer", "offline"),
            AgentConfig("helper", "offline"),
        ])
        self.store = self.crew.store()
        self.provider = FakeProvider(lambda: self.store)
        self.bridge = Bridge(self.crew, self.store, provider_factory=lambda a: self.provider,
                             timeout_s=30)
        self.root = self.store.send("you", "lead", GOAL)

    def tearDown(self):
        self.tmp.cleanup()

    def results_to_you(self):
        return [m for m in self.store.thread(self.root.id)
                if m.kind == "result" and m.recipient == "you"]


class Store(DelegationCase):
    def run_lead_turn(self, delegate: bool):
        turn = self.store.claim_wake("lead")
        if delegate:
            self.store.send("lead", "reviewer", "check prices", parent=self.root.id)
        return self.store.complete_turn(turn.id, "waiting on reviewer")

    def test_delegated_brief_left_open_and_done(self):
        out = self.run_lead_turn(delegate=True)
        self.assertEqual(out.auto_replies, [])
        self.assertEqual(out.left_open, [self.root.id])
        self.assertIsNone(self.store.result_for(self.root.id))
        self.assertEqual(self.store.get(self.root.id).state, "done")   # not unread, not busy
        self.assertIsNone(self.store.running_turn("lead"))
        self.assertEqual([m.id for m in self.store.open_briefs("lead")], [self.root.id])
        self.assertEqual(self.store.events(kind="left_open")[0]["agent"], "lead")

    def test_plain_brief_still_auto_answered(self):
        out = self.run_lead_turn(delegate=False)
        self.assertEqual([r.body for r in out.auto_replies], ["waiting on reviewer"])
        self.assertEqual(self.store.open_briefs(), [])

    def test_note_to_someone_else_does_not_keep_it_open(self):
        turn = self.store.claim_wake("lead")
        self.store.send("lead", "reviewer", "fyi", kind="note", parent=self.root.id)
        out = self.store.complete_turn(turn.id, "done")
        self.assertEqual(len(out.auto_replies), 1)

    def test_original_for_walks_up_from_result(self):
        self.store.claim_wake("lead")
        child = self.store.send("lead", "reviewer", "check prices", parent=self.root.id)
        res = self.store.reply(child.id, "reviewer", "prices ok")
        self.assertEqual(self.store.original_for(res.id, "lead").id, self.root.id)
        self.assertIsNone(self.store.original_for(res.id, "helper"))

    def test_status_shows_open_brief(self):
        self.run_lead_turn(delegate=True)
        snap = snapshot(self.crew, self.store)
        self.assertEqual(snap["open_briefs"][0]["id"], self.root.id)
        self.assertEqual(snap["open_briefs"][0]["asked"], ["reviewer"])
        self.assertIn("Waiting for a final reply", render_text(snap))


class Flow(DelegationCase):
    def lead_behaviour(self, on_wake):
        """Lead delegates on its first turn; ``on_wake(req, store)`` handles later wakes."""
        def act(req, store):
            if req.agent != "lead":
                return TurnResult(True, "prices are right; pickup 4-6pm is fine", None, None)
            msgs = parse_messages(req.prompt)
            if any(m["id"] == self.root.id for m in msgs):
                store.send("lead", "reviewer", "check the prices", parent=self.root.id)
                return TurnResult(True, "Asked reviewer; waiting.", None, None)
            return on_wake(req, store)
        return act

    def test_three_turn_happy_path(self):
        prompts = []

        def final(req, store):
            prompts.append(req.prompt)
            store.reply(self.root.id, "lead", "Flyer plan: one page, pickup 4-6pm, prices checked.")
            return TurnResult(True, "sent the final answer", None, None)
        self.provider.behaviour = self.lead_behaviour(final)
        self.bridge.run_until_quiet()
        self.assertEqual([c.agent for c in self.provider.calls], ["lead", "reviewer", "lead"])
        # The wake for the result carries the original, in full, and the exact reply command.
        p = prompts[0]
        self.assertIn(self.root.id, p)
        self.assertIn(GOAL, p)
        self.assertIn(f"reply {self.root.id}", p)
        self.assertIn("answered by", p)
        # Exactly one answer to the original, and it is the final one, not "waiting".
        results = self.results_to_you()
        self.assertEqual([r.body for r in results],
                         ["Flyer plan: one page, pickup 4-6pm, prices checked."])
        self.assertFalse(results[0].auto)
        self.assertEqual(self.store.open_briefs(), [])
        self.assertEqual(self.bridge.run_until_quiet(), 0)      # quiet, no loop

    def test_child_quota_notice_wakes_lead_with_original(self):
        prompts = []

        def after_notice(req, store):
            prompts.append(req.prompt)
            store.reply(self.root.id, "lead", "Draft attached; prices not yet checked.")
            return TurnResult(True, "replied with what I have", None, None)
        lead = self.lead_behaviour(after_notice)

        def act(req, store):
            if req.agent == "reviewer":
                return TurnResult(False, "", None, None,
                                  Failure("quota", "usage limit reached", "2026-12-20T00:00:00Z"))
            return lead(req, store)
        self.provider.behaviour = act
        self.bridge.run_until_quiet()
        self.assertEqual([c.agent for c in self.provider.calls], ["lead", "reviewer", "lead"])
        p = prompts[0]
        self.assertIn("kind=notice", p)
        self.assertIn(GOAL, p)
        self.assertIn(f"reply {self.root.id}", p)
        self.assertIn("failure notice", p)
        self.assertIn("nothing is rerouted", p)
        self.assertEqual([r.body for r in self.results_to_you()],
                         ["Draft attached; prices not yet checked."])
        self.assertIn("reviewer", self.store.holds())          # no retry elsewhere

    def test_lead_may_keep_waiting_without_loop(self):
        def still_waiting(req, store):
            return TurnResult(True, "I will wait for one more opinion.", None, None)
        self.provider.behaviour = self.lead_behaviour(still_waiting)
        self.bridge.run_until_quiet()
        self.assertEqual(self.results_to_you(), [])             # turn text is not posted
        self.assertEqual([m.id for m in self.store.open_briefs()], [self.root.id])
        self.assertEqual(self.bridge.run_until_quiet(), 0)
        # The lead can still answer explicitly later.
        self.store.reply(self.root.id, "lead", "final")
        self.assertEqual(len(self.results_to_you()), 1)

    def test_nudge_note_from_you_brings_back_original(self):
        turn = self.store.claim_wake("lead")
        self.store.send("lead", "reviewer", "check prices", parent=self.root.id)
        self.store.complete_turn(turn.id, "waiting")
        self.store.send("you", "lead", "Please send your final answer now.", kind="note",
                        parent=self.root.id)

        def answer(req, store):
            if req.agent == "lead":
                store.reply(self.root.id, "lead", "final without the review")
            return TurnResult(True, "ok", None, None)
        self.provider.behaviour = answer
        lead_turn = self.store.claim_wake("lead")
        self.bridge.run_turn(self.crew.agents["lead"], lead_turn)
        p = self.provider.calls[0].prompt
        self.assertIn(GOAL, p)
        self.assertIn(f"reply {self.root.id}", p)
        self.assertEqual([r.body for r in self.results_to_you()], ["final without the review"])

    def test_results_batched_into_one_wake_with_one_context(self):
        turn = self.store.claim_wake("lead")
        a = self.store.send("lead", "reviewer", "check prices", parent=self.root.id)
        b = self.store.send("lead", "helper", "check times", parent=self.root.id)
        self.store.complete_turn(turn.id, "waiting")
        for child, who in ((a, "reviewer"), (b, "helper")):
            t = self.store.claim_wake(who)
            self.store.complete_turn(t.id, f"{who} says ok")
        self.provider.behaviour = lambda req, store: TurnResult(True, "noted", None, None)
        self.bridge.run_until_quiet()
        self.assertEqual([c.agent for c in self.provider.calls], ["lead"])
        p = self.provider.calls[0].prompt
        self.assertEqual(len(parse_messages(p)), 2)            # both results, one turn
        self.assertEqual(p.count(f"Original brief {self.root.id}"), 1)
        self.assertEqual(p.count(GOAL), 1)
        self.assertIn(a.id, p)
        self.assertIn(b.id, p)

    def test_long_previous_result_has_tail_and_retrieval_path(self):
        turn = self.store.claim_wake("lead")
        a = self.store.send("lead", "reviewer", "first", parent=self.root.id)
        b = self.store.send("lead", "helper", "x" * 300 + "FULL_ASSIGNMENT", parent=self.root.id)
        self.store.complete_turn(turn.id, "waiting")
        result = self.store.reply(a.id, "reviewer", "start" + "z" * 7000 + "EXCEPTION_AT_END")
        self.store.complete_turn(self.store.claim_wake("lead").id, "waiting")
        self.store.reply(b.id, "helper", "answer")
        prompt = self.bridge._prompt("lead", self.store.claim_wake("lead").message_ids)
        for text in (GOAL, "FULL_ASSIGNMENT", "EXCEPTION_AT_END", "middle omitted",
                     "read " + result.id):
            self.assertIn(text, prompt)
        self.assertNotIn("z" * 5000, prompt)

    def test_fresh_brief_has_no_delegation_context(self):
        self.bridge.run_until_quiet()
        self.assertNotIn("Work you delegated", self.provider.calls[0].prompt)
        self.assertEqual([r.body for r in self.results_to_you()], ["fine"])


if __name__ == "__main__":
    unittest.main()
