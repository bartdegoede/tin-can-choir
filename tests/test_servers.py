"""Agents on one local model server share a turn limit."""
import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from choir import cli
from choir.board import render_html, render_text, snapshot
from choir.bridge import Bridge
from choir.crew import AgentConfig, init_home, parse_crew
from choir.providers.base import TurnResult
from choir.store import ChoirError, Store

HOST = "model-server.local"


def local(name, host=HOST, port=1234):
    return AgentConfig(name, "local", model="vendor/m", base_url=f"http://{host}:{port}/v1")


def toml(*urls, tail=""):
    return "".join(f'[agents.a{i}]\nprovider = "local"\nbase_url = "{url}"\n'
                   for i, url in enumerate(urls)) + tail


class Settings(unittest.TestCase):
    def crew(self, text):
        return parse_crew(text, Path("."))

    def test_one_turn_per_host_by_default(self):
        crew = self.crew(toml("http://model-server.local:1234/v1",
                              "http://MODEL-SERVER.local:11434/v1", "http://other.local/v1"))
        shared = crew.server_limit("a0")
        self.assertEqual((shared.host, shared.agents, shared.parallel), (HOST, ("a0", "a1"), 1))
        self.assertEqual(crew.server_limit("a1"), shared)
        self.assertEqual(crew.server_limit("a2").agents, ("a2",))

    def test_loopback_names_are_one_host(self):
        crew = self.crew(toml("http://localhost:1/v1", "http://127.0.0.1:2/v1", "http://[::1]:3/v1",
                              tail="[servers.\"127.0.0.1\"]\nparallel = 2\n"))
        limit = crew.server_limit("a0")
        self.assertEqual((limit.host, limit.agents, limit.parallel),
                         ("localhost", ("a0", "a1", "a2"), 2))

    def test_table_sets_the_limit(self):
        crew = self.crew(toml("http://model-server.local/v1", "http://other.local/v1",
                              tail='[servers."Model-Server.local"]\nparallel = 3\n'
                                   '[servers."unused.local"]\nparallel = 2\n'))
        self.assertEqual(crew.server_limit("a0").parallel, 3)
        self.assertEqual(crew.server_limit("a1").parallel, 1)

    def test_only_local_agents_with_a_host_have_a_limit(self):
        crew = self.crew(toml("http://model-server.local/v1", "http://[::1/v1", "nonsense")
                         + '[agents.bare]\nprovider = "local"\n'
                           '[agents.cloud]\nprovider = "gateway"\n'
                           'base_url = "https://model-server.local/v1"\n'
                           '[agents.lead]\nprovider = "claude"\n')
        self.assertEqual(crew.server_limit("a0").agents, ("a0",))
        for name in ("a1", "a2", "bare", "cloud", "lead"):
            self.assertIsNone(crew.server_limit(name), name)

    def test_bad_settings_name_the_table(self):
        for table, expected in (
                ('[servers."x.local"]\nparallel = 0', "whole number of 1 or more"),
                ('[servers."x.local"]\nparallel = true', "whole number of 1 or more"),
                ('[servers."x.local"]\nparallel = "2"', "whole number of 1 or more"),
                ('[servers."x.local"]\nparallel = 1.5', "whole number of 1 or more"),
                ('[servers."x.local"]', "whole number of 1 or more"),
                ('[servers."x.local"]\nparallel = 2\nmax_turns = 2', "max_turns"),
                ("[servers.x.local]\nparallel = 2", '[servers."x.local"]'),
                ('[servers."x.local:1234"]\nparallel = 2', "host name only"),
                ('[servers."http://x.local"]\nparallel = 2', "host name only"),
                ('[servers.localhost]\nparallel = 2\n[servers."127.0.0.1"]\nparallel = 3',
                 "same host"),
                ("servers = 2", "[servers")):
            with self.subTest(table=table):
                with self.assertRaises(ChoirError) as caught:
                    self.crew(table)
                self.assertIn("servers", str(caught.exception))
                self.assertIn(expected, str(caught.exception))


