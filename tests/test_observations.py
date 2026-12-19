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
