# Tin Can Choir — architecture contract (milestone 1)

Python 3.11+, standard library only. One SQLite file per crew. No daemon is
installed machine-wide; `choir run` is a foreground process the user starts.

The product name lives only in `choir/identity.py`.

## Ownership (milestone 1)

| Path | Owner |
|---|---|
| `choir/store.py`, `choir/bridge.py`, `choir/cli.py`, `choir/crew.py`, `choir/board.py`, `tests/test_store.py`, `tests/test_bridge.py`, `tests/test_cli.py` | engineer |
| `choir/providers/*` (incl. `gateway.py`), `tests/test_providers.py`, `tests/test_gateways.py`, `tests/stubs/*` | engineer2 |
| `choir/capabilities.py`, `tests/test_capabilities.py`, `tests/fixtures/capabilities/*`, `THIRD_PARTY_NOTICES.md` | specialist |
| `README.md`, `docs/identity.md`, `choir/board_style.css` | muse |
| `tests/acceptance/*` | review |
| `pyproject.toml`, `choir/identity.py`, this file, git | producer |

Do not edit another owner's files. Propose changes by mail to the producer.

## State directory

`$CHOIR_HOME` or `./.choir/` in the project directory:

- `crew.toml` — agents (see below)
- `choir.db` — SQLite (WAL)
- `cache/` — opt-in caches (capabilities)

`crew.toml`:

```toml
[agents.lead]
provider = "offline"     # offline | claude | codex | muse | openrouter | vercel | gateway
# model and effort are optional. Absent = the provider CLI default.
# The bus never picks or substitutes these.
workdir = "."
```

## Data model (store.py)

IDs are stable, sortable, prefixed: `m_…` messages, `t_…` turns, `f_…` failures.

- **message**: id, thread, parent (id or null), sender, recipient, kind
  (`brief` | `result` | `note` | `notice`), body, created_at,
  idempotency_key (unique per sender, nullable).
- **delivery** (one per message): state `unread` → `in_turn` → `done`;
  turn_id; attempts.
- **turn**: id, agent, state (`running` | `ok` | `failed` | `expired`),
  message_ids (JSON), started_at, lease_until, ended_at, provider, model
  (as reported, may be null), usage (JSON as reported, may be null).
- **failure**: id, turn_id, agent, kind (`quota` | `auth` | `missing_cli` |
  `unsupported` | `timeout` | `crash`), detail (short, redacted), reset_at
  (nullable), created_at.

### Rules (these are the regression tests)

1. `send()` requires an exact registered recipient. Unknown → `UnknownRecipient`
   with suggestions; a name that matches more than one agent case-insensitively
   → `AmbiguousRecipient`. Never route to a fallback.
2. Same `(sender, idempotency_key)` twice returns the original message; no
   duplicate delivery.
3. Previews (`inbox`) never change delivery state.
4. `claim_wake(agent)` returns `None` if the agent has a `running` turn with a
   live lease, or has no `unread` deliveries. Otherwise it creates **one** turn
   holding **all** unread deliveries for that agent (state → `in_turn`).
5. A recipient agent that fully reads a message (`choir read ID` with
   `CHOIR_AGENT`=recipient and `CHOIR_TURN`=its running turn) adds that message
   to the running turn. When the turn completes `ok`, every message in the turn
   becomes `done`. So results the agent already picked up in a completed turn
   never cause another wake.
6. A failed or expired turn returns its deliveries to `unread` (attempts+1),
   records a failure, and posts a `notice` to each brief's sender naming the
   failure kind and turn id. The bus does **not** start another turn for that
   agent automatically after a `quota`/`auth`/`missing_cli`/`unsupported`
   failure: the agent is `held` until `choir resume AGENT` or a new reset time
   passes **and** a human/agent sends `choir resume`. No silent retries, no
   model substitution.
7. Expired lease (lost acknowledgment, crash, reconnect) → turn `expired`,
   deliveries back to `unread`, visible in `choir status`. A late
   `complete_turn` on an expired turn is rejected and recorded, not applied.
8. Every result has exactly one return message: `choir reply ID` posts a
   `result` with `parent=ID`, `thread` of the parent, recipient = parent's
   sender. If a turn finishes `ok` without the agent replying to a brief in it,
   the bridge posts the provider's final text as the reply to each unanswered
   brief in that turn (marked `auto`). Never twice for one brief.

### Clarifications (from acceptance review)

- Constructor: `Store(path, agents)` where `agents` is the list of crew names.
  Tables are `messages`, `deliveries` (keyed by `message_id`), `turns`,
  `failures`, `holds`, `events`.
- `you` is the operator. It is an implicit valid sender and recipient and is
  never listed in `crew.toml`. Every other sender must be a registered agent.
- Recipient matching: an exact, case-sensitive name match always wins. Without
  one, a single case-insensitive match is still rejected (`UnknownRecipient`
  with that name as the suggestion); two or more are `AmbiguousRecipient`.
- An expired lease is recorded as failure kind `timeout` with a detail that
  says the lease expired. It does not hold the agent; the work is claimed again
  on the next wake.
- `crash` and `timeout` do not hold the agent at once. Each one posts a notice
  (so nothing is silent) and the work may be claimed again, up to
  `MAX_ATTEMPTS` attempts per delivery; after that the agent is held like the
  other four kinds.
