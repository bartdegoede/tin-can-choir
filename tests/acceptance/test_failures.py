"""Scenarios 4 and 5: lost acknowledgment, quota and other holding failures."""

from __future__ import annotations

import unittest

from tests.acceptance import (Crew, message_ids_of, requires_cli, requires_store,
                              turn_id_of)


@requires_cli
@requires_store
class LostAcknowledgment(Crew):
    """Scenario 4 / rule 7."""

    agents = {"lead": {"provider": "offline"}}

    def test_expired_lease_returns_work_and_rejects_late_completion(self):
        b = self.send("lead", "long job")
        t1 = turn_id_of(self.claim_wake("lead"))
        self.age_lease(t1)

        t2_obj = self.claim_wake("lead")
        self.assertIsNotNone(t2_obj, "work not returned after expired lease")
        self.assertIn(b, message_ids_of(t2_obj))
        t2 = turn_id_of(t2_obj)
        self.assertNotEqual(t1, t2)
        self.assertEqual(self.rows("turn", "id=?", (t1,))[0]["state"], "expired")
        self.assertGreaterEqual(self.delivery(b)["attempts"], 1)
        self.assertTrue(any(f["turn_id"] == t1 for f in self.failures("lead")),
                        "no failure record for expired turn")
        notices = [m for m in self.messages_to("you", "notice") if t1 in m["body"]]
        self.assertTrue(notices, "brief sender got no notice naming the expired turn")

        # The late completion of the expired turn must be rejected and recorded.
        failures_before = len(self.failures())
        try:
            ret = self.complete_turn(t1, "late text")
        except Exception:
            ret = False
        self.assertFalse(ret, "late complete_turn was accepted")
        self.assertEqual(self.rows("turn", "id=?", (t1,))[0]["state"], "expired")
        self.assertEqual(self.delivery(b)["state"], "in_turn")
        self.assertEqual(self.delivery(b)["turn_id"], t2)
        self.assertEqual([m for m in self.rows("message", "parent=?", (b,))
                          if m["kind"] == "result"], [], "late text was posted as a reply")
        status = self.cli("status", check=True).stdout
        recorded = len(self.failures()) > failures_before or t1 in status
        self.assertTrue(recorded, "late completion not recorded anywhere visible")

    def test_dead_lease_visible_in_status_before_any_sweep(self):
        self.send("lead", "job")
        t1 = turn_id_of(self.claim_wake("lead"))
        self.age_lease(t1)
        status = self.cli("status", check=True).stdout.lower()
        self.assertRegex(status, r"expired|stale|lapsed|lost",
                         "a turn whose lease ran out still reads as plainly running")

    def test_bridge_recovers_expired_turn(self):
        b = self.send("lead", "job")
        t1 = turn_id_of(self.claim_wake("lead"))
        self.age_lease(t1)
        self.cli("run", "--once", check=True)
        self.assertEqual(self.rows("turn", "id=?", (t1,))[0]["state"], "expired")
        results = [m for m in self.rows("message", "parent=?", (b,)) if m["kind"] == "result"]
        self.assertEqual(len(results), 1)


@requires_cli
@requires_store
class QuotaHold(Crew):
    """Scenario 5 / rule 6."""

    agents = {"lead": {"provider": "offline", "model": "synthetic-model-a", "effort": "low"},
              "spare": {"provider": "offline"}}

    def hold_with(self, kind, reset_at="2099-01-01T00:00:00+00:00"):
        crew_before = (self.home / "crew.toml").read_bytes()
        b = self.send("lead", f"brief for {kind}")
        t1 = turn_id_of(self.claim_wake("lead"))
        self.fail_turn(t1, kind, f"synthetic {kind}", reset_at)
        return b, t1, crew_before

    def test_quota_notice_hold_resume(self):
        b, t1, crew_before = self.hold_with("quota")

        notices = self.messages_to("you", "notice")
        self.assertEqual(len(notices), 1, notices)
        self.assertIn("quota", notices[0]["body"].lower())
        self.assertIn(t1, notices[0]["body"])
        self.assertEqual(self.rows("turn", "id=?", (t1,))[0]["state"], "failed")
        f = [f for f in self.failures("lead") if f["turn_id"] == t1]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["kind"], "quota")
        self.assertIsNotNone(f[0]["reset_at"])
        self.assertEqual(self.delivery(b)["state"], "unread")
        self.assertEqual(self.delivery(b)["attempts"], 1)

        status = self.cli("status", check=True).stdout.lower()
        self.assertIn("held", status)
        self.assertIn("quota", status)

        for _ in range(2):
            self.cli("run", "--once", check=True)
        self.assertEqual(len(self.turns("lead")), 1, "silent retry of a held agent")
        self.assertEqual(self.turns("spare"), [], "work rerouted to another agent")
        self.assertEqual(self.messages_to("spare"), [], "work rerouted to another agent")
        self.assertEqual((self.home / "crew.toml").read_bytes(), crew_before)

        self.cli("resume", "lead", check=True)
        self.cli("run", "--once", check=True)
        turns = self.turns("lead")
        self.assertEqual(len(turns), 2)
        # "offline" is what the offline provider reports; anything else would
        # be a substitution.
        self.assertIn(turns[-1]["model"], (None, "synthetic-model-a", "offline"),
                      "model substituted after failure")
        self.assertEqual(self.delivery(b)["state"], "done")
        self.assertEqual((self.home / "crew.toml").read_bytes(), crew_before)

    def test_reset_time_passing_alone_does_not_resume(self):
        b, t1, _ = self.hold_with("quota", reset_at="2000-01-01T00:00:00+00:00")
        self.cli("run", "--once", check=True)
        self.assertEqual(len(self.turns("lead")), 1)
        self.assertEqual(self.delivery(b)["state"], "unread")

    def test_other_holding_kinds(self):
        for kind in ("auth", "missing_cli", "unsupported"):
            with self.subTest(kind=kind):
                n_before = len(self.turns("lead"))
                b, t1, _ = self.hold_with(kind, reset_at=None)
                self.cli("run", "--once", check=True)
                self.assertEqual(len(self.turns("lead")), n_before + 1, f"{kind} retried")
                self.assertTrue(any(kind in m["body"] and t1 in m["body"]
                                    for m in self.messages_to("you", "notice")))
                self.cli("resume", "lead", check=True)
                self.cli("run", "--once", check=True)
                self.assertEqual(self.delivery(b)["state"], "done")

    def test_unknown_agent_resume_rejected(self):
        r = self.cli("resume", "nobody")
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
