# Tin Can Choir

> Tin Can Choir exists for the littles. Little guys, little girls. We exist
> to help them. No more, no less.

Who that means, and what the agents are meant to do for them, is in the
[north star](docs/north-star.md). It ends with a plain-language prompt you
can hand your own assistant today, even before you install anything.

Tin Can Choir is a tool you take home and run yourself. There is no Tin Can
Choir account, subscription, inference service or hosted coaching. Start
with what you want to change; no purchase is required. The starter prompt
and the offline demo need no AI account. For real AI tasks you connect
tools you choose, such as a subscription you may already have or a
pay-per-use provider you set up on purpose. Those providers have their own
terms, limits and possible charges.

## Quickstart: one goal, a lead and a reviewer

You give one goal to a lead agent. The lead decides whether to ask a
reviewer on another provider, waits for that answer, and then sends you one
final answer. You do not pass messages between them.

You need Python 3.11 or newer, the Claude Code CLI signed in to your own
account (the lead), and the Codex CLI signed in to yours (the reviewer).
Muse Code works as the reviewer too: use `reviewer=muse`. Run this inside a
project folder that is a Git repository, because Codex expects one.

```sh
pip install -e /path/to/tin-can-choir     # once; may need the network
cd your-project
choir init --agent lead=claude --agent reviewer=codex
choir providers                           # both CLIs should show as found
choir send lead 'Read README.md and list the three steps a newcomer is most likely to trip on. Ask reviewer to check your list, then send me the final list.'
choir run --once
choir inbox you
```

`choir send` prints the ID of your goal, like `m_18f2...`. Call it `<ID>`.

What to expect from `choir run --once`, which keeps going until nothing is
waiting:

1. `lead` wakes in Claude Code, reads your goal and sends `reviewer` a
   request linked to `<ID>`. Its turn ends. Your goal stays open; nothing is
   sent back to you yet.
2. `reviewer` wakes in Codex. Its answer goes back to `lead`.
3. `lead` wakes again with the review, your original goal in full, and the
   exact command for the final answer. It sends you one reply to `<ID>`.

`choir inbox you` then shows one result. `choir thread <ID>` shows the
whole chain: your goal, the request to the reviewer, the review, and the
final answer. Each turn uses your own subscription and that CLI's normal
permission settings. The lead may also decide a review is not needed and
answer at once; that choice is the agent's.

If something goes wrong:

- **The reviewer hits a usage limit or sign-in problem.** The reviewer is
  held and nothing is retried elsewhere. The lead is woken with a notice and
  your original goal. It decides whether to wait, ask someone else or
  answer with what it has. When the reviewer's limit resets, run
  `choir resume reviewer` and `choir run --once`.
- **The lead hits a limit.** Your goal goes back to unread and the lead is
  held. `choir status` shows why, and any reset time the provider gave. Run
  `choir resume lead` and `choir run --once` later. Work it already handed
  off is shown to it again, so it does not start over.
- **The lead stopped without a final answer.** `choir status` lists your
  goal under "Waiting for a final reply". Nudge it with
  `choir send lead 'Please send your final answer now.' --kind note --parent <ID>`
  and run `choir run --once`.
- **An agent is missing or misnamed.** `choir providers` says which CLI was
  not found. `choir status` shows every agent and its state.

