# CodexProvider and Device-Code Sign-In Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** BT can answer a conversation through the owner's ChatGPT subscription by driving one long-lived `codex app-server` process, with BT's tools over `/mcp`, Codex's approval requests going through BT's saved approvals, and a device-code sign-in started from the Mac app.

**Architecture:** `bt/llm/codex_rpc.py` owns the one app-server process: a newline-delimited JSON-RPC 2.0 client over stdio that routes notifications and server requests to the session that owns each `threadId`. `bt/llm/codex.py` implements `Provider`/`Session` on top of it, the same way `claude.py` does on the Agent SDK: one Codex thread per conversation, `native_ref` = thread id, events mapped to `TextDelta`/`ToolItem`/`TurnEnd`. BT's tools reach Codex through the existing `/mcp` endpoint, configured per thread with that conversation's bearer token. `bt/llm/codex_login.py` wraps `account/login/start {type: "chatgptDeviceCode"}` for three small HTTP routes that the Mac settings window uses.

**Tech Stack:** Python 3.14, FastAPI, asyncio subprocess, Codex CLI 0.175.0 (`codex app-server`), pytest; Swift (BTKit) for the sign-in UI.

**Spec:** `docs/superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md` ("CodexProvider", "Tool layer", "Approvals", "Provider status", "Auth", "Restarts and idle sessions", "Order of work" step 4). Read "Policy constraints" first. Builds on `2026-12-08-provider-interface-and-claude.md` (phase 2) and `2026-12-08-mcp-relay-and-approvals.md` (phase 3).

## Owner decisions (2026-12-08)

- Fixtures are recorded on the owner's Mac. The pinned Codex CLI is installed there for this.
- Pinned Codex CLI version: 0.175.0.
- Device-code sign-in: server API plus the Mac app only. The browser client comes later.
- Codex gets BT's tools only through `/mcp`. Client tools (calendar, Pomodoro) come along for free: `/mcp` already serves a live conversation's client tools through `turns.LIVE`.

Defaults this plan picks (say so in review if any is wrong):

- **Selecting Codex before phase 5:** a new setting `BT_PROVIDER=claude|codex` (default `claude`) picks the provider for every conversation. `BT_LOCAL=1` still forces `ollama`. Phase 5 replaces this with the per-conversation switch.
- **Codex's home:** the app-server runs with `CODEX_HOME=<BT state dir>/codex-home`, next to `claude-home`. Credentials, threads and Codex's own config live there under the CLI's control. The owner's `~/.codex` never loads into BT, for the same reason Claude sessions keep `setting_sources=[]`. BT never opens any file in that folder.
- **Persona:** `SOUL.md` goes in `thread/start`'s `baseInstructions`, the stable equivalent of Claude's plain `system_prompt` string. Per-turn notes go on the user input text, as `claude.py` does. The spec's `additionalContext` exists in 0.175.0 only behind `experimentalApi`, so BT avoids it.
- **Stderr:** read and discarded, like `claude.py`'s `_drop_stderr`. The content-free rule wins over the spec's "keep the last part of stderr". Logs record only the exit code and a line count.

## Protocol facts for 0.175.0

**Schema-verified** (from `codex app-server generate-json-schema [--experimental]` on the pinned binary, and a no-sign-in probe with an isolated `CODEX_HOME`):

| Need | Method / shape |
| --- | --- |
| Handshake | `initialize {clientInfo: {name, version}, capabilities: null}` → `{userAgent, codexHome, …}`; then notification `initialized` |
| Account | `account/read {}` → `{account: null \| {type: "chatgpt", email, planType} \| {type: "apiKey"} \| …, requiresOpenaiAuth}` |
| New thread | `thread/start {cwd, model?, sandbox: "read-only", approvalPolicy: "untrusted", baseInstructions, config}` → `{thread: {id, …}, model}` |
| BT tools | `config.mcp_servers.bt = {url, http_headers: {Authorization: "Bearer <tok>"}, default_tools_approval_mode: "approve"}`. **Probed:** two threads in one process each sent their own bearer token, and MCP `initialize` plus `tools/list` ran during `thread/start`, so the token must exist before `thread/start`. |
| Resume | `thread/resume {threadId, config, baseInstructions, sandbox, approvalPolicy, excludeTurns: true}`. A thread with no finished turn has no rollout and fails with `-32600 "no rollout found"`. |
| Unload | `thread/unsubscribe {threadId}` → `{status: "unsubscribed"}`, then `thread/closed` (with `-c thread_unload_delay_secs=0`, which still exists and must be ≥ 0) |
| Turn | `turn/start {threadId, input: [{type: "text", text, text_elements: []}]}` → `{turn: {id, status}}`; `turn/interrupt {threadId, turnId}` |
| Text | `item/agentMessage/delta {threadId, turnId, itemId, delta}` |
| Items | `item/started` / `item/completed {item}`; tool calls on BT's tools are `item.type == "mcpToolCall"` with `server`, `tool`, `status` |
| End | `turn/completed {threadId, turn: {id, status: completed \| interrupted \| failed, error?: {message, codexErrorInfo}}}` |
| Errors | `error {threadId, turnId, error: TurnError, willRetry}`. `codexErrorInfo` is a string (`usageLimitExceeded`, `rateLimitExceeded`, `unauthorized`, …) or an object such as `{responseStreamDisconnected: {httpStatusCode}}` |
| Limits | `account/rateLimits/read` → `{rateLimits: {primary?, secondary?: {usedPercent, resetsAt (unix s)}}}`; `account/rateLimits/updated {rateLimits}` is sparse |
| Usage | `thread/tokenUsage/updated {threadId, turnId, tokenUsage: {last: {inputTokens, outputTokens, …}}}` |
| Sign-in | `account/login/start {type: "chatgptDeviceCode"}` → `{type, loginId, userCode, verificationUrl}`; `account/login/completed {loginId, success, error?}`; `account/login/cancel {loginId}` |
| Server requests (all ten) | `item/commandExecution/requestApproval`, `item/fileChange/requestApproval` (`{decision: accept \| acceptForSession \| decline \| cancel}`), `item/tool/requestUserInput` (`{answers: {<id>: {answers: [str]}}}`), `item/permissions/requestApproval` (`{permissions: GrantedPermissionProfile}`), `mcpServer/elicitation/request` (`{action: accept \| decline \| cancel}`), `item/tool/call`, `account/chatgptAuthTokens/refresh`, `attestation/generate`, legacy `applyPatchApproval` and `execCommandApproval` (`{decision: "approved" \| "approved_for_session" \| "denied" \| "abort" \| …}`). `GrantedPermissionProfile` fields are all optional, so `{}` grants nothing. |
| Home | `CODEX_HOME` must already exist: 0.175.0 exits with "CODEX_HOME points to …, but that path does not exist". `codex login --device-auth` exists for a terminal sign-in. |

