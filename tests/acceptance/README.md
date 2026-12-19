# Acceptance tests

Black-box checks written from `docs/architecture.md` and the operator's
requirements, not from the implementation. They drive the product through
`python -m choir.cli` in a fresh temporary `CHOIR_HOME`, with a scrubbed
environment: a fake `HOME`, a PATH of system directories only (no provider
CLIs), no provider keys, and HTTP proxies pointed at a closed local port so
an accidental network call fails instead of leaving the machine.

Run from the repository root:

```
python3 -m unittest discover -s tests/acceptance -t .
```

Tests skip (not fail) while `choir/cli.py` or `choir/store.py` is missing.

| File | Scenario |
|---|---|
| `test_mailbox.py` | 1 busy-recipient regression (nine results, one consolidated wake), 2 previews and non-counting reads, 3 duplicate sends, 6 unknown and ambiguous targets, 7 one return per brief |
| `test_failures.py` | 4 expired lease and late completion, 5 quota and other holding failures |
| `test_first_run.py` | 8 `choir demo`, `init --demo` → send → run → thread → status, providers, capabilities credit, board, uninstall |
| `test_hygiene.py` | 9 no home paths, emails, tokens, user or host names in tracked or about-to-be-tracked files |
| `test_gateways.py` | gateway rules G1–G6 against a 127.0.0.1 stub with a synthetic key |

## What is guessed

The contract names Store methods (`send`, `claim_wake`, `complete_turn`,
`fail_turn`) but not the constructor or parameter names. `__init__.py` holds
one adapter that tries `open_store(home)`, `Store.open(home)`, `Store(home)`
and `Store(home / "choir.db")`, and maps contract words onto whichever
parameter names exist. Everything else goes through the CLI.

The database is read with the contract's table names (singular or plural).
The only write is moving `turn.lease_until` into the past to simulate a lost
acknowledgment.

Message ids are taken from CLI output with the pattern `m_…`.
