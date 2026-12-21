"""The command line, end to end, in temporary folders with no credentials."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from choir import cli

ROOT = Path(__file__).resolve().parents[1]


def run(*argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env or {}, clear=False), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("CHOIR_") and "KEY" not in k and "TOKEN" not in k}
    env.update(PYTHONPATH=str(ROOT), **extra)
    return env


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = str(Path(self.tmp.name) / ".choir")
        self.env = {"CHOIR_HOME": self.home, "CHOIR_AGENT": "", "CHOIR_TURN": ""}
        code, out, _ = self.choir("init", "--demo")
        self.assertEqual(code, 0, out)

    def tearDown(self):
        self.tmp.cleanup()

    def choir(self, *argv, **env):
        return run(*argv, env={**self.env, **env})


class Memory(CliCase):
    def test_project_assessments_visible_offline_without_sending_mail(self):
        from choir.crew import load_crew
        store = load_crew(Path(self.home)).store()
        brief = store.send("you", "helper", "private request", model="requested")
        turn = store.claim_wake("helper", provider="example")
        store.complete_turn(turn.id, "private answer", model="actual")
        self.assertEqual(self.choir("report", brief.id, "--task", "tests",
                                    "--outcome", "two corrections", "--evidence", "private")[0], 0)
        code, out, _ = self.choir("memory", "--task", "tests", "--model", "actual")
        self.assertEqual(code, 0)
        items = json.loads(out)
        self.assertEqual(items[0]["id"], brief.id)
        self.assertNotIn("private", out)
        self.assertEqual(json.loads(self.choir("capabilities", "--json")[1])["assessments"], items)
        self.assertIn("two corrections", self.choir("capabilities")[1])
        self.assertEqual(store.unread_count("you"), 1)


class Demo(unittest.TestCase):
    def test_demo_offline_end_to_end(self):
        with tempfile.TemporaryDirectory() as fake_home:
            proc = subprocess.run([sys.executable, "-m", "choir.cli", "demo"], cwd=fake_home,
                                  env=clean_env(HOME=fake_home), capture_output=True, text=True,
                                  timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            out = proc.stdout
            for needle in ("You send a brief to lead", "wake lead", "wake helper",
                           "Your inbox", "lead -> you", "Thread for m_", "helper -> lead",
                           "Status", "not reported by provider", "Done", "demo folder removed"):
                self.assertIn(needle, out)
            self.assertEqual(list(Path(fake_home).iterdir()), [])   # left nothing behind
            self.assertNotIn(fake_home, out)


class Basics(CliCase):
    def test_send_inbox_read_reply_thread(self):
        code, out, _ = self.choir("send", "lead", "Measure the porch step.", "--key", "k1")
        self.assertEqual(code, 0)
        mid = out.split()[1]
        _, again, _ = self.choir("send", "lead", "Measure the porch step.", "--key", "k1")
        self.assertEqual(again.split()[1], mid)
        _, inbox, _ = self.choir("inbox", "lead")
        self.assertEqual(inbox.count(mid), 1)
        self.assertIn("unread", inbox)
        _, full, _ = self.choir("read", mid)
        self.assertIn("Measure the porch step.", full)
        _, inbox2, _ = self.choir("inbox", "lead")
        self.assertIn("unread", inbox2)     # reading outside a turn is not pickup
        code, out, _ = self.choir("reply", mid, "41 cm", CHOIR_AGENT="lead")
        self.assertEqual(code, 0, out)
        code, _, err = self.choir("reply", mid, "again", CHOIR_AGENT="lead")
        self.assertEqual(code, 2)
        self.assertIn("already has its result", err)
        _, thread, _ = self.choir("thread", mid)
        self.assertIn("you -> lead", thread)
        self.assertIn("lead -> you", thread)
        self.assertIn(f"parent={mid}", thread)

    def test_unknown_recipient_suggests(self):
        code, _, err = self.choir("send", "helpr", "hi")
        self.assertEqual(code, 3)
        self.assertIn("helper", err)

    def test_read_in_turn_is_pickup_and_broken_pipe_is_not(self):
        from choir.crew import load_crew
        store = load_crew(Path(self.home)).store()
        store.send("you", "lead", "first")
        turn = store.claim_wake("lead")
        second = store.send("you", "lead", "second")
        third = store.send("you", "lead", "third")

        class Broken(io.StringIO):
            def write(self, s):
                raise BrokenPipeError()
        with mock.patch.dict(os.environ, {**self.env, "CHOIR_AGENT": "lead",
                                          "CHOIR_TURN": turn.id}), \
                mock.patch.object(sys, "stdout", Broken()):
            self.assertEqual(cli.main(["read", third.id]), 1)
        self.assertEqual(store.get(third.id).state, "unread")

        code, _, _ = self.choir("read", second.id, CHOIR_AGENT="lead", CHOIR_TURN=turn.id)
        self.assertEqual(code, 0)
        self.assertEqual(store.get(second.id).state, "in_turn")
        store.complete_turn(turn.id, "ok")
        self.assertEqual(store.get(second.id).state, "unread")
        self.assertEqual(store.get(third.id).state, "unread")

    def test_status_states_unknowns(self):
        code, out, _ = self.choir("status")
        self.assertEqual(code, 0)
        self.assertIn("capacity: not reported by provider", out)
        self.assertIn("Not known", out)
        code, out, _ = self.choir("status", "--json")
        self.assertIn('"capacity": "not reported by provider"', out)

    def test_run_once_and_resume(self):
        self.choir("send", "lead", "hello")
        code, out, _ = self.choir("run", "--once")
        self.assertEqual(code, 0, out)
        self.assertIn("wake lead", out)
        _, inbox, _ = self.choir("inbox", "you")
        self.assertIn("lead -> you", inbox)
        code, out, _ = self.choir("resume", "lead")
        self.assertIn("was not held", out)

    def test_board_html(self):
        self.choir("send", "lead", "<script>alert(1)</script>")
        path = Path(self.tmp.name) / "board.html"
        code, out, _ = self.choir("board", "--html", str(path))
        self.assertEqual(code, 0)
        page = path.read_text()
        for needle in ("lead", "helper", "1 unread", "Recent turns", "Failures",
                       "not reported by provider", "primeradiant.com/model-capabilities",
                       "Prime Radiant", "creativecommons.org/licenses/by/4.0"):
            self.assertIn(needle, page)
        self.assertNotIn("<script>alert", page)
        css = ROOT / "choir" / "board_style.css"
        if css.exists():
            self.assertIn(css.read_text()[:60], page)
        code, out, _ = self.choir("board")
        self.assertIn("lead", out)

    def test_capabilities_offline_and_providers(self):
        code, out, _ = self.choir("capabilities")
        self.assertEqual(code, 0)
        self.assertIn("Prime Radiant", out)
        code, out, _ = self.choir("providers")
        self.assertEqual(code, 0)
        self.assertIn("offline", out)

    def test_init_refuses_overwrite_and_agent_specs(self):
        code, _, err = self.choir("init")
        self.assertEqual(code, 2)
        self.assertIn("already exists", err)
        other = str(Path(self.tmp.name) / "two")
        code, out, _ = run("init", "--agent", "lead=claude", "--agent", "second=codex:some-model",
                           env={"CHOIR_HOME": other})
        self.assertEqual(code, 0, out)
        toml = (Path(other) / "crew.toml").read_text()
        self.assertIn('provider = "claude"', toml)
        self.assertIn('model = "some-model"', toml)
        self.assertNotIn("[agents.helper]", toml)
        code, _, err = run("init", "--agent", "x=nope", env={"CHOIR_HOME": other + "3"})
        self.assertEqual(code, 2)

    def test_crew_rejects_inline_credentials(self):
        from choir.crew import parse_crew
        from choir.store import ChoirError
        with self.assertRaises(ChoirError):
            parse_crew('[agents.a]\nprovider="openrouter"\napi_key="x"\n', Path(self.home))
        crew = parse_crew('[agents.a]\nprovider="openrouter"\nmodel="v/m"\n'
                          'api_key_env="SOME_KEY"\nbase_url="http://127.0.0.1:9"\n', Path(self.home))
        self.assertTrue(crew.agents["a"].metered)
        self.assertEqual(crew.agents["a"].config()["api_key_env"], "SOME_KEY")

    def test_state_folder_ignores_itself(self):
        ignore = Path(self.home) / ".gitignore"
        self.assertEqual(ignore.read_text(), "*\n")
        ignore.write_text("*\n# mine\n")             # an existing file is left alone
        code, out, _ = self.choir("init", "--demo", "--force")
        self.assertEqual(code, 0, out)
        self.assertEqual(ignore.read_text(), "*\n# mine\n")
        demo_tmp = Path(self.tmp.name) / "demo"
        demo_tmp.mkdir()
        with mock.patch.object(cli.tempfile, "mkdtemp", return_value=str(demo_tmp)):
            code, out, _ = run("demo", "--keep")
        self.assertEqual(code, 0, out)
        self.assertEqual((demo_tmp / ".choir" / ".gitignore").read_text(), "*\n")

    def test_uninstall(self):
        code, out, _ = self.choir("uninstall")
        self.assertEqual(code, 0)
        self.assertTrue(Path(self.home).exists())
        self.assertIn("pip uninstall", out)
        stranger = Path(self.tmp.name) / "notours"
        stranger.mkdir()
        (stranger / "keep.txt").write_text("x")
        code, _, err = run("uninstall", "--yes", env={"CHOIR_HOME": str(stranger)})
        self.assertEqual(code, 2)
        self.assertTrue((stranger / "keep.txt").exists())
        code, out, _ = self.choir("uninstall", "--yes")
        self.assertEqual(code, 0)
        self.assertFalse(Path(self.home).exists())


class Gateways(CliCase):
    SECRET = "-".join(("sk", "test", "not", "a", "real", "key", "123456"))  # built, not literal

    def write_crew(self, extra=""):
        (Path(self.home) / "crew.toml").write_text(
            '[agents.lead]\nprovider = "offline"\n\n'
            '[agents.scout]\nprovider = "openrouter"\nmodel = "vendor/model-x"\n'
            'api_key_env = "CHOIR_TEST_GATEWAY_KEY"\nbase_url = "http://127.0.0.1:9"\n' + extra,
            encoding="utf-8")

    def test_gateway_crew_parses_with_options(self):
        from choir.crew import parse_crew
        for prov in ("openrouter", "vercel", "gateway"):
            crew = parse_crew(f'[agents.g]\nprovider="{prov}"\nmodel="m"\n'
                              'api_key_env="K"\nbase_url="https://example.invalid/v1"\n',
                              Path(self.home))
            a = crew.agents["g"]
            self.assertTrue(a.metered)
            self.assertEqual(a.options(), {"api_key_env": "K",
                                           "base_url": "https://example.invalid/v1"})

    def test_local_crew_parses_with_unknown_billing(self):
        from choir.crew import parse_crew
        a = parse_crew('[agents.h]\nprovider="local"\nmodel="m"\n'
                       'base_url="http://model-server.local:1234/v1"\n', Path(self.home)).agents["h"]
        self.assertIsNone(a.metered)
        self.assertTrue(a.endpoint)
        self.assertEqual(a.options(), {"base_url": "http://model-server.local:1234/v1"})

    def test_literal_api_key_refused_without_echo(self):
        from choir.crew import parse_crew
        from choir.store import ChoirError
        with self.assertRaises(ChoirError) as cm:
            parse_crew(f'[agents.g]\nprovider="openrouter"\napi_key="{self.SECRET}"\n',
                       Path(self.home))
        self.assertIn("agents.g.api_key", str(cm.exception))
        self.assertIn("api_key_env", str(cm.exception))
        self.assertNotIn(self.SECRET, str(cm.exception))
        # Through the CLI as well.
        self.write_crew(f'api_key = "{self.SECRET}"\n')
        code, out, err = self.choir("status")
        self.assertEqual(code, 2)
        self.assertIn("api_key", err)
        self.assertNotIn(self.SECRET, out + err)

    def test_status_board_providers_label_lanes_and_never_print_keys(self):
        self.write_crew()
        env = {"CHOIR_TEST_GATEWAY_KEY": self.SECRET}
        code, out, _ = run("status", env={**self.env, **env})
        self.assertEqual(code, 0, out)
        scout = next(l for l in out.splitlines() if l.strip().startswith("scout"))
        lead = next(l for l in out.splitlines() if l.strip().startswith("lead"))
        self.assertIn("remote, metered (billed by the gateway)", scout)
        self.assertNotIn("metered", lead)
        self.assertIn("$CHOIR_TEST_GATEWAY_KEY", out)      # the NAME is fine
        for argv in (("status", "--json"), ("board",), ("providers",), ("providers", "--json")):
            code, out, err = run(*argv, env={**self.env, **env})
            self.assertEqual(code, 0, (argv, err))
            self.assertNotIn(self.SECRET, out + err, argv)
            self.assertIn("remote, metered (billed by the gateway)", out, argv)
        code, out, _ = run("providers", env={**self.env, **env})
        self.assertIn("local subscription", out)
        html_path = Path(self.tmp.name) / "board.html"
        run("board", "--html", str(html_path), env={**self.env, **env})
        page = html_path.read_text()
        self.assertIn("remote, metered", page)
        self.assertNotIn(self.SECRET, page)

    def test_local_agent_is_never_called_metered(self):
        (Path(self.home) / "crew.toml").write_text(
            '[agents.helper]\nprovider = "local"\nmodel = "vendor/model-x"\n'
            'base_url = "http://127.0.0.1:9/v1"\n', encoding="utf-8")
        for argv in (("status",), ("board",), ("capabilities",)):
            code, out, err = run(*argv, env=self.env)
            self.assertEqual(code, 0, (argv, err))
            self.assertIn("self-hosted (configured)", out, argv)
            self.assertNotIn("no per-use", out, argv)
            self.assertNotIn("remote, metered", out, argv)
            self.assertNotIn("billed", out, argv)
        html_path = Path(self.tmp.name) / "board.html"
        run("board", "--html", str(html_path), env=self.env)
        self.assertIn("Local model", html_path.read_text())
        self.assertNotIn("metered", html_path.read_text())

    def test_local_agent_is_not_called_free_whatever_its_url(self):
        (Path(self.home) / "crew.toml").write_text(
            '[agents.helper]\nprovider = "local"\nmodel = "vendor/model-x"\n'
            'base_url = "https://openrouter.ai/api/v1"\n', encoding="utf-8")
        for argv in (("status",), ("board",), ("capabilities",), ("providers",)):
            code, out, err = run(*argv, env=self.env)
            self.assertEqual(code, 0, (argv, err))
            self.assertNotIn("no per-use", out.lower(), argv)
        code, out, _ = run("providers", env=self.env)
        self.assertIn("Check where openrouter.ai runs and whether it bills per use.", out)
        for command in ("status", "capabilities", "providers"):
            data = json.loads(run(command, "--json", env=self.env)[1])
            if command == "status":
                self.assertIsNone(data["agents"][0]["metered"])
                continue
            row = (data["agents"][0] if command == "capabilities" else
                   next(r for r in data["providers"] if r["name"] == "local"))
            self.assertIsNone(row["features"]["remote"])
            self.assertIsNone(row["features"]["metered"])
        self.assertIn("Unknown · metered, remote", run("capabilities", env=self.env)[1])

    def test_providers_checks_each_configured_endpoint(self):
        (Path(self.home) / "crew.toml").write_text(
            '[agents.helper]\nprovider = "local"\nmodel = "vendor/model-x"\n'
            'base_url = "http://model-server.local:1234/v1"\n'
            'api_key_env = "CHOIR_TEST_GATEWAY_KEY"\n\n'
            '[agents.bare]\nprovider = "local"\nbase_url = "http://127.0.0.1:9/v1"\n',
            encoding="utf-8")
        env = {**self.env, "CHOIR_TEST_GATEWAY_KEY": self.SECRET}
        code, out, err = run("providers", env=env)
        self.assertEqual(code, 0, err)
        crew = out[out.index("Your crew:"):]
        helper = crew[crew.index("helper"):crew.index("bare")]
        self.assertIn("available", helper)
        self.assertNotIn("not available", helper)
        self.assertNotIn("set base_url", helper)
        self.assertIn("The API key is sent unencrypted over plain http.", helper)
        bare = crew[crew.index("bare"):]
        self.assertIn("not available", bare)
        self.assertIn("pass --model with each brief", bare)
        summary = out.split("Your crew:")[0].split("\nlocal ")[1]
        self.assertIn("1 of 2 ready", summary)
        self.assertNotIn("set base_url", summary)
        self.assertNotIn("not available", summary)
        code, out, err = run("providers", "--json", env=env)
        self.assertEqual(code, 0, err)
        local = next(r for r in json.loads(out)["providers"] if r["name"] == "local")
        self.assertTrue(local["available"])
        self.assertNotIn("set base_url", str(local["notes"]))
        agents = {a["name"]: a for a in json.loads(out)["agents"]}
        self.assertTrue(agents["helper"]["available"])
        self.assertIn("The API key is sent unencrypted over plain http.", agents["helper"]["notes"])
        self.assertFalse(agents["bare"]["available"])
        self.assertNotIn("available", agents.get("lead", {}))
        self.assertNotIn(self.SECRET, out)
        code, out, _ = run("status", env=env)
        bare = next(l for l in out.splitlines() if l.strip().startswith("bare"))
        self.assertIn("model: none set", bare)
        self.assertNotIn("CLI default", bare)
        html = Path(self.tmp.name) / "board.html"
        self.assertEqual(run("board", "--html", str(html), env=env)[0], 0)
        self.assertIn("Configured model </span>None set", html.read_text().split("<b>bare</b>")[1])

    def test_lane_label_comes_from_features(self):
        from choir.board import lane_label
        self.assertEqual(lane_label("claude", {})[1], False)
        self.assertEqual(lane_label("claude", None)[0], "local subscription")
        self.assertEqual(lane_label("x", {"metered": True, "remote": True}),
                         ("remote, metered (billed by the gateway)", True))

    def test_init_adds_no_gateway_but_shows_example(self):
        other = str(Path(self.tmp.name) / "fresh")
        code, out, _ = run("init", env={"CHOIR_HOME": other})
        self.assertEqual(code, 0, out)
        toml = (Path(other) / "crew.toml").read_text()
        from choir.crew import parse_crew
        self.assertFalse(any(a.metered for a in parse_crew(toml, Path(other)).agents.values()))
        self.assertIn('# provider = "openrouter"', toml)
        self.assertIn('# provider = "local"', toml)
        self.assertIn("# api_key_env", toml)


if __name__ == "__main__":
    unittest.main()
