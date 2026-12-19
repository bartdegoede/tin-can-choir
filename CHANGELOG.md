# Changelog

## 0.1.0 (release candidate)

First usable local-first slice.

- A lead can delegate and answer later. If an agent sends a child brief with
  `--parent` = the brief it was given, that brief is no longer auto-answered
  with the turn's text ("waiting"). It stays open, without being unread or
  busy, until the agent sends `choir reply`. The result or failure notice
  that wakes the lead carries the original goal in full, the linked
  requests and results, and the reply command. `choir status` lists open
  briefs. The README now starts with a lead-and-reviewer quickstart.

- Mail bus in one SQLite file per project: briefs, results and notes with
  IDs, parents and threads; previews in the inbox and a full read counted as
  pickup; one result per brief; idempotent sends; leases that expire
  visibly; failures recorded once and held instead of retried.
- `choir run` wakes an agent only when it has unread mail. An empty inbox
  never spends a turn.
- Lanes: offline demo (no credentials), Claude Code, Codex and Muse through
  their own CLIs and your own sign-in. Each adapter uses only flags checked
  against the CLI's `--help`, never skips permission prompts, never retries
  and never swaps models.
- Remote, metered gateway lanes: OpenRouter, Vercel AI Gateway and any
  OpenAI-compatible endpoint. Opt-in per agent, key read from an environment
  variable you name, explicit model, never used as a fallback.
- `choir status`, `choir providers` and `choir board` (text or a static HTML
  page) show lanes, activity, reported usage and what is not known.
- `choir capabilities`: opt-in fetch and cache of the "Model Capabilities"
  sheet by Prime Radiant (CC BY 4.0), shown next to your own lanes as
  evidence for agents. It never becomes a router.
- Local CLI lanes start without gateway keys and without the variables
  that would switch Claude Code, Codex or Muse to API billing. Gateway
  requests refuse redirects. See docs/trust.md.
- `choir demo`, `choir init` and `choir uninstall` for a clean first run and
  clean removal.

Known limits are listed under "Honest limits" in the README.
