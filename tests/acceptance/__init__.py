"""Black-box acceptance tests written from docs/architecture.md.

Everything here drives the product through its CLI (``python -m choir.cli``)
in a fresh temporary state directory, plus the few Store calls the contract
names (send, claim_wake, complete_turn, fail_turn). The database is only
*inspected* (never written, except to age a lease), using the table and column
names from the contract's data model.

Nothing here calls a real provider or the network.
"""

from __future__ import annotations

import importlib
import inspect
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[2]
MSG_ID = re.compile(r"\bm_[A-Za-z0-9_\-]+")
TURN_ID = re.compile(r"\bt_[A-Za-z0-9_\-]+")

# Environment variables that must never leak into a test run.
_SCRUB_PREFIXES = ("CHOIR_", "ANTHROPIC_", "OPENAI_", "OPENROUTER_", "AI_GATEWAY_",
                   "VERCEL_", "CLAUDE", "CODEX", "MUSE")


def clean_env(home: Path, extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(_SCRUB_PREFIXES)}
    fake_user_home = home.parent / "userhome"
    fake_user_home.mkdir(exist_ok=True)
    env.update({
        "CHOIR_HOME": str(home),
        "HOME": str(fake_user_home),          # no credentials visible
        "PYTHONPATH": str(REPO),
        "PYTHONDONTWRITEBYTECODE": "1",
        # Any accidental network use through urllib goes nowhere.
        "http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
        "no_proxy": "127.0.0.1,localhost", "NO_PROXY": "127.0.0.1,localhost",
        # Only system dirs on PATH: no real claude/codex/muse binaries.
        "PATH": os.pathsep.join(p for p in ("/usr/bin", "/bin", "/usr/sbin", "/sbin")),
    })
    if extra:
        env.update(extra)
    return env


def have_product() -> bool:
    return (REPO / "choir" / "cli.py").exists()


def have_store() -> bool:
    return (REPO / "choir" / "store.py").exists()


requires_cli = unittest.skipUnless(have_product(), "choir/cli.py not present yet")
requires_store = unittest.skipUnless(have_store(), "choir/store.py not present yet")


class Crew(unittest.TestCase):
    """A fresh CHOIR_HOME with a hand-written crew.toml."""

    agents: dict = {"lead": {"provider": "offline"}}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="choir-accept-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.home = self.work / ".choir"
        r = self.cli("init")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.write_crew(self.agents)
        self._store = None

    # ---- CLI -----------------------------------------------------------
    def cli(self, *args, agent=None, turn=None, env=None, timeout=60, check=False):
        extra = dict(env or {})
        if agent is not None:
            extra["CHOIR_AGENT"] = agent
        if turn is not None:
            extra["CHOIR_TURN"] = turn
        r = subprocess.run([sys.executable, "-m", "choir.cli", *args], cwd=self.work,
                           env=clean_env(self.home, extra), capture_output=True,
                           text=True, timeout=timeout)
        if check:
            self.assertEqual(r.returncode, 0, f"choir {' '.join(args)} failed:\n{r.stdout}\n{r.stderr}")
        return r

    def send(self, to, body, frm="you", **opts):
        args = ["send", to, body, "--from", frm]
        for k in ("thread", "parent", "key"):
            if opts.get(k):
                args += [f"--{k}", opts[k]]
        r = self.cli(*args, check=True)
        ids = MSG_ID.findall(r.stdout + r.stderr)
        self.assertTrue(ids, f"send printed no message id: {r.stdout!r}")
        return ids[0]

    def write_crew(self, agents: dict):
        lines = []
        for name, spec in agents.items():
            lines.append(f"[agents.{name}]")
            spec = {"workdir": str(self.work), **spec}
            for k, v in spec.items():
                lines.append(f'{k} = "{v}"')
            lines.append("")
        (self.home / "crew.toml").write_text("\n".join(lines))

    # ---- database inspection (read-only, contract names) ---------------
    def db(self):
        con = sqlite3.connect(self.home / "choir.db", timeout=10)
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        return con

    def table(self, con, stem):
        names = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
        for cand in (stem, stem + "s", stem + "es", stem[:-1] + "ies"):
            if cand in names:
                return cand
        self.fail(f"no table for {stem!r} in {names}")

    def rows(self, stem, where="1=1", params=()):
        with self.db() as con:
            t = self.table(con, stem)
            return [dict(r) for r in con.execute(f"select * from {t} where {where}", params)]

    def message(self, mid):
        rs = self.rows("message", "id=?", (mid,))
        self.assertEqual(len(rs), 1, f"message {mid} not found exactly once")
        return rs[0]

    def delivery(self, mid):
        with self.db() as con:
            t = self.table(con, "delivery")
            cols = [r[1] for r in con.execute(f"pragma table_info({t})")]
            col = next((c for c in cols if c in ("message_id", "message", "msg_id", "id")), None)
            self.assertIsNotNone(col, f"delivery has no message column: {cols}")
            rs = [dict(r) for r in con.execute(f"select * from {t} where {col}=?", (mid,))]
        self.assertEqual(len(rs), 1, f"expected exactly one delivery for {mid}, got {rs}")
        return rs[0]

    def turns(self, agent=None):
        return self.rows("turn", "agent=?", (agent,)) if agent else self.rows("turn")

    def failures(self, agent=None):
        return self.rows("failure", "agent=?", (agent,)) if agent else self.rows("failure")

    def messages_to(self, recipient, kind=None):
        rs = self.rows("message", "recipient=?", (recipient,))
        return [r for r in rs if kind is None or r["kind"] == kind]

    # ---- Store API (names from the contract) ---------------------------
    @property
    def store(self):
        if self._store is None:
            self._store = open_store(self.home)
        return self._store

    def claim_wake(self, agent):
        return call(self.store, "claim_wake", agent=agent)

    def complete_turn(self, turn_id, text="done"):
        return call(self.store, "complete_turn", turn_id=turn_id, text=text,
                    usage=None, model=None)

    def fail_turn(self, turn_id, kind, detail="synthetic failure", reset_at=None):
        return call(self.store, "fail_turn", turn_id=turn_id, kind=kind, detail=detail,
                    reset_at=reset_at)

    def age_lease(self, turn_id):
        """Simulate a lost acknowledgment: move the lease into the past."""
        with self.db() as con:
            t = self.table(con, "turn")
            cur = con.execute(f"select lease_until from {t} where id=?", (turn_id,)).fetchone()
            self.assertIsNotNone(cur, f"turn {turn_id} missing")
            v = cur[0]
            past = 1.0 if isinstance(v, (int, float)) else "2000-01-01T00:00:00+00:00"
            con.execute(f"update {t} set lease_until=? where id=?", (past, turn_id))


