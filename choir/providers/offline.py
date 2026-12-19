"""Offline provider: no network, no credentials, same answer every time.

It behaves like a real agent would: it reads the briefs in its prompt and
answers each one through the bus CLI, using the environment the bridge
passes (CHOIR_HOME, CHOIR_AGENT, CHOIR_TURN).

Two small conventions make the demo show a real exchange:

* A brief line ``ask AGENT: text`` makes this agent send ``text`` to AGENT
  (``--parent`` = the brief) and wait for nothing; the other agent's result
  arrives later as new mail.
* Every brief gets exactly one ``reply``. Results and notes are acknowledged
  in the turn text only, so two offline agents never loop.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from .base import (ProviderStatus, TurnRequest, TurnResult, failed, parse_messages,
                   run_cli)

_ASK = re.compile(r"^\s*ask\s+([A-Za-z0-9_.-]+)\s*:\s*(.+?)\s*$", re.M | re.I)
_PACKAGE_ROOT = str(Path(__file__).resolve().parents[2])


def _first_line(text: str, limit: int = 80) -> str:
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return line if len(line) <= limit else line[: limit - 1] + "…"


class OfflineProvider:
    name = "offline"

    def __init__(self, cli: list[str] | None = None):
        # The command used to talk to the bus; tests swap in a recorder.
        self.cli = cli or [sys.executable, "-m", "choir.cli"]

    def detect(self) -> ProviderStatus:
        return ProviderStatus(
            name=self.name, available=True, binary=None, version="builtin",
            features={"noninteractive": True, "json_usage": False, "model_flag": False,
                      "effort_flag": False, "sends_mail": True},
            notes=["Built in. Needs no account and makes no network calls.",
                   "Answers are canned and deterministic; useful for the demo and tests, "
                   "not for real work.",
                   "Runs the bus command without the gateway keys, the subscription CLIs' "
                   "API-key variables or any api_key_env your crew names."],
        )

    def _bus(self, args: list[str], req: TurnRequest):
        env = dict(req.env)
        env.setdefault("CHOIR_AGENT", req.agent)
        path = os.environ.get("PYTHONPATH", "")
        env["PYTHONPATH"] = _PACKAGE_ROOT + (os.pathsep + path if path else "")
        return run_cli([*self.cli, *args], cwd=req.workdir or None, env=env,
                       timeout_s=max(5, min(req.timeout_s, 60)), withhold=req.withhold_env)

    def run_turn(self, req: TurnRequest) -> TurnResult:
        messages = parse_messages(req.prompt)
        lines = []
        for msg in messages:
            if msg["kind"] != "brief":
                lines.append(f"noted {msg['kind']} {msg['id']} from {msg['sender']}")
                continue
            for target, text in _ASK.findall(msg["body"]):
                res = self._bus(["send", target, text, "--parent", msg["id"],
                                 "--key", f"offline-ask-{msg['id']}-{target}"], req)
                if res.returncode != 0:
                    return self._bus_failure(res, lines)
                lines.append(f"asked {target} about {msg['id']}")
            body = (f"{req.agent} (offline) received {msg['id']} from {msg['sender']}: "
                    f"\"{_first_line(msg['body'])}\"")
            res = self._bus(["reply", msg["id"], body], req)
            if res.returncode != 0:
                return self._bus_failure(res, lines)
            lines.append(f"replied to {msg['id']}")
        if not messages:
            lines.append("no messages found in prompt")
        return TurnResult(ok=True, text="\n".join(lines), usage=None, model="offline",
                          failure=None)

    @staticmethod
    def _bus_failure(res, lines) -> TurnResult:
        if res.missing:
            return failed("missing_cli", "bus command could not be started",
                          text="\n".join(lines))
        if res.timed_out:
            return failed("timeout", "bus command did not finish", text="\n".join(lines))
        return failed("crash", f"bus command failed: {res.stderr or res.stdout}",
                      text="\n".join(lines))
