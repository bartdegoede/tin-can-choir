"""One local, trusted project mailbox. An idle listener runs no model."""

from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import select
import sqlite3
import subprocess
import time
import uuid

from .observations import excerpt
from .store import SCHEMA, iso, post, utc_now


def address(name):
    if not isinstance(name, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]*", name
    ):
        raise ValueError("invalid mailbox address")
    return name


def private_root(root):
    info = root.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("use a private directory owned by the current user")


def read_message(root, key, seq=None):
    """Read a single handoff without creating a mailbox or acknowledging delivery."""
    root = Path(root).resolve()
    private_root(root)
    uri = (root / "mail.sqlite").as_uri() + "?mode=ro"
    where, value = ("m.id=?", key) if seq is None else ("m.rowid=?", seq)
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT m.rowid AS seq,m.id,m.sender,m.recipient,m.body,m.thread,m.parent,"
            "d.state='done' AS done FROM messages m JOIN deliveries d ON d.message_id=m.id "
            "WHERE " + where, (value,),
        ).fetchone()
        return dict(row) if row else None


class Mailroom:
    """POSIX command listener. Use one delivery driver per mailbox."""

    batch_recipients = ()

    def may_select(self, sender, recipient):
        return True

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        private_root(self.root)
        self.path = self.root / "mail.sqlite"
        with self.db() as db:
            self.prepare(db)

    def prepare(self, db):
        db.executescript(SCHEMA)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    @staticmethod
    def _insert(db, key, sender, recipient, body, thread, parent):
        if (
            not isinstance(body, str)
            or not body.strip()
            or not isinstance(key, str)
            or not key
        ):
            raise ValueError("a message needs an id and text")
        row = (key, address(sender), address(recipient), body, thread, parent)
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        saved = db.execute(
            "SELECT id,sender,recipient,body,thread,parent FROM messages WHERE id=?",
            (key,),
        ).fetchone()
        if saved:
            if tuple(saved) != row:
                raise ValueError("message id already used for different content")
            return False
        post(db, *row, "note" if parent else "brief", iso(utc_now()))
        return True

    def send(self, key, sender, recipient, body):
        with self.db() as db:
            return self._insert(db, key, sender, recipient, body, key, None)

    def pending(self):
        with self.db() as db:
            return db.execute("SELECT count(*) FROM deliveries WHERE state='unread'").fetchone()[0]

    def next(self, name):
        with self.db() as db:
            rows = db.execute(
                "SELECT m.id,m.sender,m.recipient,m.body,m.thread,m.parent,m.kind FROM messages m "
                "JOIN deliveries d ON d.message_id=m.id WHERE d.state='unread' AND d.recipient=? "
                "ORDER BY m.rowid", (name,))
            row = next(rows, None)
            if row is None:
                return None
            msg = dict(row)
            kind = msg.pop("kind")
            if name in self.batch_recipients:
                msg["other_results"] = []
                if kind == "result":
                    for other in rows:
                        result = dict(other)
                        if result.pop("kind") != "result" or result["thread"] != msg["thread"]:
                            break
                        msg["other_results"].append(result)
            return msg

    def _finish(self, msg, outgoing):
        if not isinstance(outgoing, list):
            raise ValueError("expected an array of messages")
        sender = msg["recipient"]
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for row in [msg, *msg.get("other_results", [])]:
                changed = db.execute(
                    "UPDATE deliveries SET state='done' WHERE message_id=? "
                    "AND recipient=? AND state='unread'", (row["id"], sender)).rowcount
                if not changed:
                    raise ValueError("message already consumed")
            # The command can send several messages to the same address.
            # Only the first answer to an open brief is its final result.
            reply_to = {}
            parent = msg["id"]
            seen = set()
            while parent and parent not in seen:
                seen.add(parent)
                row = db.execute("SELECT sender,recipient,kind,parent FROM messages "
                                 "WHERE id=? AND thread=?", (parent, msg["thread"])).fetchone()
                if not row:
                    break
                if row["recipient"] == sender and row["kind"] == "brief":
                    reply_to.setdefault(row["sender"], parent)
                parent = row["parent"]
            for item in outgoing:
                key = uuid.uuid4().hex
                recipient = address(item["to"])
                if not isinstance(item["body"], str) or not item["body"].strip():
                    raise ValueError("empty handoff")
                options = {}
                if self.may_select(sender, recipient):
                    options = {k: item[k] for k in ("model", "effort") if item.get(k)}
                parent, kind = msg["id"], "brief"
                if recipient in reply_to:
                    candidate = reply_to[recipient]
                    if db.execute("SELECT 1 FROM messages WHERE parent=? AND kind='result'",
                                  (candidate,)).fetchone():
                        kind = "note"
                    else:
                        parent, kind = candidate, "result"
                post(db, key, sender, recipient, item["body"], msg["thread"], parent,
                     kind, iso(utc_now()), **options)

    def listen(self, name, command):
        # The child inherits the lock, so killing only the listener cannot
        # allow a second worker to race a still-running first one.
        with (self.root / (address(name) + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with wakeups(self.path) as wait:
                while True:
                    msg = self.next(name)
                    if msg is None:
                        wait()
                        continue
                    run = subprocess.run(
                        command,
                        input=json.dumps(msg),
                        text=True,
                        stdout=subprocess.PIPE,
                        check=True,
                        pass_fds=(lock.fileno(),),
                    )
                    self._finish(msg, json.loads(run.stdout))


@contextmanager
def wakeups(path):
    if not hasattr(select, "kqueue"):
        yield lambda: time.sleep(0.25)
        return
    # Register before reading the queue. Notifications are hints. The durable
    # pending rows cover missed events, offline recipients and process crashes.
    with path.open("rb") as file, closing(select.kqueue()) as queue:
        watch = select.kevent(
            file.fileno(),
            filter=select.KQ_FILTER_VNODE,
            flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
            fflags=select.KQ_NOTE_WRITE,
        )
        queue.control([watch], 0, 0)
        yield lambda: queue.control(None, 1, 5)



def history(db, msg, limit=10):
    """Keep the direct parent and original request even in long threads."""
    pinned = {msg["thread"], msg["parent"]}
    pinned.update(item["parent"] for item in msg.get("other_results", []))
    pinned.discard(None)
    marks = ",".join("?" for _ in pinned)
    rows = db.execute(f"""
        SELECT m.rowid AS seq,m.id,m.sender,m.recipient,m.body,m.thread,m.parent
        FROM messages m JOIN deliveries d ON m.id=d.message_id
        WHERE m.thread=? AND m.id<>? AND (m.sender=? OR (m.recipient=? AND d.state='done'))
        ORDER BY (m.id IN ({marks})) DESC,m.rowid DESC LIMIT ?""",
        (msg["thread"], msg["id"], msg["recipient"], msg["recipient"],
         *pinned, max(limit, len(pinned)) + 1)).fetchall()
    trimmed = len(rows) > max(limit, len(pinned))
    result = sorted(map(dict, rows[:-1] if trimmed else rows), key=lambda row: row["seq"])
    for row in result:
        if row["id"] not in pinned and len(row["body"]) > 1200:
            row["body"] = excerpt(row["body"])
            row["truncated"] = True
    if trimmed:
        result[0]["older_mail_omitted"] = True
    return result
