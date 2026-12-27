# Provider checks

BT's tests never run the real `claude` or `codex`. They replay recordings of them, called fixtures. The commands on this page do run the real programs, on your plan. Use them after you update one of the programs or change how BT talks to it. Run them by hand and never in CI.

## Claude

From `server/`:

```sh
uv run python scripts/smoke_provider.py claude   # or: ollama
BT_CLAUDE_MODEL=haiku PYTHONPATH=. uv run python scripts/record_claude_fixture.py --out tests/fixtures/claude/text.ndjson --scenario text
```

The smoke script uses a temporary database, sends one short prompt, and prints the provider status, reply, elapsed time and tools used. It exits 0 after a completed turn. The recorder's scenarios are `text`, `tool`, `approval_declined`, `interrupt`, `crash_mid_turn` and `resume`. It removes paths and account details; read the output, and run the check under [Codex](#codex) on `tests/fixtures/claude/`, before committing it. `usage_limit` is written by hand.

`tests/test_provider_contract.py` plays the same scenarios for Claude and Codex and expects the same behavior from both. A new provider has to pass it too.

Temporary chat runs only on Claude versions that passed `scripts/audit_temporary_chat.py`. After a Claude update, [run the audit](research/mac-11/temporary-chat-audit.md#allowing-a-new-claude-version) before allowing the new version.

## Codex

BT drives the Codex CLI pinned at 0.175.0 through `codex app-server`. Install it with `npm install -g @openai/codex@0.175.0` and check `codex --version`. BT runs the app-server with `CODEX_HOME=<state dir>/codex-home`, beside the database, so the owner's `~/.codex` never loads into BT. The normal way to sign in is BT's settings window in the Mac app (Codex section). For recording before that works, sign in from a terminal in `server/`:

```sh
mkdir -m 700 -p codex-home && CODEX_HOME="$PWD/codex-home" codex login --device-auth
```

From `server/` (`PYTHONPATH=.` avoids the [`No module named 'bt'`](DEVELOPMENT.md#troubleshooting) problem):

```sh
BT_PROVIDER=codex PYTHONPATH=. uv run python scripts/smoke_provider.py codex
PYTHONPATH=. uv run python scripts/record_codex_fixture.py --out tests/fixtures/codex/text.ndjson --scenario text
```

Both serve BT in-process on a free loopback port so Codex can reach `/mcp`. The smoke script asks a question that needs `memory_search` and prints the tools used. The recorder's scenarios are `text`, `tool`, `approval_declined`, `resume` and `interrupt`. After a pin change, re-record all five, then check the scrub; this must print nothing:

```sh
grep -rEiho '[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}|https?://[^"]+|/Users/[^"]*|/home/[^"]*|Bearer [^"]+|\.local\b|"(userCode|verificationUrl|email|userId|accountId)": "[^<]' tests/fixtures/codex/ | sort -u
```

`usage_limit`, `crash_mid_turn` and `retry_then_complete` are written by hand from the schema (`codex app-server generate-json-schema`).

`codex_rpc.default_argv()` starts the app-server with plugins, browser use, computer use and image generation turned off. ChatGPT apps stay on: Codex runs them as a second MCP server, `codex_apps`, next to `bt`, and BT has no mail or calendar tools of its own. Codex lists its feature flags with `codex features list`.