**Pending a signed-in recording** (Task 2 records these, and each later task's tests replay them):

- `thread/resume` with a new token re-applies `mcp_servers.bt.http_headers` after an unsubscribe, even when the resume follows at once. (The probe waited 2 s; `SessionManager` reopens straight away, so `close()` waits for `thread/closed`.)
- A ChatGPT-signed-in turn accepts a replaced `baseInstructions`. The fallback is `developerInstructions`.
- `default_tools_approval_mode: "approve"` means BT's tools never raise `mcpServer/elicitation/request`.
- The order of `item/started`, `requestApproval`, `serverRequest/resolved` and `item/completed` for a declined command.
- Whether `config.web_search = "disabled"` is accepted, and whether Codex has any other built-in tool that runs without an approval request under a `read-only` sandbox.

If a pending fact fails, Task 2 says what changes (see its Step 5).

## Global Constraints

- **Codex:** use `codex app-server`, signed in with ChatGPT. Do not use `codex exec`. "OpenAI recommends API keys for programmatic workflows, so treat ChatGPT sign-in as personal use and expect rate limits."
- BT never opens `~/.claude/` or `~/.codex/auth.json`. The CLIs own their credentials. Sign-in and status go through the CLIs' own commands and RPCs. BT also never opens files under its own `codex-home`.
- `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` must be **unset** in the service environment. `/ready` fails if either is set. The app-server child gets an environment with both removed. BT never sends `account/login/start` with `type: "apiKey"`, and an `apiKey` account is a status error. No API keys anywhere: not in code, config, tests or `.env.example`. Never suggest buying one.
- **One process for all conversations**, spawned with `app-server -c thread_unload_delay_secs=0`. "If a request gets no response within its timeout, kill the process and start a new one on the next turn. Resuming by thread id recovers the conversation."
- **Tool restriction:** sandbox read-only and `approvalPolicy` `"untrusted"`, "so any shell or file action Codex attempts comes to BT as an approval request, which BT declines unless the owner approves."
- **Usage limits:** the error codes `usageLimitExceeded` and `rateLimitExceeded` (and 429 failures) become `Failure{kind: "usage_limit"}`, with `reset_at` from `account/rateLimits/read`.
- Approval waits have no timeout. Decisions are exactly `accept | accept_for_session | decline | cancel`. "Every way a turn can end settles pending requests." For Codex, BT answers `{decision}`.
- "Idle: close a Claude session after 2 minutes without activity. The Codex app-server stays up and unloads idle threads itself." On startup BT starts no provider processes.
- Telemetry and logs are content-free: provider, duration, counts and error kinds only. Never log message text, tool arguments, approval summaries, stderr, `userCode`, `verificationUrl`, emails or tokens.
- Tests never call a real model or the real `codex`. `tests/conftest.py` points `BT_CODEX_BIN` at a blocked stub. Use the fake `codex`, replay fixtures and `FakeProvider`. Real-model checks live only in `scripts/smoke_provider.py`. Scrub fixtures before committing.
- Don't touch the Obsidian vault. Don't commit `docs/superpowers/plans/2026-10-27-pr-preview-pipeline.md`.
- Server tests: `uv run python -m pytest -q` from `server/`. Swift tests: `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build` from the repo root.
- Out of scope: switching providers mid-conversation, handoff between providers and fallback (phase 5); the docs cleanup (phase 6); the browser sign-in UI.
- Commit messages: `<type>: <description>`, ending with the `Co-Authored-By` line. No push, PR or merge without the owner's yes.

## Review Focus

1. **The app-server dies or hangs while two conversations have turns running.** Expected: each in-turn session gets exactly one `TurnEnd("failed", Failure("crashed", …))`, nothing hangs, and the next message starts a new process and resumes by thread id. Pinned by `test_process_exit_fails_every_live_turn` and `test_request_timeout_kills_the_process` in Task 1.
2. **Codex sends a server request BT doesn't handle** (any of the ten methods for a thread with no live turn, a method added in a later version, or an elicitation from a server other than `bt`). Expected: BT answers at once (a decline-shaped result or JSON-RPC error `-32601`) and the turn carries on or ends. It never waits forever. Pinned by `test_unknown_server_request_gets_an_error_reply` (Task 1) and `test_every_server_request_gets_an_answer` (Task 4).
3. **The owner presses Stop before `turn/start` has returned a turn id.** Expected: `turn/interrupt` is sent as soon as the id arrives, exactly one `TurnEnd("interrupted")` follows, and the next turn is unaffected. Pinned by `test_interrupt_before_turn_id_is_sent_once_known` in Task 3.
4. **A conversation idles out, then the owner writes again.** Expected: the old token is revoked, the thread is resumed with a freshly issued token, and BT's tools work in that turn. A thread that never finished a turn ("no rollout found") starts fresh with the history preamble. Pinned by `test_resume_sends_a_fresh_token` and `test_unresumable_thread_starts_fresh` in Task 3.
5. **Codex is signed out, signed in with an API key, or the owner abandons a device-code sign-in.** Expected: status is `error` with a message telling the owner to sign in from the Mac app; an `apiKey` account is never `ready`; a second "Sign in" while one is pending returns the same code instead of starting another; cancel and expiry leave the state `failed` with a generic message. Pinned by `test_api_key_account_is_not_ready` (Task 5) and `test_start_while_pending_returns_the_same_login` (Task 6).

---

### Task 1: Settings, the app-server client and the fake `codex`

**Files:**
- Modify: `server/bt/config.py`
- Create: `server/bt/llm/codex_rpc.py`
- Create: `server/tests/fakes/codex` (executable), `server/tests/fakes/blocked-codex` (executable), `server/tests/fakes/codex_replay.py`
- Modify: `server/tests/conftest.py`
- Test: `server/tests/test_codex_rpc.py`, `server/tests/test_config.py`

**Interfaces:**
- Produces, in `config.py`: `codex_bin: str` (`BT_CODEX_BIN`, default `"codex"`), `codex_model: str | None` (`BT_CODEX_MODEL`), `codex_home: str` (`<db dir>/codex-home`, built like `_claude_cwd`), `codex_cwd: str` (`<db dir>/codex-work`), `port: int` (`BT_PORT`, default 8080; `main.run` and `dev_entry` read it, and `dev_entry` sets 8081), `provider: Literal["claude", "codex"]` (`BT_PROVIDER`, default `"claude"`; any other value fails validation), and property `mcp_url -> str` = `http://{host}:{port}/mcp` (IPv6 hosts in brackets).
- Produces, in `codex_rpc.py`:
  - `class RpcError(Exception)` with `code: int`, `message: str`.
  - `class AppServerGone(Exception)`: the process exited or was killed.
  - `class NotHandled(Exception)`: a sink raises it for a request it doesn't serve; `AppServer` replies `-32601`.
  - `class ThreadSink(Protocol)`: `def on_notification(self, method: str, params: dict) -> None`; `async def on_request(self, method: str, params: dict) -> dict` (returns the result to send); `def on_exit(self) -> None`.
  - `class AppServer(argv_factory: Callable[[], list[str]] = default_argv, timeout_secs: float = 30.0, tap: Callable[[str, dict], None] | None = None)`, module instance `APP_SERVER`. `tap("in" | "out", message)` sees every parsed line in both directions; only the recorder (Task 2) sets it.
    - `async def ensure(self) -> None`: creates `cfg.codex_home` (mode 0700) and `cfg.codex_cwd` if missing (0.175.0 exits at once when `CODEX_HOME` doesn't exist), starts the process if it isn't running, and runs `initialize` (clientInfo `{"name": "bt", "version": <bt version>}`) and `initialized`. Safe to call concurrently (an `asyncio.Lock`).
    - `async def request(self, method: str, params: dict | None) -> dict`: raises `RpcError` for an error reply, `AppServerGone` if the process dies first. On timeout it kills the process and raises `AppServerGone`.
    - `def attach(self, thread_id: str, sink: ThreadSink) -> None` and `def detach(self, thread_id: str) -> None`.
    - `def on_global(self, method: str, fn: Callable[[dict], None]) -> None`: for notifications with no `threadId` (`account/login/completed`, `account/updated`, `account/rateLimits/updated`).
    - `async def close(self) -> None`: terminates the process (called from the gateway lifespan on shutdown).
  - `default_argv() -> list[str]` = `[cfg.codex_bin, "app-server", "-c", "thread_unload_delay_secs=0"]`. The child env is `os.environ` minus `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`, plus `CODEX_HOME=cfg.codex_home`.
  - Routing: a server request whose `threadId` has a sink goes to `sink.on_request`; one with no sink, or an unknown method, gets JSON-RPC error `{"code": -32601, "message": "Not handled"}`. A sink that raises gets `-32603`. When the process exits, every attached sink gets `on_exit()` once, and pending `request` calls raise `AppServerGone`.
- Produces: the fixture format the fake replays and Task 2 records. One JSON object per line:
  - a line without `"replay"` is a message the app-server wrote to stdout;
  - `{"replay": "expect", "method": M}`: wait for the client's request `M`; in the lines that follow, `"id": "@"` becomes that request's id;
  - `{"replay": "expect_reply", "id": N}`: wait for the client's reply to server request `N`;
  - `{"replay": "sleep", "secs": S}`: pause (for timing tests);
  - `{"replay": "exit", "code": C}`: exit with code C (a crash).
- Produces, in `tests/fakes/`: `codex` answers `--version` with `codex-cli 0.175.0` (override with `FAKE_CODEX_VERSION`) and, for `app-server`, replays `FAKE_CODEX_FIXTURE`, writing every client line it receives to `FAKE_CODEX_LOG` (one JSON per line). Canned results for unexpected requests: `initialize` → `{"userAgent": "fake"}`, `account/read` → `FAKE_CODEX_ACCOUNT` (default a `chatgpt`/`plus` account), anything else → `{}`. `blocked-codex` exits 97 and prints "real codex blocked in tests" to stderr. `conftest.py` sets `BT_CODEX_BIN` to `blocked-codex`.

- [ ] **Step 1: Write the failing tests**

`test_codex_rpc.py` (each test builds an `AppServer` whose `argv_factory` runs `tests/fakes/codex app-server` with a small inline fixture):
- `test_handshake_runs_once`: two concurrent `ensure()` calls; the log shows one `initialize` and one `initialized`.
- `test_request_returns_result_and_raises_rpc_error`: one expected method answered with a result, another with `{"error": {"code": -32600, "message": "no rollout found"}}`; the second raises `RpcError` with `code == -32600`.
- `test_notifications_route_by_thread`: two sinks attached to threads `t1` and `t2`; a delta for `t2` reaches only the second sink.
- `test_unknown_server_request_gets_an_error_reply`: a server request `{"id": 9, "method": "item/tool/call", "params": {"threadId": "nobody"}}`; the fake's log has `{"id": 9, "error": {"code": -32601, …}}`.
- `test_process_exit_fails_every_live_turn`: two attached sinks, fixture line `{"replay": "exit", "code": 1}`; both sinks' `on_exit` ran exactly once and a pending `request` raised `AppServerGone`.
- `test_request_timeout_kills_the_process`: `timeout_secs=0.2` and a fixture that never answers; `request` raises `AppServerGone`, the child's `returncode` is set, and the next `ensure()` starts a new process (two `initialize` lines in the log).
- `test_child_env_has_no_api_keys`: with `OPENAI_API_KEY` set in the test's env (monkeypatched), the fake writes its env keys to the log; neither key is present and `CODEX_HOME` equals `cfg.codex_home`.
- `test_stderr_is_not_logged`: the fake writes `secret-prompt-text` to stderr; `caplog` does not contain it.
- `test_ensure_creates_codex_home`: with `BT_DB_PATH` in a fresh temp dir, `ensure()` creates `codex-home` with mode `0o700` before spawning.

`test_config.py`:
- `test_provider_setting`: `BT_PROVIDER=codex` → `cfg.provider == "codex"` and `active_provider == "codex"`; `BT_PROVIDER=gpt` fails validation; `BT_LOCAL=1` still gives `"ollama"`.
- `test_mcp_url_uses_host_and_port`: `BT_HOST=127.0.0.1`, `BT_PORT=8081` → `http://127.0.0.1:8081/mcp`; `BT_HOST=::1` → `http://[::1]:8081/mcp`.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_codex_rpc.py tests/test_config.py`
Expected: `ModuleNotFoundError: No module named 'bt.llm.codex_rpc'` and attribute errors for the new settings.

- [ ] **Step 3: Implement the settings, the fakes and `AppServer`**

One reader task parses stdout lines (skip lines that don't parse, counting them); responses resolve futures keyed by id; requests from the server run as tasks so a slow approval never blocks the reader. Drain stderr in its own task and drop it. Lines can be large (aggregated output), so read with `StreamReader.readline` and `limit=16 MiB`.

- [ ] **Step 4: Run the tests and make sure they pass**

Run: `uv run python -m pytest -q tests/test_codex_rpc.py tests/test_config.py`
Expected: all pass.

- [ ] **Step 5: Run the whole server suite**

Run: `uv run python -m pytest -q`
Expected: all pass (the blocked stub changes nothing for existing tests).

- [ ] **Step 6: Commit**

```bash
git add server/bt/config.py server/bt/main.py server/bt/dev_entry.py server/bt/llm/codex_rpc.py server/tests/fakes/ server/tests/conftest.py server/tests/test_codex_rpc.py server/tests/test_config.py
git commit -m "feat: add the codex app-server JSON-RPC client and fake codex"
```

---

### Task 2: Install the pin, sign in, record and scrub fixtures

The owner must take part in this task: the sign-in needs their ChatGPT account. Nothing here runs in CI. Tasks 3 to 6 can start on hand-written fixtures while this waits for the owner, and switch to the recordings when they land.

**Files:**
- Create: `server/scripts/record_codex_fixture.py`
- Modify: `server/.gitignore` (`codex-home/`, `codex-work/`)
- Create: `server/tests/fixtures/codex/{text,tool,approval_declined,resume,interrupt}.ndjson`
- Create (hand-written from the schema): `server/tests/fixtures/codex/{usage_limit,crash_mid_turn,retry_then_complete}.ndjson`

**Interfaces:**
- Consumes: `AppServer(tap=…)`, `Config.port`, the fixture format (Task 1).
- Produces: `record_codex_fixture.py --out FILE --scenario text|tool|approval_declined|resume|interrupt`. It sets `BT_PORT` to a free loopback port and `BT_DB_PATH` to a temp copy beside the real `codex-home` **before** the first `get_config()` (config is cached), serves `bt.gateway.gateway:app` in-process with `uvicorn.Server` so `/mcp` and `TOKENS` are live, drives the real app-server through `AppServer(tap=…)`, and writes the scrubbed fixture.
- Scrubbing works by allowlist. Keep only lines whose method is one the provider handles (`item/agentMessage/delta`, `item/started`, `item/completed`, `turn/started`, `turn/completed`, `error`, `thread/tokenUsage/updated`, `account/rateLimits/updated`, `account/login/completed`, the server requests from the protocol table, and responses to BT's own requests). Then replace values by key anywhere in the tree: ids of threads, turns, items and logins become fixed UUIDs (`00000000-0000-7000-8000-00000000000N`); `email`, `userId`, `accountId`, `userCode`, `verificationUrl`, `codexHome`, `userAgent`, `cwd`, `path`, `serverName`, `installationId`, `environmentId`, `preview` and every absolute path become `"<scrubbed>"`. The bearer token never reaches the file (MCP traffic is not on stdio).

- [ ] **Step 1: Install the pinned CLI**

Run: `npm install -g @openai/codex@0.175.0 && codex --version`
Expected: `codex-cli 0.175.0`

- [ ] **Step 2: Owner signs in to BT's Codex home**

The owner runs this themself, in a terminal:

```bash
mkdir -m 700 -p codex-home && CODEX_HOME="$PWD/codex-home" codex login --device-auth
```

Run it from `server/`, the folder of the default `BT_DB_PATH` (`bt.sqlite3`). With another `BT_DB_PATH`, use `codex-home` beside that file. The folder must exist first, because Codex refuses a missing `CODEX_HOME`. Expected: "Successfully logged in". Never `cat` or open anything in that folder.

- [ ] **Step 3: Write the recorder and record five scenarios**

Each scenario's prompt is fixed in the script: `text` ("Reply with the single word: ready"), `tool` (ask for `memory_search`), `approval_declined` (ask it to run `ls`; the script declines), `resume` (one turn, unsubscribe, resume with a new token, a second turn that uses `memory_search`), `interrupt` (a long answer interrupted after the first delta).

Run (from `server/`): `uv run python scripts/record_codex_fixture.py --out tests/fixtures/codex/<scenario>.ndjson --scenario <scenario>`, once per scenario.

- [ ] **Step 4: Check the scrub**

Run: `grep -rEiho '[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}|https?://[^"]+|/Users/[^"]*|/home/[^"]*|Bearer [^"]+|\.local\b|"(userCode|verificationUrl|email|userId|accountId)": "[^<]' server/tests/fixtures/codex/ | sort -u`
Expected: no output.

- [ ] **Step 5: Confirm the pending facts and write the hand-made fixtures**

Read the recordings. Expected: in `resume.ndjson` the second turn has a completed `mcpToolCall`, so the fresh token works even though the resume follows the unsubscribe at once; `tool.ndjson` has no `mcpServer/elicitation/request`; every turn completed with BT's `baseInstructions`; `approval_declined.ndjson` shows the request order. Write the three hand-made fixtures in the same format, following the schema shapes above.

If a fact fails:
- **Resume ignores the fresh headers:** the provider never resumes a thread whose token was revoked. `open_session` with a ref starts a fresh thread instead, and the history preamble carries the context (Task 3 tests that path either way).
- **An elicitation for `bt` tools:** Task 4's auto-accept for `serverName == "bt"` already covers it.
- **A rejected `web_search` key:** drop it from the thread config, and list Codex's built-in tools in Task 3.
- **A ChatGPT turn rejects a replaced `baseInstructions`:** use `developerInstructions` for `SOUL.md` instead, and leave Codex's base prompt alone.

- [ ] **Step 6: Commit**

```bash
git add server/.gitignore server/scripts/record_codex_fixture.py server/tests/fixtures/codex/
git commit -m "test: record scrubbed codex app-server fixtures for 0.175.0"
```

---

### Task 3: `CodexProvider` and `CodexSession`

**Files:**
- Create: `server/bt/llm/codex.py`
- Modify: `server/bt/llm/sessions.py` (register `"codex": CodexProvider()`)
- Modify: `server/bt/gateway/gateway.py` (lifespan: `await APP_SERVER.close()` on shutdown; no start on boot)
- Test: `server/tests/test_codex.py`

**Interfaces:**
- Consumes: `APP_SERVER`, `ThreadSink`, `RpcError`, `AppServerGone` (Task 1); `TOKENS.issue(session_id)` (phase 3); `render_system_prompt(surface="text")`; `STATUS.mark_limited / clear_limited / invalidate`.
- Produces, in `codex.py`:
  - `USAGE_LIMIT = "Codex's usage limit was reached."`, `AUTH_FAILED = "Codex rejected the sign-in."`, `OTHER_ERROR = "Codex returned an error."`.
  - `def thread_config(token: str) -> dict`: `{"mcp_servers": {"bt": {"url": cfg.mcp_url, "http_headers": {"Authorization": f"Bearer {token}"}, "default_tools_approval_mode": "approve"}}, "web_search": "disabled"}`.
  - `def failure_from(error: dict | None, reset_at: float | None) -> Failure`: `usageLimitExceeded`, `rateLimitExceeded` or an object `codexErrorInfo` whose inner `httpStatusCode == 429` → `usage_limit` (retryable, `reset_at`); `unauthorized` → `auth` (not retryable); anything else → `other` (retryable). Messages are the constants above, never Codex's text.
  - `class CodexSession` (implements `Session` and `ThreadSink`): `native_ref`, `dead`, `io`, `events()`, `start_turn`, `interrupt`, `close`, plus `on_notification`, `on_request`, `on_exit`.
  - `class CodexProvider`: `key = "codex"`, `model` property (`cfg.codex_model or "default"`), `async def open_session(conv, resume_ref) -> CodexSession`, `async def status() -> ProviderStatus` (returns `STATUS.get("codex")`).
- Behaviour the tests pin:
  - `open_session`: `await APP_SERVER.ensure()`; `token = TOKENS.issue(conv.session_id)`; with no ref, `thread/start {cwd: cfg.codex_cwd, model: cfg.codex_model, sandbox: "read-only", approvalPolicy: "untrusted", baseInstructions: render_system_prompt(surface="text"), config: thread_config(token)}`; with a ref, `thread/resume` with the same fields plus `threadId` and `excludeTurns: true`. If an `RpcError` message contains "archived", call `thread/unarchive {threadId}` and retry once. Any other `RpcError` on resume propagates, so `SessionManager` drops the ref and opens fresh (existing behaviour). Attach the sink before returning. Create `codex_cwd` if missing.
  - `start_turn`: like `ClaudeSession`. A dead session or a turn still marked running emits `TurnEnd("failed", Failure("crashed", …))`. Otherwise send `turn/start {threadId, input: [{type: "text", text: "\n\n".join(preamble, text, note), text_elements: []}]}` and keep `turn.id`. `AppServerGone` → dead plus a crashed `TurnEnd`. A thread runs one turn at a time, so the turn id is adopted from whichever comes first: `turn/started` or the `turn/start` reply. Until then, notifications for this thread while a turn is running belong to the new turn. The reader dispatches `turn/started` and the first deltas before `start_turn` resumes, so dropping them would lose text.
  - Events: `item/agentMessage/delta` → `TextDelta(itemId, offset, delta)`, with offsets per item and `"\n\n"` between messages, exactly as `ClaudeSession._stream` does. `item/completed` with `type == "mcpToolCall"` and `server == "bt"` → `ToolItem(tool)`; other item types are ignored here (Task 4 handles approvals). `error` with `willRetry: true` is ignored (count only); with `willRetry: false` it remembers the error. `thread/tokenUsage/updated` feeds `CallMetrics.usage(prompt_tokens=last.inputTokens, completion_tokens=last.outputTokens)`. `account/rateLimits/updated` is merged by the provider into its last snapshot. Ignore every other method.
  - `turn/completed` for the current turn id: `completed` → `STATUS.clear_limited("codex")` and `TurnEnd("completed")`; `interrupted` → `TurnEnd("interrupted")`; `failed` → `failure_from(turn.error or remembered error, reset_at)`. For `usage_limit`, `reset_at` is the latest `resetsAt` among windows with `usedPercent >= 100` in the snapshot, else from `account/rateLimits/read`; with a time call `STATUS.mark_limited("codex", reset_at)`, without one `STATUS.invalidate("codex")`. `auth` → `STATUS.invalidate("codex")`. Once the id is known, notifications for any other turn id are dropped.
  - `interrupt`: if a turn id is known, send `turn/interrupt {threadId, turnId}`; if not, set a flag and send it as soon as the id is adopted. Never twice for one turn.
  - `on_exit`: dead; if in a turn, one crashed `TurnEnd`.
  - `close`: `thread/unsubscribe {threadId}` (errors ignored), then wait up to 5 s for `thread/closed` so a resume right after it loads the thread again with the new token, then `APP_SERVER.detach(threadId)`. The token is revoked by `SessionManager._forget`, as today.
  - `native_ref` is the thread id. `answer_turn` saves it after a completed turn (existing code).

- [ ] **Step 1: Write the failing tests**

`test_codex.py` uses an `AppServer` built on the fake `codex` with a fixture from Task 2 (or a hand-written stand-in until it lands), injected into `CodexProvider(app_server=…)` (constructor parameter, default `APP_SERVER`):
- `test_text_turn_streams_and_completes` (`text.ndjson`): `run_turn` returns text `"ready"`; deltas arrive in order with increasing offsets; `native_ref` equals the scrubbed thread id.
- `test_thread_start_params`: from the fake's log, `thread/start` has `sandbox == "read-only"`, `approvalPolicy == "untrusted"`, `baseInstructions` equal to `render_system_prompt(surface="text")`, and `config.mcp_servers.bt.http_headers.Authorization == "Bearer " + TOKENS.issue(sid)`.
- `test_turn_note_goes_on_the_input`: the `turn/start` input text ends with the turn's note and starts with the preamble when one is given.
- `test_bt_tool_call_becomes_tool_item` (`tool.ndjson`): `TurnResult.tools_used == ("memory_search",)`.
- `test_usage_limit_marks_status_limited` (`usage_limit.ndjson`): `TurnFailed` with `kind == "usage_limit"`, `reset_at` equal to the fixture's `resetsAt`; `STATUS.get("codex")` returns `limited`.
- `test_unauthorized_is_auth_failure`: a `turn/completed` failed with `codexErrorInfo: "unauthorized"` → `kind == "auth"`, `retryable is False`.
- `test_retry_error_does_not_end_the_turn` (`retry_then_complete.ndjson`): an `error` with `willRetry: true`, then deltas and `completed` → the turn completes.
- `test_deltas_before_turn_start_reply_are_kept`: a fixture that writes `turn/started` and two deltas before the `turn/start` reply; the result text has both deltas.
- `test_close_waits_for_thread_closed`: `close()` returns only after the fixture's `thread/closed`; with no `thread/closed`, it returns after the 5 s cap (patched to 0.1 s).
- `test_crash_mid_turn_fails_the_turn` (`crash_mid_turn.ndjson`): `TurnFailed` with `kind == "crashed"` and `output is True`; `session.dead is True`.
- `test_interrupt_before_turn_id_is_sent_once_known` (`interrupt.ndjson` with the `turn/start` reply delayed): call `interrupt()` before `start_turn` returns; the log has exactly one `turn/interrupt` with the right `turnId`; the turn ends `interrupted`.
- `test_resume_sends_a_fresh_token` (`resume.ndjson`): open, turn, close (revokes via `SessionManager.discard`), reopen with the ref; `thread/resume`'s header carries the new token, which differs from the first; the second turn's `tools_used == ("memory_search",)`.
- `test_archived_thread_is_unarchived_and_resumed`: `thread/resume` answers an error containing "archived"; the log shows `thread/unarchive` then a second `thread/resume`.
- `test_unresumable_thread_starts_fresh`: through `answer_turn` with `BT_PROVIDER=codex` and a stored ref, `thread/resume` answers `-32600 "no rollout found"`; the stored ref is cleared, `thread/start` follows, and the turn's input starts with the history preamble.
- `test_no_message_text_in_logs`: after `text.ndjson`, `caplog` contains neither the prompt nor `"ready"`.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_codex.py`
Expected: `ModuleNotFoundError: No module named 'bt.llm.codex'`.

- [ ] **Step 3: Implement `codex.py`, register it in `SESSIONS`, close the app-server in the lifespan**

- [ ] **Step 4: Run the tests and make sure they pass**

Run: `uv run python -m pytest -q tests/test_codex.py tests/test_sessions.py tests/test_turns.py`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/bt/llm/codex.py server/bt/llm/sessions.py server/bt/gateway/gateway.py server/tests/test_codex.py
git commit -m "feat: add CodexProvider on codex app-server"
```

---

### Task 4: Codex approval requests

**Files:**
- Modify: `server/bt/approvals.py` (`ask` gains `remember`)
- Modify: `server/bt/llm/codex.py` (`CodexSession.on_request`)
- Test: `server/tests/test_codex_approvals.py`, `server/tests/test_approvals.py`

**Interfaces:**
- Consumes: `APPROVALS.ask`, `summarize` from `tool_catalog`.
- Produces, in `approvals.py`: `async def ask(self, conversation_id, provider, kind, summary, *, remember: bool = True) -> Answer`. With `remember=False` the session grant cache is neither read nor written: `accept_for_session` on that row is passed back to the caller and no `(conversation, kind)` grant is added. Claude's calls are unchanged.
- Produces, in `codex.py`, `async def on_request(self, method, params) -> dict`. Codex keeps its own scoped "for this session" cache, so `accept_for_session` becomes Codex's `acceptForSession` and BT's coarse cache stays out of it:

| Method | Owner asked? | `kind` / summary | Result sent to Codex |
| --- | --- | --- | --- |
| `item/commandExecution/requestApproval` | yes, `remember=False` | `codex_command` / `summarize("command", {"command": …, "cwd": …})` | `{"decision": "accept" \| "acceptForSession" \| "decline" \| "cancel"}` |
| `item/fileChange/requestApproval` | yes, `remember=False` | `codex_file_change` / `summarize("file change", {"reason": …, "grantRoot": …})` | same decisions |
| `item/tool/requestUserInput` | yes, `remember=False` | `codex_question` / the questions' text, cut by `summarize` | accept or decline with feedback → each question id answered `{"answers": [feedback]}`; no feedback or cancel → `{"answers": {}}` |
| `mcpServer/elicitation/request` | no | n/a | `serverName == "bt"` → `{"action": "accept"}` (BT's own tools never ask, per the phase 3 owner decision); any other server → `{"action": "decline"}` |
| `item/permissions/requestApproval` | no | n/a | `{"permissions": {}}` (grant nothing; BT never widens the sandbox) |
| `execCommandApproval`, `applyPatchApproval` (legacy) | no | n/a | `{"decision": "denied"}` |
| `item/tool/call`, `account/chatgptAuthTokens/refresh`, `attestation/generate`, anything else | no | n/a | JSON-RPC error `-32601` (raise `NotHandled` from Task 1) |

A request that arrives when the session has no running turn is answered as declined or cancelled without asking. Every way a turn ends cancels its pending rows through the existing `APPROVALS.cancel_for` in `answer_turn`, and the cancelled `ask` returns `cancel`, which Codex receives as `{"decision": "cancel"}`.

- [ ] **Step 1: Write the failing tests**

`test_approvals.py`:
- `test_remember_false_skips_the_session_cache`: `ask(..., remember=False)` answered `accept_for_session` returns that decision; a second identical `ask(..., remember=False)` waits again (a new pending row).

`test_codex_approvals.py`:
- `test_declined_command_is_declined_to_codex` (`approval_declined.ndjson`): a listener answers the row `decline`; the fake's log has the reply `{"decision": "decline"}` for the request id; the row's `provider == "codex"` and `kind == "codex_command"`; the turn completes.
- `test_accept_for_session_maps_to_codex_wording`: answered `accept_for_session` → reply `{"decision": "acceptForSession"}`.
- `test_turn_end_cancels_a_pending_codex_request`: interrupt the turn while the row is pending → row `cancelled`, reply `{"decision": "cancel"}`.
- `test_bt_elicitation_is_accepted_without_a_row`: an elicitation with `serverName: "bt"` → `{"action": "accept"}` and `APPROVALS.pending() == []`; with `serverName: "other"` → `{"action": "decline"}`.
- `test_every_server_request_gets_an_answer`: parametrized over all ten methods from the protocol table plus `"made/up"`; each gets exactly one reply (result or error) within one second, with no owner answering.
- `test_summaries_stay_out_of_logs`: a command `cat secret.txt` → `caplog` doesn't contain `secret.txt`.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_codex_approvals.py tests/test_approvals.py`
Expected: failures on the missing `remember` keyword and unanswered requests.

- [ ] **Step 3: Implement `remember` and `on_request`**

- [ ] **Step 4: Run the tests and make sure they pass**

Run: `uv run python -m pytest -q tests/test_codex_approvals.py tests/test_approvals.py tests/test_claude.py`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/bt/approvals.py server/bt/llm/codex.py server/tests/test_codex_approvals.py server/tests/test_approvals.py
git commit -m "feat: route codex approval requests through saved approvals"
```

---

### Task 5: Codex status and provider selection

**Files:**
- Modify: `server/bt/llm/status.py`
- Modify: `server/bt/gateway/gateway.py` (`/ready`, new `GET /providers`)
- Modify: `server/bt/llm/codex.py` (global handlers: `account/updated` and `account/login/completed` → `STATUS.invalidate("codex")`)
- Test: `server/tests/test_status.py`, `server/tests/test_gateway.py`

**Interfaces:**
- Consumes: `APP_SERVER.ensure / request` (Task 1); `cfg.provider` (Task 1).
- Produces, in `status.py`:
  - `CODEX_NOT_INSTALLED = "The codex CLI is not installed."`, `CODEX_SIGNED_OUT = "Codex is signed out. Sign in from BT's settings in the Mac app."`, `CODEX_NOT_CHATGPT = "Codex is not signed in with ChatGPT."`, `CODEX_CHECK_FAILED = "Could not check Codex's status."`.
  - `async def codex_status(binary: str, server: AppServer = APP_SERVER) -> ProviderStatus`: `codex --version` through `_run` (version = last word of the output), then `account/read {}` on the running app-server, started if needed. That is the one process, and it opens no thread. `account: null` → signed out; `type != "chatgpt"` → `CODEX_NOT_CHATGPT`; otherwise ready with `account_label = planType`. `RpcError`, `AppServerGone` and timeouts → `CODEX_CHECK_FAILED`. The email is never copied.
  - `StatusBoard._check` dispatches `"codex"` to `codex_status(cfg.codex_bin)`. `active()` is unchanged (the active provider only); `async def all(self) -> list[ProviderStatus]` returns `claude` then `codex`, plus `ollama` when `cfg.local`.
- Produces, in `gateway.py`: `/ready` checks `CONFIG.active_provider` through `STATUS.get`, as today, which now includes `codex`. `GET /providers` → `[status.wire() for status in await STATUS.all()]`.

- [ ] **Step 1: Write the failing tests**

`test_status.py` (fake `codex` through `BT_CODEX_BIN`; the account comes from `FAKE_CODEX_ACCOUNT`):
- `test_codex_ready_with_chatgpt_plan`: `status == "ready"`, `version == "0.175.0"`, `account_label == "plus"`, and the wire dict has no `email`.
- `test_codex_signed_out`: `{"account": null, "requiresOpenaiAuth": true}` → `error` with `CODEX_SIGNED_OUT`.
- `test_api_key_account_is_not_ready`: `{"account": {"type": "apiKey"}}` → `error` with `CODEX_NOT_CHATGPT`.
- `test_codex_not_installed`: `BT_CODEX_BIN=/nonexistent` → `installed is False`, `CODEX_NOT_INSTALLED`.
- `test_login_completed_invalidates_codex_status`: after a cached ready status, the global `account/login/completed` handler runs and the next `get` calls the CLI again (count file, as the Claude status tests do).

`test_gateway.py`:
- `test_ready_reports_codex_when_selected`: `BT_PROVIDER=codex` → `/ready` lists one provider with `key == "codex"`.
- `test_providers_lists_both`: `GET /providers` returns keys `["claude", "codex"]`.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_status.py tests/test_gateway.py`
Expected: `ImportError` for `codex_status` and a 404 for `/providers`.

- [ ] **Step 3: Implement `codex_status`, `StatusBoard.all`, the handlers and the route**

- [ ] **Step 4: Run the whole server suite**

Run: `uv run python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/bt/llm/status.py server/bt/llm/codex.py server/bt/gateway/gateway.py server/tests/test_status.py server/tests/test_gateway.py
git commit -m "feat: report codex status and select it with BT_PROVIDER"
```

---

### Task 6: Device-code sign-in API

**Files:**
- Create: `server/bt/llm/codex_login.py`
- Create: `server/bt/gateway/providers.py` (router; included in `gateway.py`)
- Test: `server/tests/test_codex_login.py`

**Interfaces:**
- Consumes: `APP_SERVER.request / on_global` (Task 1), `STATUS.invalidate` (Task 5).
- Produces, in `codex_login.py`:
  - `LoginState(login_id: str, user_code: str, verification_url: str, state: Literal["pending", "succeeded", "failed"], message: str | None)`, frozen, with `wire() -> dict` (`login_id`, `user_code`, `verification_url`, `state`, `message`).
  - `LOGIN_FAILED = "Sign-in did not finish. Start it again."`, `LOGIN_CANCELLED = "Sign-in was cancelled."`.
  - `class CodexLogin(server: AppServer = APP_SERVER)`, module instance `CODEX_LOGIN`: `async def start() -> LoginState` (returns the pending one if there is one; otherwise `account/login/start {"type": "chatgptDeviceCode"}`, which is the only login type BT ever sends), `def current() -> LoginState | None`, `async def cancel() -> LoginState | None` (`account/login/cancel {loginId}`, state `failed` with `LOGIN_CANCELLED`). `account/login/completed` for the pending `loginId` sets `succeeded`, or `failed` with `LOGIN_FAILED` (Codex's own `error` text is not passed on), and calls `STATUS.invalidate("codex")`. If the app-server exits while a login is pending, the state becomes `failed`.
- Produces, in `providers.py`: `POST /providers/codex/login` → `start().wire()`; `GET /providers/codex/login` → `current().wire()` or 404; `DELETE /providers/codex/login` → `cancel()` result or 404. These routes sit behind the same origin rules as `/requests` (`OriginMiddleware`). They never log the code or URL.

- [ ] **Step 1: Write the failing tests**

`test_codex_login.py` (fake `codex` with a fixture that expects `account/login/start` and later sends `account/login/completed`):
- `test_start_returns_code_and_url`: `POST` returns `state == "pending"` and the fixture's placeholder `user_code` and `verification_url`; the fake's log shows `params == {"type": "chatgptDeviceCode"}`.
- `test_start_while_pending_returns_the_same_login`: two `POST`s → one `account/login/start` in the log, same `login_id`.
- `test_completion_succeeds_and_refreshes_status`: after the fixture's `account/login/completed {success: true}`, `GET` shows `succeeded` and the status cache for `codex` was invalidated.
- `test_failed_completion_uses_generic_message`: `{success: false, error: "device code expired at …"}` → `state == "failed"`, `message == LOGIN_FAILED`.
- `test_cancel_sends_cancel`: `DELETE` → log has `account/login/cancel {loginId}`; state `failed`, `LOGIN_CANCELLED`.
- `test_process_exit_fails_pending_login`: fixture `exit` during pending → `GET` shows `failed`.
- `test_code_never_logged`: `caplog` contains neither the user code nor the URL.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_codex_login.py`
Expected: `ModuleNotFoundError: No module named 'bt.llm.codex_login'`.

- [ ] **Step 3: Implement `CodexLogin` and the router**

- [ ] **Step 4: Run the tests and make sure they pass**

Run: `uv run python -m pytest -q tests/test_codex_login.py tests/test_gateway.py`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/bt/llm/codex_login.py server/bt/gateway/providers.py server/bt/gateway/gateway.py server/tests/test_codex_login.py
git commit -m "feat: add device-code sign-in for codex"
```

---

### Task 7: Codex sign-in in the Mac app

**Files:**
- Modify: `apple/BTKit/Sources/BTKit/Chat/ChatWire.swift` (`ProviderStatus`, `CodexLogin` decodables; `providersURL`, `codexLoginURL` on `ChatEndpoints`)
- Modify: `apple/BTKit/Sources/BTKit/Chat/ChatServer.swift` (`ChatAPI`: `providers()`, `startCodexLogin()`, `codexLogin()`, `cancelCodexLogin()`)
- Create: `apple/BTKit/Sources/BTKit/Chat/CodexSignInModel.swift`
- Modify: `apple/BTKit/Sources/BTKit/Chat/ChatSettingsView.swift`
- Test: `apple/BTKit/Tests/BTKitTests/CodexSignInTests.swift`

**Interfaces:**
- Consumes: the routes from Tasks 5 and 6.
- Produces:
  - `public struct ProviderStatus: Decodable, Equatable, Sendable { key, installed, version: String?, signedIn, accountLabel: String?, status: String, resetAt: Date?, message: String? }` (server keys are snake_case; decode with explicit `CodingKeys`, as `ServerRequest` does).
  - `public struct CodexLogin: Decodable, Equatable, Sendable { loginID, userCode, verificationURL: URL, state: String, message: String? }`.
  - `@MainActor @Observable public final class CodexSignInModel(api: ChatAPI, pollInterval: Duration = .seconds(2))`: `var codex: ProviderStatus?`, `var login: CodexLogin?`, `var error: String?`; `func refresh() async`, `func signIn() async` (starts, then polls `codexLogin()` until the state isn't `pending`, then refreshes), `func cancel() async`. One poll loop at a time; cancelled when the view disappears.
  - `ChatSettingsView` gains a "Codex" section under the server address (only when the address is valid): a status line ("Signed in · plus", "Signed out", or the server's message); a "Sign in" button when not ready; while pending, the code in a large monospaced selectable `Text` with a "Copy code" button, a `Link("Open sign-in page", destination: verificationURL)` and a "Cancel" button; on failure, the server's message. Use the Sand Grid tokens from `Design/`.

- [ ] **Step 1: Write the failing tests**

`CodexSignInTests.swift`, with a `FakeChatAPI` that scripts responses (extend the one `ChatModelTests` uses if it is shared; otherwise a local fake):
- `testDecodesProviderStatus`: the server JSON `{"key":"codex","installed":true,"version":"0.175.0","signed_in":true,"account_label":"plus","status":"ready","reset_at":null,"message":null}` decodes with `accountLabel == "plus"`.
- `testSignInPollsUntilSucceeded`: `startCodexLogin` returns pending; `codexLogin` returns pending, then succeeded; after `signIn()`, `login?.state == "succeeded"` and `providers()` was called again (status refreshed). Use `pollInterval: .milliseconds(1)`.
- `testSecondSignInDoesNotStartASecondPoll`: two concurrent `signIn()` calls → `startCodexLogin` called once.
- `testCancelClearsPendingLogin`: `cancel()` calls `cancelCodexLogin` and the state becomes `failed`.
- `testServerErrorShowsMessage`: `startCodexLogin` throws `ChatServerError` → `error` holds its message and `login == nil`.

- [ ] **Step 2: Run and watch them fail**

Run: `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build --filter CodexSignInTests`
Expected: compile errors for the missing types.

- [ ] **Step 3: Implement the wire types, API calls, model and view section**

- [ ] **Step 4: Run the package tests**

Run: `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build`
Expected: all pass.

- [ ] **Step 5: Check the view in the running app**

Run `make run` with the server on `BT_PROVIDER=codex`, open Settings, and confirm the section shows the status. Signing in is checked in Task 8. (`ImageRenderer` can't check `TextField`s; see AGENTS.md.)

- [ ] **Step 6: Commit**

```bash
git add apple/BTKit/Sources/BTKit/Chat/ apple/BTKit/Tests/BTKitTests/CodexSignInTests.swift
git commit -m "feat: sign in to codex from the Mac app settings"
```

---

### Task 8: Smoke script, settings docs and an end-to-end check

**Files:**
- Modify: `server/scripts/smoke_provider.py` (accept `codex`. For `codex` it sets `BT_PORT` to a free loopback port before the first `get_config()` and serves `bt.gateway.gateway:app` in-process with `uvicorn.Server`, as the recorder does, so `/mcp` is reachable. It then asks a question that needs `memory_search` and prints the tools used.)
- Modify: `.env.example` (commented lines only: `# BT_PROVIDER=claude`, `# BT_CODEX_BIN=codex`, `# BT_CODEX_MODEL=`, `# BT_PORT=8080`)
- Modify: `AGENTS.md` (module table rows for `bt/llm/codex.py`, `codex_rpc.py`, `codex_login.py`; one learned-mistake line: "Codex's app-server runs with `CODEX_HOME=<state dir>/codex-home`; sign in there through BT, never with the owner's `~/.codex`")
- Modify: `docs/DEVELOPMENT.md` (the 0.175.0 pin, how to install it, and how to re-record fixtures after a pin change)

The fuller docs pass is phase 6. This task adds only what a person needs to run phase 4.

- [ ] **Step 1: Run the whole server suite and the Swift suite**

Run: `uv run python -m pytest -q` (from `server/`) and `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build`
Expected: all pass.

- [ ] **Step 2: Sign in through BT and smoke-test (owner present)**

With a fresh `codex-home` (the owner moves the Task 2 folder aside themself, or uses a new `BT_DB_PATH`), start the server with `BT_PROVIDER=codex`, sign in from the Mac settings window, then run:

```bash
BT_PROVIDER=codex uv run python scripts/smoke_provider.py codex
```

Expected: `provider=codex version=0.175.0 status=ready`, a reply, `tools=memory_search`, exit 0.

- [ ] **Step 3: Send one message from the Mac app**

Expected: the reply streams, and asking Codex to run a shell command shows an approval card that declines cleanly.

- [ ] **Step 4: Commit**

```bash
git add server/scripts/smoke_provider.py .env.example AGENTS.md docs/DEVELOPMENT.md
git commit -m "docs: document the codex pin, settings and smoke test"
```

---

## Not in this plan

- Per-conversation provider switch, the handoff of unseen items, overrides for one turn, and fallback before output (phase 5). `BT_PROVIDER` is a stand-in until then.
- Browser sign-in UI (owner decision). The routes from Task 6 already serve it.
- The Codex CLI pin in the cluster's Nix module. That config isn't in this repo; Task 8 documents the version for it.
- `additionalContext` and other `experimentalApi` fields, dynamic tools (`item/tool/call`) and `turn/steer`.
- Reset credits, rate-limit upsell banners and `account/usage/read`.
