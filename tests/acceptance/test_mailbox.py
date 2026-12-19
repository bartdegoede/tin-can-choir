"""Scenarios 1, 2, 3, 6, 7: delivery, previews, duplicates, targets, one reply."""

from __future__ import annotations

import unittest

from tests.acceptance import (Crew, MSG_ID, call, message_ids_of, requires_cli,
                              requires_store, turn_id_of)


@requires_cli
@requires_store
class BusyRecipientsRegression(Crew):
    """Scenario 1: the predecessor bug (redundant wakes after busy turns)."""

    agents = {"dispatcher": {"provider": "offline"},
              "specialist": {"provider": "offline"},
              **{f"w{i}": {"provider": "offline"} for i in range(1, 10)}}

    def test_nine_results_for_two_busy_agents(self):
        brief_d = self.send("dispatcher", "plan the week", thread="th-main")
        brief_s = self.send("specialist", "check the gauge", thread="th-spec")
        d_turn = self.claim_wake("dispatcher")
        s_turn = self.claim_wake("specialist")
        self.assertIsNotNone(d_turn)
        self.assertIsNotNone(s_turn)
        d1, s1 = turn_id_of(d_turn), turn_id_of(s_turn)
        self.assertEqual(message_ids_of(d_turn), [brief_d])
        self.assertEqual(message_ids_of(s_turn), [brief_s])

        # Inside their running turns, both agents hand work to helpers.
        briefs = {}
        for i in range(1, 9):
            r = self.cli("send", f"w{i}", f"job {i}", "--thread", "th-main",
                         "--parent", brief_d, agent="dispatcher", turn=d1, check=True)
            briefs[i] = MSG_ID.findall(r.stdout)[0]
        r = self.cli("send", "w9", "job 9", "--thread", "th-spec", "--parent", brief_s,
                     agent="specialist", turn=s1, check=True)
        briefs[9] = MSG_ID.findall(r.stdout)[0]

        # Helpers reply (outside any turn of the busy agents).
        results = {}
        for i, b in briefs.items():
            r = self.cli("reply", b, f"answer {i}", agent=f"w{i}", check=True)
            ids = [x for x in MSG_ID.findall(r.stdout) if x != b]
            self.assertTrue(ids, f"reply printed no new id: {r.stdout!r}")
            results[i] = ids[0]

        # Still busy: no second wake while the lease is live.
        self.assertIsNone(self.claim_wake("dispatcher"))
        self.assertIsNone(self.claim_wake("specialist"))

        # Dispatcher fully reads four results inside its turn; specialist its one.
        for i in (1, 2, 3, 4):
            self.cli("read", results[i], agent="dispatcher", turn=d1, check=True)
        self.cli("read", results[9], agent="specialist", turn=s1, check=True)

        self.complete_turn(d1, "dispatcher done")
        self.complete_turn(s1, "specialist done")

        # Specialist: zero redundant turns.
        self.assertIsNone(self.claim_wake("specialist"))
        self.assertEqual(len(self.turns("specialist")), 1)

        # Dispatcher: exactly one consolidated wake with the four unread.
        wake = self.claim_wake("dispatcher")
        self.assertIsNotNone(wake, "dispatcher was not woken for unread results")
        self.assertEqual(sorted(message_ids_of(wake)),
                         sorted(results[i] for i in (5, 6, 7, 8)))
        self.assertIsNone(self.claim_wake("dispatcher"), "second wake while first is running")
        self.assertEqual(len(self.turns("dispatcher")), 2)

        for i in (1, 2, 3, 4, 9):
            self.assertEqual(self.delivery(results[i])["state"], "done", f"result {i}")

        # Nine independent, correlated records.
        self.assertEqual(len(set(results.values())), 9)
        for i, rid in results.items():
            m = self.message(rid)
            b = self.message(briefs[i])
            self.assertEqual(m["kind"], "result")
            self.assertEqual(m["parent"], briefs[i])
            self.assertEqual(m["thread"], b["thread"])
            self.assertEqual(m["thread"], "th-main" if i <= 8 else "th-spec")
            self.assertEqual(m["recipient"], "dispatcher" if i <= 8 else "specialist")
            self.assertEqual(m["sender"], f"w{i}")
            out = self.cli("read", rid, check=True).stdout
            self.assertIn(f"answer {i}", out)
            chain = self.cli("thread", rid, check=True).stdout
            self.assertIn(briefs[i], chain)
            self.assertIn(rid, chain)


