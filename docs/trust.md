# What each part can see

Tin Can Choir runs on your own computer. It hands notes between agents and starts each agent's command-line tool for one turn at a time. This page explains what each lane can reach, what is kept from it, and what stays on your machine.

## Local lanes (claude, codex, muse, offline)

- Each agent runs as you, with your user's permissions, inside that tool's own permission and sandbox system. The bus never passes flags that skip approvals or turn the sandbox off. If you have told a tool to allow something, that still holds.
- An agent sees what its tool can normally see: the folder it works in, its own sign-in, and your environment variables, minus the ones listed below.
- It also sees the notes addressed to it, and it can read other notes on the bus with the `read`, `thread` and `status` commands.

## Variables kept from local lanes

Every local tool process starts without these variables. That covers turns, the `--help` and `--version` checks, and the bus commands the offline demo runs. Only the names are dropped; their values are never read, logged or printed.

- `OPENROUTER_API_KEY`, `AI_GATEWAY_API_KEY`, and every `api_key_env` name in your crew. Those are gateway keys, and a local agent has no reason to hold them.
- `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` (Claude Code), `OPENAI_API_KEY` and `CODEX_API_KEY` (Codex), and `META_API_KEY` (Muse). Each tool's own help says these override your account login, which would quietly switch a subscription lane to per-use API billing. They are kept from every lane, because an agent in one tool can start another from its shell.

Everything else passes through unchanged, including `PATH`, `HOME` and each tool's own sign-in files. The bus never changes account settings or credentials.

If you meant a lane to use API billing, run that tool yourself. The bus won't switch billing for you.

## Gateway lanes (openrouter, vercel, gateway)

- These are remote and metered. Each turn sends the prompt to the gateway and is billed to your account there. A gateway runs only for an agent you assign to it, and never as a fallback.
- `crew.toml` holds only the name of the variable that contains the key, never the key itself. The key is read when a turn starts and goes only in the `Authorization` header of one request to the `base_url` you configured.
- Redirects are refused. If the server answers with a redirect, nothing is sent to the new address. The turn fails once, and the error names only the host it pointed to.
- Keys are removed from every error message before it is stored or shown.

## What stays local

The bus keeps its messages, turn records and observed limits in one SQLite file under `.choir/` in your project. It has no telemetry, no account with us, and no network calls of its own. The only exceptions are the capability sheet, which is fetched only when you ask for it, and the gateways you configure. Delete `.choir/` and that record is gone.
