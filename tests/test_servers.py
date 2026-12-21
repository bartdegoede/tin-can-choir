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