# ---- Store adapter -------------------------------------------------------
# The contract names the methods but not constructor or exact parameter
# names. This adapter maps contract vocabulary onto whatever signature exists
# and is the only place that guesses. Every guess is listed in README.md.

_ALIASES = {
    "agent": ("agent", "name", "agent_name"),
    "turn_id": ("turn_id", "turn", "tid", "id"),
    "text": ("text", "final_text", "output", "result_text"),
    "usage": ("usage",),
    "model": ("model",),
    "kind": ("kind", "failure_kind"),
    "detail": ("detail", "message"),
    "reset_at": ("reset_at",),
    "sender": ("sender", "from_", "frm", "source"),
    "recipient": ("recipient", "to", "target"),
    "body": ("body", "text"),
    "idempotency_key": ("idempotency_key", "key"),
}


def open_store(home: Path):
    sys.path.insert(0, str(REPO))
    os.environ["CHOIR_HOME"] = str(home)
    mod = importlib.import_module("choir.store")
    import tomllib
    names = list(tomllib.loads((home / "crew.toml").read_text()).get("agents", {}))
    attempts = []
    for label, fn in (
        ("Store(home/choir.db, agents)", lambda: mod.Store(home / "choir.db", names)),
        ("open_store(home)", lambda: mod.open_store(home)),
        ("Store.open(home)", lambda: mod.Store.open(home)),
        ("Store(home)", lambda: mod.Store(home)),
        ("Store(home/choir.db)", lambda: mod.Store(home / "choir.db")),
        ("Store(str(home))", lambda: mod.Store(str(home))),
    ):
        try:
            s = fn()
            if s is not None:
                return s
        except Exception as e:  # try the next plausible form
            attempts.append(f"{label}: {type(e).__name__}: {e}")
    raise AssertionError("could not open Store; tried:\n  " + "\n  ".join(attempts))


def call(store, method, **contract_kwargs):
    fn = getattr(store, method)
    sig = inspect.signature(fn)
    params = [p for p in sig.parameters.values() if p.name != "self"]
    accepts_var_kw = any(p.kind is p.VAR_KEYWORD for p in params)
    names = {p.name for p in params}
    kwargs, mapped = {}, {}
    for key, value in contract_kwargs.items():
        target = next((a for a in _ALIASES.get(key, (key,))
                       if a in names and a not in kwargs), None)
        if target is None and accepts_var_kw:
            target = key
        if target:
            kwargs[target] = value
            mapped[key] = target
    # A dataclass-style failure argument (e.g. fail_turn(turn_id, failure)).
    if "failure" in names and "kind" in contract_kwargs:
        for k in ("kind", "detail", "reset_at"):
            kwargs.pop(mapped.get(k, ""), None)
        kwargs["failure"] = _make_failure(contract_kwargs)
    return fn(**kwargs)


def _make_failure(kw):
    try:
        base = importlib.import_module("choir.providers.base")
        return base.Failure(kind=kw["kind"], detail=kw.get("detail", ""),
                            reset_at=kw.get("reset_at"))
    except Exception:
        return SimpleNamespace(kind=kw["kind"], detail=kw.get("detail", ""),
                               reset_at=kw.get("reset_at"))


def get(obj, name):
    """Read a field from a dataclass, dict, Row or plain object."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    try:
        return obj[name]
    except Exception:
        return getattr(obj, name, None)


def turn_id_of(turn):
    if isinstance(turn, str):
        return turn
    return get(turn, "id")


def message_ids_of(turn):
    import json
    ids = get(turn, "message_ids")
    if isinstance(ids, str):
        ids = json.loads(ids)
    return list(ids or [])


def dedent(s: str) -> str:
    return textwrap.dedent(s).strip() + "\n"
