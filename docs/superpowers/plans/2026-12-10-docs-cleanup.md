# Phase 6: docs cleanup

Spec: `docs/superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md`, "Order of work", item 6.

Docs only. No code or behavior changes. The API-key check in `config.py` stays: it refuses `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `OPENAI_API_KEY`, and every doc names those three the same way.

Base: `origin/main` at 6ef90f0 (includes PRs #26 and #28).

## What the code does (checked 2026-12-10)

- `config.py`: `BT_PROVIDER` is `claude` or `codex`, default `claude`, and only applies to new conversations. `BT_LOCAL=1` routes every turn to Ollama. `BT_CODEX_BIN`, `BT_CODEX_MODEL`. `codex-home` and `codex-work` sit beside the database. `BT_PORT` defaults to 8080.
- `turns.py`: `choose()` picks stored provider, then a one-turn "ask Codex/Claude" override. `_with_fallback()` retries on the other subscription when the first fails before any output; a usage limit or sign-out moves the conversation. No fallback under `BT_LOCAL=1`.
- `gateway.py` `/ready`: checks the database and `CONFIG.active_provider` (Ollama, or the `BT_PROVIDER` default). 503 only when that CLI isn't installed or Ollama is down.
- `status.py`: Codex status runs `codex --version` and the app-server's `account/read`. Ready results cached 5 minutes, errors 30 seconds.
- `providers.py`: `/providers/codex/login` drives device-code sign-in; the Mac app's settings use it.
- `voice/routing.py`: voice is Ollama only. No cloud fallback. No OpenAI client remains except Ollama's OpenAI-compatible endpoint.
- `/ready` has no auth dependency; BT has no login.
- `store.py` keeps each provider's own id (Claude session, Codex thread) so a restart resumes it.
- `_dev_ui_default`: an explicit `BT_DEVUI` wins over `BT_DEVELOPER_MODE`.
- Codex CLI pin 0.175.0 lives in the fixtures and `.env.example`; nothing in code enforces it.

## Fixes by file

1. `docs/DESIGN.md`: rewrite Routing and the compute decision for per-conversation Claude/Codex with fallback; add a Codex row; fix the personality path (`system_prompt.py`, not `router.py`), the "Clients TBD" row, the scope line that says there is no calendar, and mark the wake word as planned.
2. `README.md`: Codex in the intro, diagram, feature list, requirements (CLI 0.175.0), quick start sign-in, `/ready`, config table (`BT_PROVIDER`, `BT_CODEX_BIN`, `BT_CODEX_MODEL`, `BT_PORT`) and layout. Fix the stale lines about `editors/` being planned, the Mac app not connecting, `/ready` being "authenticated", and the dev dashboard flags.
3. `docs/DEPLOYMENT.md`: replace "Upgrading to Claude" with a providers section covering both CLIs, Codex sign-in into `<state dir>/codex-home`, and the key check. Add Codex to `/ready`. Drop the claim that voice falls back to cloud.
4. `AGENTS.md`: intro names all three key variables and describes the per-conversation choice; module table gains `claude_tools.py`, `streaming.py`, `telemetry.py`; fix the learned note that says `.env.example` turns voice on. Leave the roadmap sentence alone (Phase 1).
5. `server/.env.example`: add the missing `BT_CLAUDE_*` settings. Every `config.py` setting is then listed.
6. `docs/DEVELOPMENT.md`: check only; it already matches.

No `docs/ROADMAP.md` exists, so there is nothing to tick.

## Verify

- Grep each doc for `OPENAI`, `ANTHROPIC`, `Codex`, `fall back` and compare with the code.
- Every `BT_*` read in `server/bt/` appears in `.env.example`.
- No test reads the docs or `.env.example`, so the suites are not affected. They were not run: the worktree has no venv.