@requires_cli
@requires_store
class PreviewsAndReads(Crew):
    """Scenario 2: previews and partial/failed reads never swallow results."""

    agents = {"lead": {"provider": "offline"}, "other": {"provider": "offline"}}

    def test_inbox_preview_changes_nothing(self):
        ids = [self.send("lead", f"note {i} " + "x" * 400) for i in range(3)]
        before = [self.delivery(i) for i in ids]
        for _ in range(3):
            self.cli("inbox", "lead", check=True)
            self.cli("inbox", check=True)
            self.cli("inbox", "lead", agent="lead", check=True)
        self.assertEqual([self.delivery(i) for i in ids], before)
        self.assertTrue(all(d["state"] == "unread" for d in before))
        wake = self.claim_wake("lead")
        self.assertEqual(message_ids_of(wake), ids[:1])
        self.assertTrue(all(self.delivery(i)["state"] == "unread" for i in ids[1:]))

    def test_preview_during_turn_does_not_count_as_pickup(self):
        self.send("lead", "first")
        t = turn_id_of(self.claim_wake("lead"))
        late = self.send("lead", "arrives mid-turn")
        self.cli("inbox", "lead", agent="lead", turn=t, check=True)
        self.complete_turn(t)
        self.assertEqual(self.delivery(late)["state"], "unread")
        self.assertEqual(message_ids_of(self.claim_wake("lead")), [late])

    def test_reads_that_do_not_count(self):
        mid = self.send("lead", "for lead only")
        self.send("other", "keep other busy")
        other_turn = turn_id_of(self.claim_wake("other"))
        before = self.delivery(mid)

        self.cli("read", mid)                                   # operator, no turn
        self.cli("read", mid, agent="lead")                     # recipient, no turn
        self.cli("read", mid, agent="lead", turn="t_doesnotexist")  # bogus turn
        self.cli("read", mid, agent="other", turn=other_turn)   # not the recipient
        bad = self.cli("read", "m_doesnotexist", agent="lead")  # missing id
        self.assertNotEqual(bad.returncode, 0)

        self.assertEqual(self.delivery(mid), before)
        self.complete_turn(other_turn)
        self.assertEqual(self.delivery(mid)["state"], "unread")
        self.assertEqual(message_ids_of(self.claim_wake("lead")), [mid])

    def test_read_with_another_agents_turn_id(self):
        mid = self.send("lead", "for lead")
        self.send("other", "busy")
        other_turn = turn_id_of(self.claim_wake("other"))
        self.cli("read", mid, agent="lead", turn=other_turn)
        self.complete_turn(other_turn)
        self.assertEqual(self.delivery(mid)["state"], "unread")

    def test_read_then_failed_turn_returns_message(self):
        self.send("lead", "start")
        t = turn_id_of(self.claim_wake("lead"))
        late = self.send("lead", "picked up then crashed")
        self.cli("read", late, agent="lead", turn=t, check=True)
        self.fail_turn(t, "crash", "synthetic crash")
        self.assertEqual(self.delivery(late)["state"], "unread")
        self.assertGreaterEqual(self.delivery(late)["attempts"], 1)


@requires_cli
@requires_store
class DuplicateSends(Crew):
    """Scenario 3: same (sender, idempotency key) delivers once."""

    agents = {"lead": {"provider": "offline"}, "helper": {"provider": "offline"}}

    def test_same_key_same_sender(self):
        a = self.send("lead", "pay the band", key="k-1")
        b = self.send("lead", "pay the band", key="k-1")
        c = self.cli("send", "lead", "different body, same key", "--key", "k-1")
        self.assertEqual(a, b)
        self.assertNotEqual(c.returncode, 0)
        self.assertEqual(len(self.messages_to("lead")), 1)
        self.assertEqual(self.message(a)["body"], "pay the band")
        self.delivery(a)  # exactly one
        self.assertEqual(message_ids_of(self.claim_wake("lead")), [a])

    def test_same_key_other_sender_is_distinct(self):
        a = self.send("lead", "hello", frm="you", key="k-2")
        b = self.send("lead", "hello", frm="helper", key="k-2")
        self.assertNotEqual(a, b)
        self.assertEqual(len(self.messages_to("lead")), 2)


