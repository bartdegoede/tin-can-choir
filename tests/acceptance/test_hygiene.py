"""Scenario 9: tracked (and about-to-be-tracked) files carry nothing private."""

from __future__ import annotations

import getpass
import re
import socket
import subprocess
import unittest
from pathlib import Path

from tests.acceptance import REPO

# Patterns are built from pieces so this file does not match itself.
HOME_PATH = re.compile("/" + "Users/[A-Za-z]|/" + "home/[a-z][a-z0-9_-]+/|[A-Z]:\\\\" + "Users\\\\")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TOKENS = re.compile("|".join([
    r"sk-[A-Za-z0-9_-]{20,}", r"sk-ant-[A-Za-z0-9_-]{10,}", r"gh[pousr]_[A-Za-z0-9]{20,}",
    r"AKIA[0-9A-Z]{16}", r"xox[abpr]-[A-Za-z0-9-]{10,}", r"AIza[0-9A-Za-z_-]{30,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"vck_[A-Za-z0-9]{20,}",
    r"Bearer\s+[A-Za-z0-9._-]{24,}",
]))
# Obvious synthetic fixtures (redaction tests) are allowed.
PLACEHOLDER_PATH = re.compile(r"/(someone|you|user|username|example|name)(/|\b)", re.I)
PLACEHOLDER_TOKEN = re.compile(r"abcdefghij|SYNTHETIC|FAKE|0123456789abcdef|x{10,}", re.I)
# Placeholder or attribution addresses that are fine in public files.
EMAIL_OK = re.compile(r"@(example\.(com|org|net)|users\.noreply\.github\.com)$|^noreply@", re.I)


def git_files(*extra):
    out = subprocess.run(["git", "ls-files", "-z", *extra], cwd=REPO,
                         capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\0") if f]


def scan(files):
    hits = []
    me = getpass.getuser()
    host = socket.gethostname().split(".")[0]
    personal = [s for s in {me, host} if len(s) >= 5]
    for rel in files:
        p = REPO / rel
        if not p.is_file():
            continue
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            m = HOME_PATH.search(line)
            if m and not PLACEHOLDER_PATH.search(line[m.start():m.start() + 40]):
                hits.append(f"{rel}:{n}: home path")
            for e in EMAIL.findall(line):
                if not EMAIL_OK.search(e):
                    hits.append(f"{rel}:{n}: email {e}")
            if any(not PLACEHOLDER_TOKEN.search(t.group(0)) for t in TOKENS.finditer(line)):
                hits.append(f"{rel}:{n}: token-shaped string")
            for s in personal:
                if s.lower() in line.lower():
                    hits.append(f"{rel}:{n}: local user/host name")
    return hits


class TrackedFilesArePublicReady(unittest.TestCase):

    def test_tracked_files(self):
        hits = scan(git_files())
        self.assertEqual(hits, [], "\n".join(hits))

    def test_untracked_candidates(self):
        """Files not ignored and not yet committed: what the next commit may add."""
        hits = scan(git_files("--others", "--exclude-standard"))
        self.assertEqual(hits, [], "\n".join(hits))

    def test_no_state_or_db_tracked(self):
        bad = [f for f in git_files()
               if f.startswith(".choir") or f.endswith((".db", ".sqlite", ".db-wal", ".log"))
               or "/cache/" in f]
        self.assertEqual(bad, [])

    def test_no_vendored_capability_dump(self):
        big = [f for f in git_files() if "capabilit" in f.lower() and f.endswith(".json")
               and (REPO / f).stat().st_size > 64_000]
        self.assertEqual(big, [], "large capability JSON tracked; fixtures must be synthetic")


if __name__ == "__main__":
    unittest.main()