class Claims(unittest.TestCase):
    agents = ("alpha", "beta", "gamma")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = datetime(2026, 1, 5, tzinfo=timezone.utc)
        self.store = self.open()

    def open(self):
        return Store(Path(self.tmp.name) / "choir.db", self.agents, clock=lambda: self.now)

    def claim(self, name, parallel=1, store=None):
        return (store or self.store).claim_wake(name, sharing=self.agents, parallel=parallel)

    def test_full_server_leaves_mail_unread(self):
        for name in ("alpha", "beta"):
            self.store.send("you", name, "work")
        turn = self.claim("alpha")
        self.assertIsNone(self.claim("beta"))
        self.assertEqual(self.store.counts()["beta"]["unread"], 1)
        self.assertEqual(self.store.turns("beta"), [])
        self.store.complete_turn(turn.id, "done")
        self.assertIsNotNone(self.claim("beta"))

    def test_released_slot_still_belongs_to_oldest_waiter(self):
        other = self.open()
        for name in self.agents:
            self.store.send("you", name, "work")
        turn = self.claim("alpha")
        self.assertIsNone(self.claim("beta", store=other))
        self.store.complete_turn(turn.id, "done")
        self.assertIsNone(self.claim("gamma", store=other))
        self.assertEqual(self.store.has_unread(), ["beta", "gamma"])
        self.assertIsNotNone(self.claim("beta"))

    def test_busy_mailbox_does_not_block_second_slot(self):
        self.store.send("you", "alpha", "work")
        self.claim("alpha", parallel=2)
        self.store.send("you", "alpha", "next")
        self.store.send("you", "beta", "work")
        self.assertIsNotNone(self.claim("beta", parallel=2))

    def test_higher_limit(self):
        for name in self.agents:
            self.store.send("you", name, "work")
        self.assertIsNotNone(self.claim("alpha", parallel=2))
        self.assertIsNotNone(self.claim("beta", parallel=2))
        self.assertIsNone(self.claim("gamma", parallel=2))

    def test_failed_and_expired_turns_free_their_place(self):
        for name in self.agents:
            self.store.send("you", name, "work")
        self.store.fail_turn(self.claim("alpha").id, "auth", "signed out")   # alpha is now held
        self.assertIsNone(self.claim("alpha"))
        self.assertIsNotNone(self.claim("beta"), "a held agent does not block the others")
        self.assertEqual(self.store.live_turns(), {"beta"})
        self.now += timedelta(hours=1)
        self.assertEqual(self.store.live_turns(), set())
        self.assertIsNone(self.claim("gamma"), "the expired brief keeps its original position")
        retry = self.claim("beta")
        self.assertIsNotNone(retry)
        self.store.complete_turn(retry.id, "done")
        self.assertIsNotNone(self.claim("gamma"))

    def test_racing_connections_cannot_exceed_the_limit(self):
        for name in self.agents:
            self.store.send("you", name, "work")
        barrier, claimed = threading.Barrier(len(self.agents)), []

        def race(name):
            store = self.open()
            barrier.wait(5)
            claimed.append(self.claim(name, store=store))
        threads = [threading.Thread(target=race, args=(n,)) for n in self.agents]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        self.assertEqual(len(claimed), 3)
        self.assertEqual([t.agent for t in claimed if t], ["alpha"])

    def test_unread_agents_are_listed_oldest_message_first(self):
        for name in ("gamma", "alpha", "beta", "gamma"):
            self.store.send("you", name, "work")
            self.now += timedelta(seconds=1)
        self.assertEqual(self.store.has_unread(), ["gamma", "alpha", "beta"])


class FakeServer:
    """Stands in for the provider and records which agents overlap."""

    def __init__(self, turn=lambda req: None):
        self.turn, self.lock = turn, threading.Lock()
        self.active, self.most, self.calls = 0, 0, []

    def run_turn(self, req):
        with self.lock:
            self.calls.append(req.agent)
            self.active += 1
            self.most = max(self.most, self.active)
        try:
            self.turn(req)
        finally:
            with self.lock:
                self.active -= 1
        return TurnResult(True, "ok", None, None)