- `choir status` is read-only and still shows a running turn whose lease has
  passed as `lease expired` (not as busy), even before any sweep.
- A second explicit `choir reply` to the same brief is rejected
  (`AlreadyAnswered`).
- Gateway usage is stored as the response's `usage` object, unchanged.
  Whether a lane is metered is a provider feature, not a usage field.

## Bridge (bridge.py)

`choir run [--once]` loops over local SQLite only (cheap file checks; it never
calls a provider to look at an empty inbox). For each idle agent with unread
work: `claim_wake` → build prompt (full bodies of the turn's messages plus how
to reply) → `provider.run_turn(...)` → `complete_turn` / `fail_turn`. Agents run
concurrently (one thread per busy agent), one turn per agent at a time.

## Provider interface (choir/providers/base.py)

```python
@dataclass
class ProviderStatus:
    name: str; available: bool; binary: str | None; version: str | None
    features: dict[str, bool]     # e.g. {"noninteractive": True, "json_usage": True}
    notes: list[str]              # honest limits, plain English

@dataclass
class TurnRequest:
    agent: str; prompt: str; workdir: str
    model: str | None; effort: str | None    # passed through only if set
    env: dict[str, str]; timeout_s: int
    options: dict[str, str] = field(default_factory=dict)  # per-agent provider keys (gateways)

@dataclass
class Failure:
    kind: str; detail: str; reset_at: str | None

@dataclass
class TurnResult:
    ok: bool; text: str; usage: dict | None; model: str | None
    failure: Failure | None

class Provider(Protocol):
    name: str
    def detect(self) -> ProviderStatus: ...
    def run_turn(self, req: TurnRequest) -> TurnResult: ...

def get_provider(name: str) -> Provider   # in choir/providers/__init__.py
```

`offline` needs no credentials; it reads the prompt and replies
deterministically (for the demo it calls `choir reply` itself through the env
the bridge provides, like a real agent would).

## Gateways (remote, metered) — choir/providers/gateway.py

Three providers share one OpenAI-compatible chat-completions transport
(`urllib`, POST `{base_url}/chat/completions`): `openrouter` (default base
`https://openrouter.ai/api/v1`), `vercel` (default base
`https://ai-gateway.vercel.sh/v1`) and `gateway` (any OpenAI-compatible
endpoint; `base_url` required). A gateway agent is always a deliberate user
choice in `crew.toml`:

```toml
[agents.scout]
provider = "openrouter"            # or vercel | gateway
model = "vendor/model-id"          # required, passed through verbatim
api_key_env = "OPENROUTER_API_KEY" # NAME of an env var; never the key itself
# base_url = "https://..."         # required for gateway; optional override otherwise
```

Rules:
- G1 Never a fallback. No code path switches an agent to a gateway (or one
  gateway to another) because a subscription lane failed. Agents/humans
  re-address work themselves.
- G2 Metered, remote lane is labelled: `detect()` sets
  `features["metered"]=True, features["remote"]=True`; subscription CLIs set
  both False. `choir status`, `providers`, `board` and `capabilities` show
  "remote, metered (billed by the gateway)" vs "local subscription".
- G3 Missing model, missing `api_key_env`, or the env var unset → `auth` /
  `unsupported` failure before any network call. A literal key in
  `crew.toml` (`api_key = ...`) is refused with a clear message.
- G4 Secrets never leave the Authorization header: not in prompts, receipts,
  failure detail, usage, logs, exceptions or the board. Failure details are
  redacted (the key value and any `Bearer …`/`sk-…` shaped token).
- G5 HTTP 429 → `quota` with `reset_at` from `Retry-After` / reset headers if
  present; 401/403 → `auth`; 404/400 model errors → `unsupported`; timeouts →
  `timeout`; other → `crash`. Usage from the response `usage` object as
  reported; `model` as reported by the response.
- G6 Text-only: a gateway turn returns text; the bridge auto-posts it as the
  reply (rule on auto replies). It has no tools, no workdir access.
- Tests use a local `http.server` stub on 127.0.0.1 only. No real calls.

## Capabilities (capabilities.py)

Opt-in: `choir capabilities fetch` downloads Prime Radiant's JSON to
`cache/capabilities.json` with fetch time and source version. `choir
capabilities [--json]` shows the cached evidence joined with the local crew,
detected providers, and recent observed usage/failures — evidence for agents,
never a router. Offline: says no cache and how to fetch. Credit and links
shown on every output.

## CLI (cli.py)

```
choir init [--demo]          create .choir/ with crew.toml (demo = offline crew)
choir send TO BODY [--thread T] [--parent ID] [--key K] [--from NAME]
choir reply ID BODY
choir inbox [AGENT]          previews only
choir read ID                full message (counts as pickup only rule 5)
choir thread ID              full correlated chain
choir status                 agents, turns, unread, held, failures, capacity notes
choir run [--once]           the bridge
choir resume AGENT
choir providers              detect() for each provider
choir capabilities [fetch|--json]
choir demo                   offline end-to-end in a temp home; prints each step
choir board [--html PATH]    activity + capacity view (static HTML from style)
choir uninstall              prints exactly what to remove; removes .choir/ with --yes
```

`--from` defaults to `$CHOIR_AGENT`, else `you`.
