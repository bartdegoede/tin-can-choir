"""Where the crew lives (state directory) and who is in it (crew.toml)."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .identity import DEFAULT_HOME_DIRNAME, HOME_ENV
from .store import RESERVED, ChoirError, Store

CREW_FILE = "crew.toml"
DB_FILE = "choir.db"
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
# Local subscription lanes, the offline demo, deliberate remote gateways, and
# the user's own model server.
KNOWN_PROVIDERS = ("offline", "claude", "codex", "muse", "openrouter", "vercel", "gateway",
                   "local")
METERED_PROVIDERS = ("openrouter", "vercel", "gateway")
# Reached over HTTP: text in, text out. These agents have no tools.
ENDPOINT_PROVIDERS = METERED_PROVIDERS + ("local",)
LOCAL_KEYS = ("upstream_model", "quantization")
BASE_KEYS = ("provider", "model", "effort", "workdir", "api_key_env", "base_url") + LOCAL_KEYS


@dataclass
class AgentConfig:
    name: str
    provider: str
    model: str | None = None          # None = the provider CLI default
    effort: str | None = None         # None = the provider CLI default
    workdir: str = "."
    api_key_env: str | None = None    # endpoints: NAME of the env var, never the key
    base_url: str | None = None       # endpoints: explicit URL
    extra: dict = field(default_factory=dict)
    upstream_model: str | None = None
    quantization: str | None = None

    def local_identity(self, override=None):
        """Snapshot the configured variant, never guessing from server or file names."""
        if self.provider != "local":
            return {}
        model = override or self.model
        if not model:
            return {}
        identity = {"local_model": model}
        if model == self.model:
            identity.update({k: getattr(self, k) for k in LOCAL_KEYS if getattr(self, k)})
        return identity

    def model_label(self):
        if not self.model:
            return "no model set, give one with --model" if self.endpoint else "default"
        labels = [self.model]
        if self.provider == "local":
            if self.upstream_model:
                labels.append(f"upstream {self.upstream_model}")
            if self.quantization:
                labels.append(f"quantization {self.quantization}")
        return " · ".join(labels)

    @property
    def metered(self) -> bool | None:
        return None if self.provider == "local" else self.provider in METERED_PROVIDERS

    @property
    def endpoint(self) -> bool:
        return self.provider in ENDPOINT_PROVIDERS

    def options(self) -> dict[str, str]:
        """Per-agent provider settings for TurnRequest.options (names, never keys)."""
        return {k: v for k, v in (("api_key_env", self.api_key_env),
                                  ("base_url", self.base_url)) if v}

    def config(self) -> dict:
        """Everything from crew.toml for this agent (no secrets live there)."""
        out = {k: getattr(self, k) for k in BASE_KEYS if getattr(self, k) is not None}
        out.update(self.extra)
        return out


@dataclass
class Crew:
    home: Path
    agents: dict[str, AgentConfig]

    @property
    def db_path(self) -> Path:
        return self.home / DB_FILE

    def store(self, **kw) -> Store:
        return Store(self.db_path, self.agents.keys(), **kw)

    def workdir(self, agent: AgentConfig) -> Path:
        path = Path(os.path.expanduser(agent.workdir))
        return path if path.is_absolute() else (self.home.parent / path).resolve()


def find_home(start: Path | None = None) -> Path:
    """$CHOIR_HOME, else the nearest .choir/ in this or a parent directory, else ./.choir."""
    env = os.environ.get(HOME_ENV)
    if env:
        return Path(env).expanduser().resolve()
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        if (d / DEFAULT_HOME_DIRNAME / CREW_FILE).is_file():
            return d / DEFAULT_HOME_DIRNAME
    return here / DEFAULT_HOME_DIRNAME


def parse_crew(text: str, home: Path) -> Crew:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ChoirError(f"{CREW_FILE} is not valid TOML: {exc}") from None
    agents: dict[str, AgentConfig] = {}
    for name, table in (data.get("agents") or {}).items():
        if not NAME_RE.match(name) or name.lower() in RESERVED:
            raise ChoirError(f"Agent name {name!r} is not allowed. Use letters, digits, - or _, "
                             f"start with a letter, and avoid {', '.join(RESERVED)}.")
        if not isinstance(table, dict) or not table.get("provider"):
            raise ChoirError(f"Agent {name!r} needs a provider (one of "
                             f"{', '.join(KNOWN_PROVIDERS)}).")
        base = {k: table[k] for k in BASE_KEYS if k in table}
        for k in base:
            if not isinstance(base[k], str):
                raise ChoirError(f"agents.{name}.{k} must be a string.")
        for k in LOCAL_KEYS:
            if k not in base:
                continue
            if base["provider"] != "local" or not base.get("model"):
                raise ChoirError(f"agents.{name}.{k} requires a local agent with a configured model.")
            if not re.fullmatch(r"[A-Za-z0-9_.:/+-]{1,160}", base[k]):
                raise ChoirError(f"agents.{name}.{k} must be a short identifier.")
        secret_keys = [k for k in table if k.lower() in ("api_key", "apikey", "key")
                       or k.lower().endswith(("token", "secret", "password"))]
        if secret_keys:
            # Name the field, never echo its value.
            raise ChoirError(f"agents.{name}.{secret_keys[0]} looks like a credential, and "
                             "credentials never go in crew.toml. Put the key in an environment "
                             "variable and write its NAME instead, for example "
                             'api_key_env = "OPENROUTER_API_KEY".')
        extra = {k: v for k, v in table.items() if k not in BASE_KEYS}
        agents[name] = AgentConfig(name=name, extra=extra, **base)
    return Crew(home=home, agents=agents)


def load_crew(home: Path | None = None) -> Crew:
    home = home or find_home()
    path = home / CREW_FILE
    if not path.is_file():
        raise ChoirError(f"Missing {home.name}/{path.name}. Run `choir init` or set {HOME_ENV} "
                         "to an existing configuration directory.")
    return parse_crew(path.read_text(encoding="utf-8"), home)


def _q(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


TEMPLATE_FOOTER = """
# Define one table per agent. Use the table name as the message recipient.
# The claude, codex and muse providers use the corresponding CLI login.
# Omit model and effort to use the provider defaults.
#
# [agents.builder]
# provider = "claude"
# workdir = "."
#
# [agents.second-opinion]
# provider = "codex"
#
# Remote, metered gateways are opt-in and billed per call by the gateway.
# They are never used as a fallback. Name the environment variable that holds
# the key; the key itself never goes in this file.
#
# [agents.wide-reader]
# provider = "openrouter"            # or "vercel", or "gateway" for any compatible endpoint
# model = "vendor/model-name"        # required; passed through as written
# api_key_env = "OPENROUTER_API_KEY" # the variable's NAME (vercel: AI_GATEWAY_API_KEY)
# base_url = "https://..."           # required for "gateway"; optional otherwise
#
# A model server you run (LM Studio, Ollama or similar). Text only.
#
# [agents.own-model]
# provider = "local"
# model = "vendor/model-name"        # as the server names it
# base_url = "http://localhost:1234/v1"
# upstream_model = "vendor/model-name"  # optional Prime Radiant ID or alias
# quantization = "Q4_K_M"               # optional label for this served variant
"""


def render_crew(agents: list[AgentConfig]) -> str:
    lines = ["# Tin Can Choir agent configuration", ""]
    for a in agents:
        lines.append(f"[agents.{a.name}]")
        for k in BASE_KEYS:
            v = getattr(a, k)
            if v is not None and not (k == "workdir" and v == "."):
                lines.append(f"{k} = {_q(v)}")
        lines.append("")
    return "\n".join(lines) + TEMPLATE_FOOTER


DEMO_AGENTS = [AgentConfig("lead", "offline"), AgentConfig("helper", "offline")]


def init_home(home: Path, agents: list[AgentConfig] | None = None, *,
              force: bool = False) -> Crew:
    home.mkdir(parents=True, exist_ok=True)
    path = home / CREW_FILE
    if path.exists() and not force:
        raise ChoirError(f"{path.name} already exists in {home.name}/; edit it, or pass --force "
                         "to overwrite.")
    agents = agents or DEMO_AGENTS
    names = [a.name for a in agents]
    if len({n for n in names}) != len(names):
        raise ChoirError("Agent names must be unique.")
    text = render_crew(agents)
    crew = parse_crew(text, home)          # validate before writing
    path.write_text(text, encoding="utf-8")
    ignore = home / ".gitignore"           # private state: never committed by accident
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    crew.store()
    return crew


def parse_agent_spec(spec: str) -> AgentConfig:
    """`name=provider` or `name=provider:model` from `choir init --agent`."""
    name, sep, rest = spec.partition("=")
    if not sep or not rest:
        raise ChoirError(f"--agent wants NAME=PROVIDER (for example lead=claude), got {spec!r}.")
    provider, _, model = rest.partition(":")
    if provider not in KNOWN_PROVIDERS:
        raise ChoirError(f"Unknown provider {provider!r}. Known: {', '.join(KNOWN_PROVIDERS)}.")
    return AgentConfig(name=name.strip(), provider=provider, model=model or None)
