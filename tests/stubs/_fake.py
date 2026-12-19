"""Shared behavior for fake agent CLIs used by tests. Synthetic data only.

FAKE_MODE: ok | quota | auth | crash | timeout | badflag | garbage
FAKE_LOG:  file that receives one JSON line per call (argv, cwd, stdin, env)
"""
import json
import os
import sys
import time

MODE = os.environ.get("FAKE_MODE", "ok")


def _dump_env_names():
    """FAKE_ENV_NAMES: file that receives one JSON line per call, probes
    included, with argv and the sorted variable NAMES (never values)."""
    path = os.environ.get("FAKE_ENV_NAMES")
    if path:
        with open(path, "a") as fh:
            fh.write(json.dumps(dict(argv=sys.argv[1:], names=sorted(os.environ))) + "\n")


_dump_env_names()


def log(argv):
    path = os.environ.get("FAKE_LOG")
    if not path:
        return ""
    stdin = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()
    with open(path, "a") as fh:
        fh.write(json.dumps(dict(
            argv=argv, cwd=os.getcwd(), stdin=stdin,
            env={k: v for k, v in os.environ.items() if k.startswith(("CHOIR_", "MUSE_"))},
        )) + "\n")
    return stdin


def emit(lines, code=0, err=""):
    for line in lines:
        print(line if isinstance(line, str) else json.dumps(line))
    if err:
        print(err, file=sys.stderr)
    sys.exit(code)


def slow():
    time.sleep(60)
    emit([], 0)


CRASH_ERR = ("Error: something broke in /home/someone/project/secret.py "
             "Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789 "
             "contact someone@example.com")
