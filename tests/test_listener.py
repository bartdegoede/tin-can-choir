import tempfile
import unittest
from pathlib import Path

from choir.listener import Mailroom, history, read_message
from choir.sessions import matches_binding
from choir.store import Store


class CommandDelivery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.box = Mailroom(self.root)
        self.box.batch_recipients = ("lead",)

    def test_shared_store_late_result_and_rollback(self):
        box = self.box
        store = Store(box.path, ["lead", "worker"])
        goal = store.send("you", "lead", "start")
        box._finish(box.next("lead"), [dict(to="worker", body=n) for n in "abc"])
        for n in "ab":
            box._finish(box.next("worker"), [dict(to="lead", body=n)])
        msg = box.next("lead")
        self.assertEqual([m["body"] for m in msg["other_results"]], ["b"])
        box._finish(box.next("worker"), [dict(to="lead", body="c")])
        with self.assertRaises(ValueError):
            box._finish(msg, [dict(to="you", body="partial"), dict(to="you", body="")])
        self.assertFalse(store.inbox("you"))
        self.assertEqual(store.unread_count("lead"), 3)
        box._finish(msg, [dict(to="you", body="sent")])
        self.assertEqual(box.next("lead")["body"], "c")
        self.assertEqual(store.inbox("you")[0].thread, goal.id)
        self.assertEqual(store.result_for(goal.id).body, "sent")
        self.assertEqual(read_message(self.root, goal.id)["done"], 1)

    def test_several_handoffs_only_one_final_result(self):
        store = Store(self.box.path, ["lead"])
        goal = store.send("you", "lead", "start")
        msg = self.box.next("lead")
        self.box._finish(msg, [dict(to="you", body=n) for n in ("first", "second")])
        self.assertEqual([m.kind for m in store.inbox("you")], ["result", "note"])
        self.assertEqual(store.result_for(goal.id).body, "first")
        goal = store.send("you", "lead", "explicit")
        store.reply(goal.id, "lead", "already answered")
        self.box._finish(self.box.next("lead"), [dict(to="you", body="follow-up")])
        self.assertEqual([m.kind for m in store.thread(goal.id)], ["brief", "result", "note"])

    def test_long_thread(self):
        box = self.box
        box.send("root", "you", "lead", "goal")
        box._finish(box.next("lead"), [dict(to="worker", body=str(i)) for i in range(14)])
        box._finish(box.next("worker"), [dict(to="lead", body="response")])
        msg = box.next("lead")
        with box.db() as db:
            ids = [r["id"] for r in history(db, msg)]
        self.assertIn("root", ids)
        self.assertIn(msg["parent"], ids)

    def test_bound_session(self):
        roles = dict(lead=dict(id="a", cwd="/one"), helper=dict(id="b", cwd="/two"))
        saved = dict(hostname="host", hostId="id", project="/one", roles=roles)
        def matches(**changes):
            return matches_binding({**saved, **changes}, saved, "lead", "helper")
        self.assertTrue(matches(roles=dict(roles, extra=dict(id="c", cwd="/three"))))
        self.assertFalse(matches(project="/other"))
        self.assertFalse(matches(hostId="changed"))
        self.assertFalse(matches(roles=dict(roles, extra=roles["helper"])))
        self.assertFalse(matches(roles=dict(lead=roles["lead"])))
        self.assertFalse(matches(roles=dict(roles, helper=dict(id="other", cwd="/two"))))
