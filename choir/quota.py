"""Read account windows for planning. No message, model or scheduling decisions."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .crew import DB_FILE

WINDOWS = {"5h": 18000, "7d": 604800}
PROVIDERS = ("claude", "codex")
FRESH = 300


def _valid(window, used, reset, seen, now):
    return (window in WINDOWS and type(used) in (float, int) and 0 <= used <= 100
            and type(reset) is int and type(seen) is int
            and 0 <= seen <= now < reset <= seen + WINDOWS[window] + 600)


def _db(home, mode):
    uri = (Path(home) / DB_FILE).resolve().as_uri()
    return sqlite3.connect(f"{uri}?mode={mode}", uri=True, timeout=0.1)


def _record(home, provider, data, seen):
    rows = [(provider, w, u, r, seen) for w, (u, r) in data.items()
            if _valid(w, u, r, seen, seen)]
    if not rows:
        return False
    # Only store numbers. A slow reply must not replace a newer observation.
    with closing(_db(home, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS quota_windows(
            provider TEXT, window TEXT, used REAL, reset INTEGER, seen INTEGER,
            PRIMARY KEY(provider,window))""")
        if provider == "codex":
            # The account read is a complete snapshot. Claude events can be partial.
            latest = db.execute("SELECT max(seen) FROM quota_windows WHERE provider='codex'").fetchone()[0]
            if latest is not None and latest > seen:
                return False
            db.execute("DELETE FROM quota_windows WHERE provider='codex'")
        db.executemany("""INSERT INTO quota_windows VALUES(?,?,?,?,?)
            ON CONFLICT(provider,window) DO UPDATE SET
            used=excluded.used, reset=excluded.reset, seen=excluded.seen
            WHERE excluded.seen>=quota_windows.seen""", rows)
    return True


def read(home, now=None):
    """Read only local observations. Keep stale evidence separate from fresh headroom."""
    now = int(time.time()) if now is None else now
    try:
        with closing(_db(home, "ro")) as db:
            rows = db.execute("SELECT provider, window, used, reset, seen FROM quota_windows").fetchall()
    except (OSError, sqlite3.Error, ValueError):
        return {}
    pools = {}
    for provider, window, used, reset, seen in rows:
        if provider not in PROVIDERS or not _valid(window, used, reset, seen, now):
            continue
        elapsed = max(0, 100 * (1 - (reset - now) / WINDOWS[window]))
        stale = now - seen >= FRESH
        pools.setdefault(provider, {})[window] = {
            "used_pct": round(used, 3), "remaining_pct": None if stale else round(100-used, 3),
            "elapsed_pct": round(elapsed, 1), "age_s": now-seen, "stale": stale,
            "reset_at": datetime.fromtimestamp(reset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    return pools


def describe(pool, unknown="capacity unknown"):
    if not pool:
        return unknown
    parts = []
    for window in WINDOWS:
        info = pool.get(window)
        if not info:
            parts.append(f"{window} unknown")
            continue
        reading = (f"stale, last seen {info['used_pct']:g}% used" if info["stale"]
                   else f"{info['remaining_pct']:g}% left")
        parts.append(f"{window} {reading}, {info['elapsed_pct']:g}% of time elapsed, "
                     f"resets {info['reset_at']}, age {info['age_s']//60}m")
    return " · ".join(parts)


def observe_claude(home, stdout):
    """Use only top-level provider events from the existing turn."""
    seen = int(time.time())
    try:
        return _record(home, "claude", claude_windows(_events(stdout), seen), seen)
    except (OSError, sqlite3.Error, ValueError):
        return False


def _events(stdout):
    for line in stdout.splitlines():
        if "rate_limit_event" not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        yield event


def claude_windows(events, seen):
    data = {}
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
            continue
        info = event.get("rate_limit_info")
        if not isinstance(info, dict):
            continue
        windows = info.get("unifiedWindows")
        for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
            obj = windows.get(key) if isinstance(windows, dict) else None
            if not obj and info.get("rateLimitType") == key:
                obj = info
            if isinstance(obj, dict):
                u = obj.get("utilization")
                reset = obj.get("resetsAt", obj.get("resets_at"))
                if type(u) in (float, int) and 0 <= u <= 1:
                    if type(reset) in (int, float) and seen < reset <= seen + WINDOWS[label] + 600:
                        data[label] = (round(100*u, 3), int(reset))
    return data


def _codex_request(binary, withhold, *, env=None, timeout=5):
    """Initialize the CLI over stdio and read account limits without creating a thread."""
    from .providers.base import child_env, _kill_group

    with subprocess.Popen([binary, "app-server", "--listen", "stdio://"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                          stderr=subprocess.DEVNULL, start_new_session=True,
                          env=child_env(withhold=withhold) if env is None else env) as proc:
        def send(**fields):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **fields}) + "\n")
            proc.stdin.flush()

        timer = threading.Timer(timeout, _kill_group, args=(proc,))
        timer.start()
        try:
            send(id=1, method="initialize",
                 params={"clientInfo": {"name": "tin_can_choir", "version": "0.1"}})
            for line in proc.stdout:
                msg = json.loads(line)
                if not isinstance(msg, dict) or "id" not in msg:
                    continue
                if msg.get("error"):
                    break
                if msg["id"] == 1:
                    send(method="initialized")
                    send(id=2, method="account/rateLimits/read", params=None)
                elif msg["id"] == 2:
                    return msg.get("result", {}).get("rateLimits")
        finally:
            timer.cancel()
            if proc.poll() is None:
                _kill_group(proc)


def refresh_codex(crew):
    from .providers.base import find_binary
    if not any(a.provider == "codex" for a in crew.agents.values()):
        return False
    try:
        binary = find_binary("codex")
        if not binary:
            return False
        keys = [a.api_key_env for a in crew.agents.values() if a.api_key_env]
        seen = int(time.time())
        limits = _codex_request(binary, keys)
        if not isinstance(limits, dict) or limits.get("limitId") != "codex":
            return False
        data = codex_windows(limits, seen)
        return _record(crew.home, "codex", data, seen)
    except (OSError, ValueError, AttributeError, RecursionError, sqlite3.Error, subprocess.SubprocessError):
        return False


def codex_windows(limits, seen):
    data = {}
    for key in ("primary", "secondary"):
        obj = limits.get(key)
        if isinstance(obj, dict):
            minutes = obj.get("windowDurationMins")
            if type(minutes) is int and minutes in (300, 10080):
                label = "5h" if minutes == 300 else "7d"
                used, reset = obj.get("usedPercent"), obj.get("resetsAt")
                if _valid(label, used, reset, seen, seen):
                    data[label] = (used, reset)
    return data
