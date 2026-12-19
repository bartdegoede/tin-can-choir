"""The exported board uses store data without processing any messages."""
import tempfile
import unittest
from pathlib import Path

from choir.board import render_html, snapshot
from choir.crew import AgentConfig, init_home


class BoardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.crew = init_home(Path(tmp.name) / ".choir", [
            AgentConfig("lead", "claude", model="configured-model", effort="high"),
            AgentConfig("reviewer", "codex"),
        ])
        self.store = self.crew.store()

    def page(self):
        return render_html(snapshot(self.crew, self.store))

    def test_requested_settings_and_reported_history_are_separate(self):
        s = self.store
        s.send("you", "lead", "go", model="requested", effort="low")
        t = s.claim_wake("lead", provider="claude")
        before = snapshot(self.crew, s)
        self.assertEqual(before["agents"][0]["requested"], dict(model="requested", effort="low"))
        self.assertEqual(before["model_history"], [])
        self.assertIn("Requested for this turn", render_html(before))
        s.complete_turn(t.id, "done", model="reported")
        s.send("you", "lead", "another", model="unknown")
        s.fail_turn(s.claim_wake("lead", provider="claude").id, "quota", "no capacity")
        after = snapshot(self.crew, s)
        self.assertEqual(after["agents"][0]["model"], "configured-model")
        totals = {r["model"]: r for r in after["model_history"]}
        self.assertEqual(set(totals), {"reported", None})
        self.assertEqual(totals["reported"]["ok"], 1)
        self.assertEqual(totals[None]["failed"], 1)

    def test_empty_board_shows_configuration_and_no_attention_banner(self):
        page = self.page()
        for value in ("configured-model", "high", "Default", "No turns yet", "0 <span>of 2"):
            self.assertIn(value, page)
        self.assertNotIn("Needs attention", page)
        self.assertNotIn("<script", page)
        self.assertNotIn("<link", page)

    def test_counts_messages_separately_from_agents_and_pending_replies(self):
        s = self.store
        root = s.send("you", "lead", "private task")
        turn = s.claim_wake("lead")
        s.send("lead", "reviewer", "private review", parent=root.id)
        s.complete_turn(turn.id, "waiting", usage={"input_tokens": 2010}, model="observed-model")
        s.claim_wake("reviewer")
        s.send("you", "reviewer", "private follow-up")
        s.send("you", "reviewer", "one more")
        before = s.counts()
        page = self.page()
        self.assertEqual(before, s.counts())
        for value in ("1 <span>of 2", "Queued messages</dt><dd>2", "Pending replies</dt><dd>1",
                      "0 <span>unread", "choir thread " + root.id, "2,010 input",
                      "observed-model", "configured-model"):
            self.assertIn(value, page)
        self.assertNotIn("private task", page)
        self.assertNotIn("private review", page)

    def test_failure_is_history_after_resume_and_details_are_escaped(self):
        s = self.store
        s.send("you", "lead", "test")
        t = s.claim_wake("lead")
        s.fail_turn(t.id, "quota", "<script>test</script>", reset_at="2026-12-20T08:30:00Z")
        page = self.page()
        for value in ("Needs attention", "choir resume lead", "08:30:00 UTC", "&lt;script&gt;"):
            self.assertIn(value, page)
        self.assertNotIn("<script>", page)
        s.resume("lead")
        page = self.page()
        self.assertNotIn("Needs attention", page)
        self.assertIn("quota", page)

    def test_expired_turn_is_not_counted_or_labeled_running(self):
        s = self.store
        s.send("you", "lead", "test")
        s.claim_wake("lead", lease_s=-1)
        page = self.page()
        self.assertIn("0 <span>of 2", page)
        self.assertIn("Lease expired", page)
        self.assertNotIn(">Running</span>", page)
        self.assertIsNotNone(s.running_turn("lead"))
