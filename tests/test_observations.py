import argparse
import tempfile
import unittest
from pathlib import Path

from choir.crew import init_home, AgentConfig
from choir.observations import add_commands, briefing, report, work
from choir.store import ChoirError


class Observations(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.s = init_home(root / ".choir", [AgentConfig(n, "offline")
                          for n in ("lead", "helper", "review")]).store()
        self.parser = argparse.ArgumentParser()
        add_commands(self.parser.add_subparsers())
        self.msg = self.s.send("lead", "helper", "private brief", model="selected", effort="low")

    def read(self, *args):
        with self.s._db() as db:
            return work(db, self.parser.parse_args(["work", *args]))

    def record(self, *args):
        with self.s._tx() as db:
            return report(db, self.parser.parse_args(["report", self.msg.id, *args]), "review")

    def test_evidence_is_advisory_and_does_not_ack_or_wake(self):
        self.record("--task", "testing", "--outcome", "needs review", "--evidence", "trace 3")
        self.assertEqual(self.s.has_unread(), {"helper"})
        row, = self.read("--open", "--task", "testing")["assignments"]
        self.assertGreaterEqual(row["age_s"], 0)
        self.assertEqual(row["reports"][0]["reporter"], "review")
        self.assertIsNone(row["result"])
        with self.s._db() as db:
            summary = briefing(db, "lead")
            self.assertIn("needs review", summary)
            self.assertNotIn("private brief", summary)
            self.assertEqual(briefing(db, "review"), "")
        with self.assertRaises(ChoirError):
            self.record("--related", "unknown")

    def test_legacy_mail_has_no_inferred_age_or_outcome(self):
        with self.s._tx() as db:
            db.execute("UPDATE messages SET kind='note',created_at=''")
        row, = self.read()["assignments"]
        self.assertIsNone(row["age_s"])
        self.assertEqual(row["reports"], [])
        self.assertEqual(self.read("--open")["assignments"], [])

    def test_retry_correction_and_usage_are_distinct(self):
        self.s.fail_turn(self.s.claim_wake("helper").id, "crash", "interruption")
        self.s.complete_turn(self.s.claim_wake("helper").id, "reply", model="reported",
                             usage={"output_tokens": 12})
        self.assertEqual(self.read("--open")["assignments"], [])
        other = self.s.send("lead", "review", "check again")
        self.record("--related", other.id, "--outcome", "correction", "--evidence", "check 2")
        self.record("--outcome", "accepted")
        row, = self.read("--id", self.msg.id)["assignments"]
        self.assertEqual([r["outcome"] for r in row["reports"]], ["correction", "accepted"])
        self.assertEqual(row["requested_model"], "selected")
        self.assertEqual(row["requested_effort"], "low")
        self.assertEqual(row["runs"][1]["model"], "reported")
        self.assertEqual(row["runs"][1]["usage"]["output_tokens"], 12)
        self.assertEqual(row["failed_runs"], 1)
        self.assertEqual(row["runs"][0]["failure"], "crash")
        self.assertGreaterEqual(row["time_to_reply_s"], 0)
        self.assertEqual(self.read("--id", other.id)["assignments"][0]["linked_from"], [self.msg.id])
        self.assertTrue(self.read("--limit", "1")["more"])
        self.assertEqual(self.read("--offset", "1")["assignments"][0]["id"], self.msg.id)

    def assess(self, task="review", outcome="accepted", reporter="lead"):
        args = self.parser.parse_args(["report", self.msg.id, "--task", task,
                                       "--outcome", outcome, "--evidence", "private trace"])
        with self.s._tx() as db:
            report(db, args, reporter)

    def memory(self, **options):
        from choir.observations import memory
        with self.s._db() as db:
            return memory(db, **options)

    def test_only_commissioner_after_result_and_actual_run(self):
        self.assess(outcome="planned")
        self.s.fail_turn(self.s.claim_wake("helper", provider="gateway").id, "crash", "retry")
        turn = self.s.claim_wake("helper", provider="gateway")
        self.s.complete_turn(turn.id, "private reply", model="actual",
                             usage={"input_tokens": 12, "raw": "private metadata"})
        self.assess(reporter="helper")
        self.assertEqual(self.memory(), [])
        unread = self.s.has_unread()
        self.assess()
        self.assess(task="testing", outcome="required edits")
        row, = self.memory(task="testing", model="actual")
        self.assertEqual(self.memory(), [row])
        self.assertEqual(row["id"], self.msg.id)
        self.assertEqual(row["outcome"], "required edits")
        self.assertEqual(row["usage"], {"input_tokens": 12})
        self.assertEqual(row["requested_effort"], "low")
        self.assertEqual(row["provider"], "gateway")
        self.assertGreaterEqual(row["time_to_reply_s"], 0)
        self.assertNotIn("private", str(row))
        self.assertEqual(self.memory(task="review"), [])
        self.assertEqual(self.memory(model="selected"), [])
        self.assertEqual(self.s.has_unread(), unread)
        self.assertEqual(len(self.read("--id", self.msg.id)["assignments"][0]["reports"]), 4)

    def test_no_fallback_to_requested_model_or_unrelated_receipt(self):
        self.s.complete_turn(self.s.claim_wake("helper", provider="codex").id, "ok")
        self.assess()
        self.assertEqual(self.memory(receipts=[dict(id=self.msg.id, model="wrong",
                                                    provider="other", code=0)]), [])

    def test_delegated_reply_does_not_grade_the_first_model(self):
        turn = self.s.claim_wake("helper", provider="claude")
        self.s.send("helper", "review", "please check", parent=self.msg.id)
        self.s.complete_turn(turn.id, "waiting", model="first")
        self.s.reply(self.msg.id, "helper", "finished")
        self.assess()
        self.assertEqual(self.memory(), [])

    def test_listener_skips_ambiguous_successes(self):
        self.s.reply(self.msg.id, "helper", "finished")
        self.assess()
        run = dict(id=self.msg.id, model="actual", provider="tool", code=0)
        self.assertEqual(self.memory(receipts=[run, run]), [])
        self.assertEqual(self.memory(receipts=[dict(run, code=1)]), [])
        self.assertEqual(self.memory(receipts=[run])[0]["model"], "actual")

    def test_assessments_do_not_expose_a_key_echoed_as_model(self):
        from unittest.mock import patch
        agent = AgentConfig("helper", "gateway", api_key_env="TEST_GATEWAY_KEY")
        turn = self.s.claim_wake("helper", provider="gateway")
        self.s.complete_turn(turn.id, "ok", model="example/private-value")
        self.assess()
        with patch.dict("os.environ", TEST_GATEWAY_KEY="private-value"):
            self.assertEqual(self.memory(agents=[agent]), [])
