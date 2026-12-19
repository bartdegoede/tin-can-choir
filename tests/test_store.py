"""Rules 1-8 of docs/architecture.md, tested directly on the store."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from choir.store import (MAX_ATTEMPTS, SYSTEM, AlreadyAnswered, AmbiguousRecipient,
                         ChoirError, NotFound, Store, TurnClosed, UnknownRecipient, redact)


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class StoreCase(unittest.TestCase):
    agents = ("dispatcher", "specialist", "builder")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.store = Store(Path(self.tmp.name) / "choir.db", self.agents, clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self):
        self.clock.advance(seconds=1)

    def state(self, mid):
        return self.store.get(mid).state


class PredecessorRegression(StoreCase):
    """(a) Results already read during a finished turn must not wake the agent again."""

    def test_busy_dispatcher_and_specialist(self):
        s = self.store
        root = s.send("you", "dispatcher", "Plan the porch repair.", key="root")
        self.tick()
        d_turn = s.claim_wake("dispatcher")
        self.assertEqual(d_turn.message_ids, [root.id])

        # The dispatcher hands out work, the specialist takes its brief.
        brief_s = s.send("dispatcher", "specialist", "Price the lumber.", parent=root.id)
        self.tick()
        s_turn = s.claim_wake("specialist")
        self.assertEqual(s_turn.message_ids, [brief_s.id])

        # While the dispatcher's turn runs, 8 replies arrive for it.
        # The first is the specialist's one result for its brief.
        replies = [s.reply(brief_s.id, "specialist", "Lumber is 212 dollars.")]
        for i in range(1, 8):
            self.tick()
            sender = "builder" if i % 2 else "specialist"
            replies.append(s.send(sender, "dispatcher", f"finding {i}", kind="note",
                                  parent=root.id))
        # It fully reads 4 of them during its turn (rule 5).
        for m in replies[:4]:
            self.assertTrue(s.pickup(m.id, "dispatcher", d_turn.id))
        # A busy agent gets no second turn.
        self.assertIsNone(s.claim_wake("dispatcher"))

        # One reply arrives for the busy specialist; it reads it in its turn.
        self.tick()
        for_spec = s.send("builder", "specialist", "Cedar is back in stock.", kind="note",
                          parent=brief_s.id)
        self.assertTrue(s.pickup(for_spec.id, "specialist", s_turn.id))

        s.complete_turn(d_turn.id, "dispatched", model=None)
        s.complete_turn(s_turn.id, "priced", model=None)

        # Exactly one new dispatcher wake, holding exactly the 4 unread results.
        wake = s.claim_wake("dispatcher")
        self.assertIsNotNone(wake)
        self.assertEqual(wake.message_ids, [m.id for m in replies[4:]])
        self.assertIsNone(s.claim_wake("dispatcher"))
        # Zero new specialist turns.
        self.assertIsNone(s.claim_wake("specialist"))
        self.assertEqual(len(s.turns("specialist")), 1)
        self.assertEqual(len(s.turns("dispatcher")), 2)

        # All 9 messages are retrievable by ID with correct parent and thread.
        nine = replies + [for_spec]
        self.assertEqual(len(nine), 9)
        self.assertEqual((s.get(replies[0].id).parent, s.get(replies[0].id).kind),
                         (brief_s.id, "result"))
        for m in replies[1:]:
            got = s.get(m.id)
            self.assertEqual((got.parent, got.thread), (root.id, root.thread))
        self.assertEqual((s.get(for_spec.id).parent, s.get(for_spec.id).thread),
                         (brief_s.id, root.thread))
        thread_ids = {m.id for m in s.thread(root.id)}
        self.assertTrue({m.id for m in nine} <= thread_ids)
        for m in replies[:4] + [for_spec]:
            self.assertEqual(self.state(m.id), "done")
        for m in replies[4:]:
            self.assertEqual(self.state(m.id), "in_turn")


class PreviewsAndReads(StoreCase):
    """(b) Previews and failed/partial reads never mark anything done."""

    def test_inbox_never_changes_state(self):
        m = self.store.send("you", "builder", "x" * 500)
        for _ in range(3):
            previews = self.store.inbox("builder")
        self.assertEqual(len(previews), 1)
        self.assertTrue(len(previews[0].preview()) < 500)
        self.assertEqual(self.state(m.id), "unread")
        self.assertEqual(self.store.inbox()[0].id, m.id)

    def test_pickup_rules(self):
        s = self.store
        first = s.send("you", "builder", "one")
        turn = s.claim_wake("builder")
        second = s.send("you", "builder", "two")
        other = s.send("you", "specialist", "not yours")
        # No turn, wrong agent, wrong turn: no effect.
        self.assertFalse(s.pickup(second.id, "builder", None))
        self.assertFalse(s.pickup(second.id, "specialist", turn.id))
        self.assertFalse(s.pickup(other.id, "builder", turn.id))
        self.assertFalse(s.pickup(second.id, "builder", "t_nope"))
        self.assertEqual(self.state(second.id), "unread")
        # A real pickup still only means in_turn, never done.
        self.assertTrue(s.pickup(second.id, "builder", turn.id))
        self.assertEqual(self.state(second.id), "in_turn")
        self.assertFalse(s.pickup(second.id, "builder", turn.id))   # idempotent
        self.assertEqual(s.get_turn(turn.id).message_ids, [first.id, second.id])

    def test_failed_turn_returns_picked_up_mail(self):
        s = self.store
        s.send("you", "builder", "one")
        turn = s.claim_wake("builder")
        later = s.send("specialist", "builder", "two", kind="note")
        s.pickup(later.id, "builder", turn.id)
        s.fail_turn(turn.id, "crash", "the CLI exited 1")
        self.assertEqual(self.state(later.id), "unread")
        self.assertNotEqual(self.state(later.id), "done")

    def test_pickup_after_lease_ends_is_ignored(self):
        s = self.store
        s.send("you", "builder", "one")
        turn = s.claim_wake("builder", lease_s=10)
        later = s.send("you", "builder", "two")
        self.clock.advance(seconds=11)
        self.assertFalse(s.pickup(later.id, "builder", turn.id))


class Idempotency(StoreCase):
    """(c) Same key twice is one delivery."""

    def test_duplicate_send(self):
        a = self.store.send("you", "builder", "fix the gate", key="gate-1")
        b = self.store.send("you", "builder", "fix the gate", key="gate-1")
        self.assertEqual(a.id, b.id)
        self.assertEqual(len(self.store.inbox("builder")), 1)
        turn = self.store.claim_wake("builder")
        self.assertEqual(turn.message_ids, [a.id])
        # Same key from a different sender is a different message.
        c = self.store.send("dispatcher", "builder", "fix the gate", key="gate-1")
        self.assertNotEqual(c.id, a.id)

    def test_ids_are_prefixed_and_sortable(self):
        ids = [self.store.send("you", "builder", str(i)).id for i in range(20)]
        self.assertTrue(all(i.startswith("m_") for i in ids))
        self.assertEqual(ids, sorted(ids))


class LeaseExpiry(StoreCase):
    """(d) Lost acknowledgment: expired, unread again, late completion rejected and recorded."""

    def test_expiry_and_late_complete(self):
        s = self.store
        brief = s.send("dispatcher", "builder", "sand the rail")
        turn = s.claim_wake("builder", lease_s=60)
        self.clock.advance(seconds=61)
        expired = s.expire_stale()
        self.assertEqual([t.id for t in expired], [turn.id])
        self.assertEqual(s.get_turn(turn.id).state, "expired")
        d = s.get(brief.id)
        self.assertEqual(d.state, "unread")
        f = s.failures("builder")[0]
        self.assertEqual((f.kind, f.turn_id), ("timeout", turn.id))
        notice = s.inbox("dispatcher")[0]
        self.assertEqual((notice.kind, notice.sender, notice.parent), ("notice", SYSTEM, brief.id))
        self.assertIn(turn.id, notice.body)
        self.assertIn("timeout", notice.body)

        with self.assertRaises(TurnClosed):
            s.complete_turn(turn.id, "done late")
        late = s.events(kind="late_complete")
        self.assertEqual(late[0]["turn_id"], turn.id)
        self.assertEqual(s.get_turn(turn.id).state, "expired")
        self.assertIsNone(s.result_for(brief.id))     # not applied
        self.assertEqual(s.get(brief.id).state, "unread")

    def test_claim_expires_dead_lease_first(self):
        s = self.store
        s.send("you", "builder", "one")
        t1 = s.claim_wake("builder", lease_s=5)
        self.assertIsNone(s.claim_wake("builder"))
        self.clock.advance(seconds=6)
        t2 = s.claim_wake("builder")
        self.assertIsNotNone(t2)
        self.assertEqual(s.get_turn(t1.id).state, "expired")

    def test_renew_lease(self):
        s = self.store
        s.send("you", "builder", "one")
        t = s.claim_wake("builder", lease_s=5)
        self.clock.advance(seconds=4)
        self.assertTrue(s.renew_lease(t.id, lease_s=5))
        self.clock.advance(seconds=4)
        self.assertEqual(s.expire_stale(), [])


class QuotaFailure(StoreCase):
    """(e) Notice to issuer, agent held, no automatic retry, model never changed."""

    def test_quota_holds(self):
        s = self.store
        b1 = s.send("dispatcher", "builder", "paint the sign")
        b2 = s.send("you", "builder", "and the door")
        turn = s.claim_wake("builder", provider="claude")
        rec = s.fail_turn(turn.id, "quota", "You've hit your usage limit. Resets 9pm.",
                          reset_at="2026-01-05T21:00:00Z", model="model-as-reported")
        self.assertEqual(rec.kind, "quota")
        self.assertIn("builder", s.holds())
        self.assertEqual(s.holds()["builder"]["reset_at"], "2026-01-05T21:00:00Z")
        # No automatic retry, even after the reset time passes.
        self.clock.advance(hours=5)
        self.assertIsNone(s.claim_wake("builder"))
        for b in (b1, b2):
            self.assertEqual(s.get(b.id).state, "unread")
            self.assertEqual(s.get(b.id).recipient, "builder")   # never rerouted
        self.assertFalse(s.inbox("you"))  # second brief has not run
        for issuer, brief in (("dispatcher", b1),):
            notices = [m for m in s.inbox(issuer) if m.kind == "notice"]
            self.assertEqual(len(notices), 1)
            self.assertIn("quota", notices[0].body)
            self.assertIn(turn.id, notices[0].body)
            self.assertIn(brief.id, notices[0].body)
        t = s.get_turn(turn.id)
        self.assertEqual((t.state, t.model, t.provider), ("failed", "model-as-reported", "claude"))
        # After an explicit resume the same agent gets the same work.
        s.resume("builder")
        again = s.claim_wake("builder")
        self.assertEqual(again.message_ids, [b1.id])

    def test_crash_retries_once_then_holds(self):
        s = self.store
        s.send("you", "builder", "x")
        t = s.claim_wake("builder")
        s.fail_turn(t.id, "crash", "exit 1")
        self.assertNotIn("builder", s.holds())
        t = s.claim_wake("builder")
        s.fail_turn(t.id, "crash", "exit 1")
        self.assertIn("builder", s.holds())
        self.assertEqual(MAX_ATTEMPTS, 2)
        self.assertIsNone(s.claim_wake("builder"))

    def test_details_are_redacted(self):
        s = self.store
        s.send("you", "builder", "x")
        t = s.claim_wake("builder")
        s.fail_turn(t.id, "auth", "401 Authorization: Bearer sk-abcdefghijklmnop1234 bad")
        f = s.failures()[0]
        self.assertNotIn("sk-abcdefghijklmnop1234", f.detail)
        self.assertNotIn("sk-abcdefghijklmnop1234", s.inbox("you")[0].body)
        self.assertNotIn("abc123", redact("token=abc123"))

    def test_unknown_failure_kind_becomes_crash(self):
        s = self.store
        s.send("you", "builder", "x")
        t = s.claim_wake("builder")
        self.assertEqual(s.fail_turn(t.id, "weird", "?").kind, "crash")


class Addressing(StoreCase):
    """(f) Unknown and ambiguous recipients are rejected with suggestions."""

    def test_unknown(self):
        with self.assertRaises(UnknownRecipient) as cm:
            self.store.send("you", "specalist", "hi")
        self.assertIn("specialist", cm.exception.suggestions)
        self.assertIn("specialist", str(cm.exception))
        with self.assertRaises(UnknownRecipient) as cm:
            self.store.send("you", "Builder", "hi")       # exact names only
        self.assertEqual(cm.exception.suggestions[0], "builder")
        self.assertEqual(self.store.inbox(), [])

    def test_ambiguous(self):
        store = Store(Path(self.tmp.name) / "b.db", ["Lead", "lead"])
        with self.assertRaises(AmbiguousRecipient) as cm:
            store.send("you", "LEAD", "hi")
        self.assertEqual(sorted(cm.exception.suggestions), ["Lead", "lead"])
        self.assertEqual(store.send("you", "lead", "hi").recipient, "lead")

    def test_unknown_parent_and_sender(self):
        with self.assertRaises(NotFound):
            self.store.send("you", "builder", "hi", parent="m_missing")
        with self.assertRaises(UnknownRecipient):
            self.store.send("nobody", "builder", "hi")
        with self.assertRaises(ChoirError):
            self.store.send("you", "builder", "   ")


class OneResult(StoreCase):
    """(g) One result per brief; the auto-reply never doubles."""

    def test_manual_reply_suppresses_auto(self):
        s = self.store
        b = s.send("dispatcher", "builder", "measure the step")
        t = s.claim_wake("builder")
        r = s.reply(b.id, "builder", "41 cm")
        self.assertEqual((r.kind, r.parent, r.thread, r.recipient),
                         ("result", b.id, b.thread, "dispatcher"))
        out = s.complete_turn(t.id, "final text")
        self.assertEqual(out.auto_replies, [])
        with self.assertRaises(AlreadyAnswered):
            s.reply(b.id, "builder", "again")
        self.assertEqual([m.kind for m in s.thread(b.id)].count("result"), 1)

    def test_expired_turn_cannot_send_or_answer(self):
        s = self.store
        msg = s.send("you", "builder", "one")
        first = s.claim_wake("builder", lease_s=2)
        self.clock.advance(seconds=3)
        with self.assertRaises(TurnClosed):
            s.send("builder", "dispatcher", "stale", turn_id=first.id)
        new = s.claim_wake("builder")
        with self.assertRaises(TurnClosed):
            s.reply(msg.id, "builder", "stale", turn_id=first.id)
        s.complete_turn(new.id, "fresh")
        self.assertEqual(s.result_for(msg.id).body, "fresh")
        with self.assertRaises(ChoirError):
            s.send("builder", "you", "duplicate", kind="result", parent=msg.id)

    def test_racing_claim_and_manual_reply(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        s = self.store
        msg = s.send("you", "builder", "one")
        barrier = Barrier(4)
        def claim(_):
            barrier.wait()
            return s.claim_wake("builder")
        def reply(_):
            barrier.wait()
            try:
                return s.reply(msg.id, "builder", "manual")
            except AlreadyAnswered:
                return None
        with ThreadPoolExecutor(4) as pool:
            turn, = [t for t in pool.map(claim, range(4)) if t]
            futures = [pool.submit(reply, i) for i in range(3)]
            barrier.wait()
            s.complete_turn(turn.id, "auto")
            for future in futures:
                future.result()
        self.assertEqual(len(s.inbox("you")), 1)

    def test_result_failure_rolls_back_ack(self):
        import sqlite3
        s = self.store
        msg = s.send("you", "builder", "one")
        t = s.claim_wake("builder")
        with s._tx() as db:
            db.execute("""CREATE TRIGGER fault BEFORE INSERT ON messages WHEN NEW.kind='result'
                       BEGIN SELECT RAISE(ABORT, 'disk'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            s.complete_turn(t.id, "result")
        self.assertEqual(s.get_turn(t.id).state, "running")
        self.assertEqual(self.state(msg.id), "in_turn")
        with s._tx() as db:
            db.execute("DROP TRIGGER fault")
        self.assertEqual(len(s.complete_turn(t.id, "result").auto_replies), 1)

    def test_read_another_brief(self):
        s = self.store
        a = s.send("you", "builder", "one")
        b = s.send("dispatcher", "builder", "two", model="alt", effort="high")
        t = s.claim_wake("builder")
        self.assertTrue(s.pickup(b.id, "builder", t.id))
        s.complete_turn(t.id, "only one")
        self.assertIsNone(s.result_for(b.id))
        self.assertEqual(s.claim_wake("builder").message_ids, [b.id])
        self.assertEqual(s.selection(b.id), dict(model="alt", effort="high"))
        self.assertEqual(s.selection(a.id), {})

    def test_auto_reply_once(self):
        s = self.store
        b1 = s.send("dispatcher", "builder", "a")
        b2 = s.send("you", "builder", "b")
        note = s.send("specialist", "builder", "fyi", kind="note")
        t = s.claim_wake("builder")
        out = s.complete_turn(t.id, "first only")
        self.assertEqual(len(out.auto_replies), 1)
        self.assertIsNone(s.result_for(b2.id))
        s.complete_turn(s.claim_wake("builder").id, "second only")
        s.complete_turn(s.claim_wake("builder").id, "read note")
        for b, expected in ((b1, "first only"), (b2, "second only")):
            r = s.result_for(b.id)
            self.assertTrue(r.auto)
            self.assertEqual(r.body, expected)
        self.assertIsNone(s.result_for(note.id))        # notes get no auto-reply
        with self.assertRaises(TurnClosed):
            s.complete_turn(t.id, "twice")
        self.assertEqual([m.kind for m in s.thread(b1.id)].count("result"), 1)
        # Results never trigger auto-replies, so two agents cannot ping-pong.
        dt = s.claim_wake("dispatcher")
        self.assertEqual(s.complete_turn(dt.id, "thanks").auto_replies, [])
        self.assertIsNone(s.claim_wake("builder"))

    def test_only_recipient_replies(self):
        s = self.store
        b = s.send("dispatcher", "builder", "a")
        with self.assertRaises(ChoirError):
            s.reply(b.id, "specialist", "not mine")

    def test_failed_turn_after_reply_keeps_one_result(self):
        s = self.store
        b = s.send("dispatcher", "builder", "a")
        t = s.claim_wake("builder")
        s.reply(b.id, "builder", "done")
        s.fail_turn(t.id, "crash", "exit 1")
        s.resume("builder") if "builder" in s.holds() else None
        t2 = s.claim_wake("builder")
        s.complete_turn(t2.id, "again")
        self.assertEqual([m.kind for m in s.thread(b.id)].count("result"), 1)


class Reporting(StoreCase):
    def test_counts_and_usage(self):
        s = self.store
        s.send("you", "builder", "a")
        t = s.claim_wake("builder")
        s.complete_turn(t.id, "ok", usage={"output_tokens": 12}, model="m-1")
        got = s.get_turn(t.id)
        self.assertEqual((got.usage, got.model), ({"output_tokens": 12}, "m-1"))
        self.assertEqual(s.counts()["builder"], {"done": 1})
        self.assertEqual(json.loads(json.dumps(s.events())) and s.events()[0]["kind"], "turn_ok")


if __name__ == "__main__":
    unittest.main()
