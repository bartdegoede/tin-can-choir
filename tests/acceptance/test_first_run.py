"""Scenario 8: a stranger's first run, no credentials, no network."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.acceptance import MSG_ID, REPO, clean_env, requires_cli

CREDIT = "prime radiant"


@requires_cli
class StrangerFirstRun(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="choir-first-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.home = self.work / ".choir"
        self.userhome = self.tmp / "userhome"

    def cli(self, *args, timeout=120, check=True):
        r = subprocess.run([sys.executable, "-m", "choir.cli", *args], cwd=self.work,
                           env=clean_env(self.home), capture_output=True, text=True,
                           timeout=timeout)
        if check:
            self.assertEqual(r.returncode, 0, f"choir {' '.join(args)}:\n{r.stdout}\n{r.stderr}")
        return r

    def test_demo_without_credentials(self):
        t0 = time.monotonic()
        r = self.cli("demo")
        self.assertLess(time.monotonic() - t0, 60, "demo too slow for a first run")
        out = r.stdout
        self.assertTrue(MSG_ID.search(out), "demo shows no message ids")
        self.assertIn("result", out.lower())
        self.assertNotIn("Traceback", r.stderr)
        # The demo runs in its own temp home: nothing left in the user's
        # home or the project directory.
        self.assertEqual(list(self.userhome.iterdir()) if self.userhome.exists() else [], [])
        self.assertFalse(self.home.exists(), "demo wrote into the project state dir")

    def test_init_send_run_status(self):
        self.cli("init", "--demo")
        crew = (self.home / "crew.toml").read_text()
        self.assertIn('"offline"', crew)
        import tomllib
        agents = list(tomllib.loads(crew)["agents"])
        self.assertTrue(agents)
        brief = MSG_ID.findall(self.cli("send", agents[0], "hello across the yard").stdout)[0]
        self.cli("run", "--once")
        chain = self.cli("thread", brief).stdout
        ids = set(MSG_ID.findall(chain))
        self.assertIn(brief, ids)
        self.assertGreaterEqual(len(ids), 2, "no correlated result in thread")

        status = self.cli("status").stdout.lower()
        for word in ("usage", "fail", "capacity"):
            self.assertIn(word, status, f"status does not mention {word!r}")
        self.assertRegex(status, r"unknown|not known|not reported",
                         "status does not state unknown capacity as unknown")
        self.assertIn(agents[0].lower(), status)

    def test_providers_report_missing_honestly(self):
        out = self.cli("providers").stdout.lower()
        for name in ("offline", "claude", "codex", "muse"):
            self.assertIn(name, out)
        self.assertRegex(out, r"not found|missing|not installed|unavailable|not available")

    def test_capabilities_offline_with_credit(self):
        self.cli("init", "--demo")
        r = self.cli("capabilities")
        out = r.stdout.lower()
        self.assertIn(CREDIT, out)
        self.assertIn("primeradiant.com/model-capabilities", out)
        self.assertIn("fetch", out, "does not explain how to fetch")
        self.assertIn("cc by 4.0", out)
        j = self.cli("capabilities", "--json").stdout
        data = json.loads(j)
        self.assertIn(CREDIT, json.dumps(data).lower())
        self.assertFalse((self.home / "cache" / "capabilities.json").exists(),
                         "capabilities fetched without opt-in")

    def test_board_html(self):
        self.cli("init", "--demo")
        out = self.tmp / "board.html"
        self.cli("board", "--html", str(out))
        html = out.read_text()
        self.assertIn("<html", html.lower())

    def test_uninstall(self):
        self.cli("init", "--demo")
        r = self.cli("uninstall")
        self.assertTrue(self.home.exists(), "uninstall removed state without --yes")
        self.assertIn(".choir", r.stdout)
        self.cli("uninstall", "--yes")
        self.assertFalse(self.home.exists())
        self.assertTrue(self.work.exists())
        self.assertEqual(list(self.userhome.iterdir()) if self.userhome.exists() else [], [])


if __name__ == "__main__":
    unittest.main()
