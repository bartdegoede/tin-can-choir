# Changelog

## Unreleased

- Added optional upstream model and quantization labels for local agents. You can filter assessments by variant with `choir memory`.

- Added the `local` provider for OpenAI-compatible model servers on this computer or the local network.
- Changed the prompt for agents without tools. It no longer lists `choir` commands, which a model could return as its answer.

## 0.1.0 (2026-12-19)

- Added project-specific agent configuration and SQLite message storage.
- Added threaded requests, replies, notes, duplicate detection and failure notices.
- Added agent delegation. A lead can keep a request open while another agent works, then reply to the original sender.
- Added command-line integrations for Claude Code, Codex and Muse Code.
- Added text requests through OpenRouter, Vercel AI Gateway and custom OpenAI-compatible endpoints.
- Added an offline demo, a status command and a static HTML report.
- Added shared quota and reset information for Claude Code and Codex agents.
- Added optional [Prime Radiant model capability data](docs/capabilities.md).
- Added environment variable filtering for local tools and redirect rejection for gateway requests. See [Provider access](docs/trust.md).