class Running(unittest.TestCase):
    def bridge(self, server, *agents, parallel=1):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        crew = init_home(Path(tmp.name) / ".choir", list(agents))
        crew.servers[HOST] = parallel
        self.store = crew.store()
        return Bridge(crew, self.store, provider_factory=lambda a: server, timeout_s=30)

    def test_agents_on_one_host_take_turns_oldest_first(self):
        server = FakeServer(lambda req: time.sleep(0.05))
        bridge = self.bridge(server, local("alpha"), local("beta", port=11434), local("gamma"))
        for name in ("gamma", "beta", "alpha"):
            self.store.send("you", name, "work")
        self.assertEqual(bridge.run_until_quiet(), 3)
        self.assertEqual(server.most, 1)
        self.assertEqual(server.calls, ["gamma", "beta", "alpha"])

    def test_different_hosts_overlap(self):
        barrier = threading.Barrier(2)      # breaks unless both turns run at once
        server = FakeServer(lambda req: barrier.wait(5))
        bridge = self.bridge(server, local("alpha"), local("beta", host="other.local"))
        for name in ("alpha", "beta"):
            self.store.send("you", name, "work")
        bridge.run_until_quiet()
        self.assertTrue(all(entry.ok for entry in bridge.log), bridge.log)

    def test_parallel_two(self):
        barrier = threading.Barrier(2)
        server = FakeServer(lambda req: barrier.wait(5))
        names = ("alpha", "beta", "gamma", "delta")
        bridge = self.bridge(server, *map(local, names), parallel=2)
        for name in names:
            self.store.send("you", name, "work")
        bridge.run_until_quiet()
        self.assertTrue(all(entry.ok for entry in bridge.log), bridge.log)
        self.assertEqual((len(bridge.log), server.most), (4, 2))

    def test_once_does_not_stop_when_a_turn_ends_between_checks(self):
        release = threading.Event()
        bridge = self.bridge(FakeServer(lambda req: release.wait(5)), local("alpha"), local("beta"))
        for name in ("alpha", "beta"):
            self.store.send("you", name, "work")
        tick = bridge.tick

        def tick_then_finish():
            woken = tick()
            if not woken:           # beta was refused; now let alpha finish
                release.set()
                bridge.wait()
            return woken
        bridge.tick = tick_then_finish
        self.assertEqual(bridge.run_until_quiet(), 2)
        self.assertEqual(self.store.has_unread(), [])


class Visible(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.crew = init_home(Path(self.tmp.name) / ".choir", [
            AgentConfig("lead", "claude"), local("helper"), local("summarizer")])
        self.now = datetime(2026, 1, 5, tzinfo=timezone.utc)
        self.store = self.crew.store(clock=lambda: self.now)
        for name in ("helper", "summarizer"):
            self.store.send("you", name, "work")
        self.store.claim_wake("helper")

    def states(self):
        return {a["name"]: a["state"] for a in snapshot(self.crew, self.store)["agents"]}

    def run_cli(self, *argv):
        out = io.StringIO()
        env = {"CHOIR_HOME": str(self.crew.home), "CHOIR_AGENT": "", "CHOIR_TURN": ""}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(list(argv)), 0)
        return out.getvalue()

    def test_waiting_state(self):
        self.assertEqual(self.states(),
                         {"lead": "idle", "helper": "running", "summarizer": "waiting"})
        snap = snapshot(self.crew, self.store)
        row = next(l for l in render_text(snap).splitlines() if "summarizer" in l)
        self.assertIn(" waiting ", row)
        self.assertIn(">Waiting</span>", render_html(snap))
        self.crew.servers[HOST] = 2
        self.assertEqual(self.states()["summarizer"], "idle", "there is room")

    def test_expired_turn_does_not_keep_others_waiting(self):
        self.now += timedelta(hours=1)
        self.assertEqual(self.states()["summarizer"], "idle")

    def test_lead_is_told_without_the_host_name(self):
        plan = Bridge(self.crew, self.store, provider_factory=lambda a: None)._planning("lead")
        self.assertIn("helper (vendor/m, busy, 0 queued)", plan)
        self.assertIn("summarizer (vendor/m, waiting, 1 queued)", plan)
        self.assertIn("helper and summarizer share a server that runs 1 turn at a time.", plan)
        self.assertNotIn(HOST, plan)
        del self.crew.agents["helper"]
        plan = Bridge(self.crew, self.store, provider_factory=lambda a: None)._planning("lead")
        self.assertNotIn("share a server", plan)

    def test_status_and_providers_commands(self):
        self.store = self.crew.store()      # the command uses the real clock
        for turn in self.store.expire_stale():
            self.assertEqual(turn.agent, "helper")
        self.store.claim_wake("helper")
        agents = {a["name"]: a for a in json.loads(self.run_cli("status", "--json"))["agents"]}
        self.assertEqual(agents["summarizer"]["state"], "waiting")
        note = f"Runs 1 turn at a time on {HOST}, shared with summarizer."
        self.assertIn(note, self.run_cli("providers"))
        agents = {a["name"]: a for a in json.loads(self.run_cli("providers", "--json"))["agents"]}
        self.assertIn(note, agents["helper"]["notes"])
        crew_file = self.crew.home / "crew.toml"
        crew_file.write_text(toml("http://model-server.local/v1",
                                  tail=f'[servers."{HOST}"]\nparallel = 2\n'), encoding="utf-8")
        self.assertIn(f"Runs 2 turns at a time on {HOST}.", self.run_cli("providers"))
