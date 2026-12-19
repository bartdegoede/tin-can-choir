"""`python3 -m choir` must work, because the README offers it in place of `choir`."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ModuleEntryPoint(unittest.TestCase):
    def test_python_m_choir_runs_help(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        out = subprocess.run([sys.executable, "-B", "-m", "choir", "--help"],
                             capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("send", out.stdout)


if __name__ == "__main__":
    unittest.main()