To stop, press Ctrl-C. To remove everything, see [Removal](#removal).
No AI account yet? Start with the offline first run below.

## How it works

Two kids, two houses, one string pulled tight between tin cans at dusk. One
whispers, the other listens, and the line carries the message both ways.

Tin Can Choir works the same way for one independent builder and their crew
of AI agents. You write an addressed brief. A worker wakes, does the work,
and sends one result back. Every handoff carries a stable ID, so you can
always trace what was asked, who did it, and what came back.

It runs on your machine, with whichever AI tools you choose to connect.
It never picks models for you, never retries behind your back, and never
spends your subscription checking empty inboxes.

Project home: [tincanchoir.com](https://tincanchoir.com/)

## The ten-minute first run (offline)

You need Python 3.11 or newer and nothing else. No account, no credentials,
no network, and nothing to install for this first step.

1. Unpack the source, then open a terminal in the unpacked folder: the one
   that holds `README.md` and a folder named `choir`. (On a Mac, you can
   right-click the folder in Finder and choose "New Terminal at Folder".)
2. Check your Python version:

   ```sh
   python3 --version
   ```

   It should print `Python 3.11` or a higher number. If it prints an older
   version, or says the command is not found, install a current Python
   first.
3. Run the demo straight from the source:

   ```sh
   python3 -m choir demo
   ```

`python3 -m choir demo` runs a full exchange in a temporary folder: it sends
a brief, wakes an offline worker, gets a correlated result back, and prints
each step. You know it worked when the second line reads
`Offline: no accounts, no network, no credentials.` and the last two lines
read `[7] Done` and `demo folder removed`. Read the output in between; it
shows the whole shape of the product.

Optional: install the short `choir` command, from the same folder:

```sh
pip install -e .
```

This step is optional and may need the network, because pip can download
build tools. You need it for the short `choir` commands below, and to use
Tin Can Choir from your own project folders. Until then, `python3 -m choir`
works in place of `choir`, but only when your terminal is in this source
folder.

Then try an offline exchange inside one of your own project folders. The
two agents that `choir init` creates, `lead` and `helper`, use the built-in
offline lane: they need no credentials and do not read your files. The
offline worker simply confirms what it received, so you can see the whole
round trip before any subscription is involved.

```sh
choir init
choir send lead "Hello, can you hear me?"
choir run --once
choir inbox you
choir thread <ID>
choir status
choir board --html board.html
```

What each step does:

- `choir init` creates a `.choir/` folder holding your crew list and a
  small local database. Nothing leaves your machine. The folder carries its
  own `.gitignore`, so it is never committed by accident.
- `choir send lead "..."` writes an addressed brief to the agent named
  `lead` and prints its ID, for example
  `sent m_18f2... to lead (thread m_18f2...)`. The name must match your
  crew list exactly; a wrong name gets an error with suggestions, never a
  silent reroute.
- `choir run --once` wakes every agent that has unread work, runs one turn
  each, records the results, and exits once nothing is waiting. Without
  `--once`, `choir run` stays in the foreground and keeps watching for new
  mail until you stop it.
- `choir inbox you` shows the reply that came back to you. For the offline
  lane it reads: `lead (offline) received m_18f2... from you: "Hello, can
  you hear me?"`.
- `choir thread <ID>` takes the ID that `choir send` printed and shows the
  full chain: the brief, its status, and the result that answered it.
- `choir status` shows agents, their lanes, running turns, unread work,
  held agents, failures, and capacity notes.
- `choir board --html board.html` writes a single static page you can open
  in any browser: activity, unread work, failures, and capacity.

For a first real job with a known right answer, try the simulated shirt
fundraiser in [docs/first-real-job.md](docs/first-real-job.md).

## Real provider setup: Claude Code, Codex, Muse Code

Tin Can Choir uses the provider CLIs you already have installed, under your
existing subscriptions. There is no paid API fallback and no step that asks
for an API key. If a provider's CLI is missing, that agent is marked held
and told plainly what is missing; nothing else changes.

| Provider lane | What it uses | Status |
|---|---|---|
| `offline` | Built in, no credentials | Works now; powers `choir demo` |
| `claude` (Claude Code) | Your installed Claude Code CLI and subscription | Works: live round trip seen. Usage is reported per turn; remaining quota is not. Your normal permission settings apply; the only added rule lets the agent run `choir` to reply. |
| `codex` (Codex) | Your installed Codex CLI and subscription | Works: live round trip seen. Usage is reported per turn; model name and remaining quota are not. Runs in Codex's own sandbox, so its final message becomes its reply. The project must be a Git repository or a folder you have trusted in Codex. |
| `muse` (Muse Code) | Your installed Muse Code CLI and subscription | Works: live turn seen. Usage and model name are reported per turn. `muse usage` can report allowance, but in our check it came back empty, so the board said "not reported". Muse's approval and sandbox defaults stay on. |

Each agent in your crew list names its lane, and may name a model and effort
or leave both unset to take the provider CLI default. The bus passes your
choices through untouched.

To wire an agent to a real lane, edit `.choir/crew.toml`:

```toml
[agents.lead]
provider = "claude"
workdir = "."
```

Leave `model` and `effort` out unless you want something other than the CLI
default. `choir providers` reports what it finds on your machine: which CLI
is present, its version, and honest notes about limits.

### Remote gateways (optional, metered)

Some jobs are worth paying for by the call, like hiring the band for one
song at the church supper. [OpenRouter](https://openrouter.ai/docs/quickstart),
the [Vercel AI Gateway](https://vercel.com/docs/ai-gateway/sdks-and-apis/openai-chat-completions),
or any endpoint that speaks the OpenAI chat shape can carry a turn for you.
Pick one the way you would pick a long-distance line: you dial it on
purpose, and the bill comes from the gateway.

```toml
[agents.scout]
provider = "openrouter"            # or "vercel" for Vercel AI Gateway, or "gateway" for any OpenAI-compatible endpoint
model = "vendor/model-id"          # required; passed through exactly as written
api_key_env = "OPENROUTER_API_KEY" # the NAME of an environment variable holding the key
# base_url = "https://..."         # required for "gateway"; optional override otherwise
```

The key lives in the environment variable, never in this file. Write the
variable's name after `api_key_env`; if the variable is unset, or the model
is missing, the turn fails before any network call and says so plainly.

In plain English:

- These lanes are billed per use by the gateway. They are not your
  subscriptions, and the meter runs on every call.
- The crew never switches to them on its own. An agent moves to a gateway
  lane only when you address the work there yourself.
- They are text-only. The worker reads the brief and writes words back.
  No tools, no file access, nothing beyond the reply.

## What it will not do

- It will not choose a model or effort for you. Unset means the provider
  CLI default, and the bus records what the provider reported.
- It will not retry failures silently. A failed turn returns its work to
  the unread pile, records the failure, notifies the sender, and holds the
  agent until you resume it.
- It will not poll providers to look at an empty inbox. The run loop only
  reads local files; providers are called only when there is real work.
- It will not install machine-wide services. There is no daemon, no
  background process, no launch agent. `choir run` runs in your terminal
  and ends with it.
- It will not spend subscription on nothing. No work, no provider call.
- It will not hand gateway keys or API-billing variables to local CLI
  lanes, and it will not follow a gateway redirect with your key. See
  [docs/trust.md](docs/trust.md) for what each lane can see.

## Honest limits

- Provider support was checked on one machine with one version of each CLI.
  A short live exchange went Claude Code to Codex and back, plus one Muse Code
  turn. Other CLI versions may change flags; `choir providers` reads each
  CLI's own help and reports what it finds, including what is missing.
- No provider here reports remaining subscription quota before a turn. A
  quota limit usually first shows up as a failed turn, which holds that agent
  and records the reason.
- Capacity and usage figures are observed and reported as-is from the
  provider CLIs. Where a provider reports nothing, the board says so
  instead of guessing.
- Gateway lanes (OpenRouter, Vercel AI Gateway, OpenAI-compatible
  endpoints) report rate limits and failures as the gateway reports them,
  and the key value never appears in receipts, logs, or the board. A lane
  with no model, no key reference, or an unset variable fails before any
  network call.
- Model capability evidence (see below) is fetched on demand and cached
  locally. With no cache, the command says so and tells you how to fetch;
  it never blocks other commands.
- This is a local-first milestone build: one machine, one builder, one
  SQLite file per crew. Multi-machine use is out of scope.

## Model capability evidence by Prime Radiant, Inc.

Choosing how to spend several subscriptions should rest on evidence, not
instinct. Tin Can Choir ships an opt-in capability sheet: `choir
capabilities fetch` downloads Prime Radiant's published model capability
data to your local cache, and `choir capabilities` shows it joined with
your crew, your detected providers, and your observed usage and failures.
It is evidence for agents making routing choices, never an automatic
router: nothing in the product converts rankings into model settings.

- Upstream repository: <https://github.com/prime-radiant-inc/model-capabilities>
- Published guide: <https://primeradiant.com/model-capabilities/>
- Machine-readable data: <https://primeradiant.com/model-capabilities/capabilities.json>

"Model Capabilities" by Prime Radiant
(<https://primeradiant.com/model-capabilities/>), licensed under CC BY 4.0
(<https://creativecommons.org/licenses/by/4.0/>). Where this project shows
changed forms of that data (aggregates, summaries, cached copies), the
output says what changed. Third-party benchmark data and model metadata
summarized upstream remain the property of their respective authors. Full
notices live in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Fetching is opt-in; without a cache the command degrades gracefully and
offline behavior is unchanged. No benchmark dumps are vendored into this
repository.

## Removal

`choir uninstall` prints exactly what it would remove. Add `--yes` to
actually remove the `.choir/` state folder in your project. The installed
package itself comes out with:

```sh
pip uninstall tin-can-choir
```

Removal leaves your project files untouched; only `.choir/` state and the
package go away. No services or background processes exist to clean up.

## Roadmap

Everything below points toward the [north star](docs/north-star.md).

1. Local-first vertical slice (this milestone): offline demo, addressed
   briefs, correlated results, observed usage and failures, static board,
   capability evidence, and user-selected gateway lanes (OpenRouter,
   Vercel AI Gateway, OpenAI-compatible endpoints).
2. Verified real lanes: Claude Code, Codex, Muse Code confirmed against
   live CLIs with honest per-lane notes.
3. Small comforts driven by real use: richer board views, longer history,
   easier resume after failures. The bus stays small; anything that smells
   like a scripted project manager stays out.

## License

Apache-2.0. See [LICENSE](LICENSE). Third-party notices live in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
