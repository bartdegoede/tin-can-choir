"""Stand-in bus command for the offline provider: records env names, exits 0."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _fake  # noqa: E402,F401  (importing it writes the FAKE_ENV_NAMES line)