@requires_cli
@requires_store
class Targets(Crew):
    """Scenario 6: missing and ambiguous targets are rejected, no fallback."""

    agents = {"lead": {"provider": "offline"},
              "Scout": {"provider": "offline"},
              "scout": {"provider": "offline"}}

    def assertNothingSent(self):
        self.assertEqual(self.rows("message"), [])
        self.assertEqual(self.rows("delivery"), [])

    def test_unknown_cli(self):
        r = self.cli("send", "leda", "hello")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("lead", r.stdout + r.stderr, "no suggestion offered")
        self.assertNothingSent()

    def test_ambiguous_cli(self):
        r = self.cli("send", "SCOUT", "hello")
        self.assertNotEqual(r.returncode, 0)
        self.assertRegex((r.stdout + r.stderr).lower(), r"ambiguous|more than one|matches")
        self.assertNothingSent()

    def test_case_mismatch_is_not_fuzzy_routed(self):
        r = self.cli("send", "LEAD", "hello")
        self.assertNotEqual(r.returncode, 0, "case-insensitive match routed silently")
        self.assertNothingSent()

    def test_store_exceptions(self):
        with self.assertRaises(Exception) as cm:
            call(self.store, "send", sender="you", recipient="nobody", body="hi")
        self.assertEqual(type(cm.exception).__name__, "UnknownRecipient")
        with self.assertRaises(Exception) as cm:
            call(self.store, "send", sender="you", recipient="SCOUT", body="hi")
        self.assertEqual(type(cm.exception).__name__, "AmbiguousRecipient")
        self.assertNothingSent()


@requires_cli
@requires_store
class OneReturnPerBrief(Crew):
    """Scenario 7 (and rule 8)."""

    agents = {"lead": {"provider": "offline"}}

    def results_for(self, brief):
        return [m for m in self.rows("message", "parent=?", (brief,)) if m["kind"] == "result"]

    def test_offline_bridge_replies_once(self):
        b = self.send("lead", "say hello", thread="th-1")
        self.cli("run", "--once", check=True)
        self.cli("run", "--once", check=True)
        rs = self.results_for(b)
        self.assertEqual(len(rs), 1, rs)
        self.assertEqual(rs[0]["recipient"], "you")
        self.assertEqual(rs[0]["thread"], "th-1")
        self.assertEqual(len(self.turns("lead")), 1, "second run started a redundant turn")

    def test_explicit_reply_then_ok_no_auto_reply(self):
        b = self.send("lead", "brief")
        t = turn_id_of(self.claim_wake("lead"))
        self.cli("reply", b, "explicit answer", agent="lead", turn=t, check=True)
        self.complete_turn(t, "provider final text")
        rs = self.results_for(b)
        self.assertEqual(len(rs), 1, rs)
        self.assertIn("explicit answer", rs[0]["body"])

    def test_auto_reply_only_for_unanswered_briefs(self):
        b1 = self.send("lead", "one")
        b2 = self.send("lead", "two")
        t = turn_id_of(self.claim_wake("lead"))
        self.cli("reply", b1, "answered one", agent="lead", turn=t, check=True)
        self.complete_turn(t, "final text")
        self.assertEqual(len(self.results_for(b1)), 1)
        self.assertFalse(self.results_for(b2))
        self.complete_turn(turn_id_of(self.claim_wake("lead")), "second answer")
        auto = self.results_for(b2)
        self.assertEqual(len(auto), 1)
        self.assertIn("second answer", auto[0]["body"])

    def test_second_explicit_reply_does_not_duplicate(self):
        b = self.send("lead", "brief")
        self.cli("reply", b, "first", agent="lead", check=True)
        self.cli("reply", b, "second", agent="lead")
        self.assertEqual(len(self.results_for(b)), 1,
                         "two result messages for one brief")


if __name__ == "__main__":
    unittest.main()
