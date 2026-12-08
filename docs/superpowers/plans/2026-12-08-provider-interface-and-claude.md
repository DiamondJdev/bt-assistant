# Provider Interface and Claude Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Typed chat from the Mac app and the browser client answers through the owner's Claude subscription by default, with streaming text and BT's memory and skill tools. Ollama stays available behind `BT_LOCAL=1`, and every OpenAI API path is gone.

**Architecture:** A small provider interface (`Provider`, `Session`, typed events) replaces `respond()`. A turn runner sits between the transport (`/chat/ws`, `POST /chat`) and the providers: it builds the turn note, reads events, writes the transcript and reports failures. `ClaudeProvider` drives the Claude Agent SDK with one live session per conversation and serves the tool registry through an in-process SDK MCP server. `OllamaProvider` wraps today's Ollama tool loop. Provider status comes from the `claude` CLI's own commands and is cached for 5 minutes.

**Tech Stack:** Python 3.14, FastAPI, `claude-agent-sdk==0.2.190` (has `manylinux_2_17_aarch64` wheels), the `claude` CLI, SQLite, pytest. Swift only for one label.

**Spec:** `docs/superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md`, phase 2. Read its "Policy constraints" first. The next spec, `docs/superpowers/specs/2026-12-07-project-triage-design.md`, needs `ToolSpec` to stay the single declaration site, which this plan keeps.

## Owner decisions (2026-12-08)

- OpenAI API code is deleted, not flagged. The owner has no API keys.
- Ollama stays behind `BT_LOCAL=1`. When set, text chat uses Ollama instead of Claude, and voice (which only runs on Ollama now) is allowed. The value `1` follows the other `BT_*` flags; the owner named the variable but not the value.
- BT runs on `firefly-pi` (Pi 5, 8 GB). That affects Track A only.

## Global Constraints

- No API keys anywhere. Never add `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` to code, config, tests or `.env.example`. Startup fails if either is set in the environment.
- Never read, copy or parse anything under `~/.claude/` or `~/.codex/`. Status comes from `claude --version` and `claude auth status --json` only.
- Tests never call a real model or spawn the real `claude`. `tests/conftest.py` points `BT_CLAUDE_BIN` at a stub that exits 97, so a test that forgets to fake the CLI fails loudly.
- Diagnostics and logs stay content-free: timings, counts, error types. Never message text, tool arguments, CLI output or the account email.
- Branch: `feat/subscription-providers`, cut from `main`. Don't commit `docs/superpowers/plans/2026-10-27-pr-preview-pipeline.md`. Don't touch the Obsidian vault.
- Server tests: `uv run python -m pytest -q` from `server/`. Swift tests: `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build` from the repo root.
- New settings, all read in `bt/config.py`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `BT_LOCAL` | unset | `1` selects Ollama for text and allows voice |
| `BT_CLAUDE_BIN` | `claude` | The CLI the SDK runs (`cli_path`) and the status check calls. One value for both, so the Nix-pinned binary is the only one used. |
| `BT_CLAUDE_MODEL` | unset | Passed as `model=` when set; unset uses the plan's default |
| `BT_CLAUDE_CWD` | `claude-home` | Working directory for Claude sessions, relative to the server's CWD like `BT_MEMORY_DIR`. Created on first use. Resume looks sessions up by directory, so it must not change between restarts. |

- `BT_LLM_PROVIDER`, `BT_OPENAI_MODEL` and `OPENAI_API_KEY` are removed from config, `.env.example` and docs.
- Values from the spec: Claude idle close after 120 s; status cache 300 s; history preamble at most 64,000 bytes (16k tokens at bytes ÷ 4).
- Commit messages: `<type>: <description>`, ending with the `Co-Authored-By` line.

## Review Focus

1. **The owner's own Claude Code setup leaks into BT.** With SDK defaults, `setting_sources` falls back to user and project settings, which pulls in the owner's hooks, plugins, skills and `CLAUDE.md`, plus the built-in shell and edit tools. Expected: BT's Claude sessions see only `mcp__bt__*` tools and SOUL.md. Pinned by `test_claude_options_isolate_the_session` in Task 4.
2. **A conversation that started before this change has no Claude session.** Expected: Claude still knows what was said. Pinned by `test_first_claude_turn_gets_the_history_preamble` in Task 5.
3. **A stored `native_ref` points at a session the CLI no longer has** (state dir wiped, node moved). Expected: one silent retry with a fresh session and the preamble, not a failed turn. Pinned by `test_stale_resume_falls_back_to_a_fresh_session` in Task 5.
4. **The client disconnects mid-turn.** Expected: the Claude turn is interrupted and no reply is stored, as today. Pinned by `test_disconnect_interrupts_the_session` in Task 2.
5. **The plan's usage limit is hit.** Expected: an error frame saying when Claude is available again, and status `limited` until then, not a generic "Response failed". Pinned by `test_usage_limit_becomes_a_typed_failure` in Task 4 and `test_usage_limit_is_reported_with_reset_time` in Task 5.

---

### Task 1: Delete the OpenAI paths and put Ollama behind `BT_LOCAL`

After this task BT answers only through Ollama, as if `BT_LLM_PROVIDER=ollama` with no escalation. Claude arrives in Task 5.

**Files:**
- Modify: `server/bt/config.py` (remove `llm_provider`, `openai_api_key`, `openai_model`, `primary_model`, `_openai_key`, `_llm_provider_default`; add the four settings above)
- Modify: `server/bt/llm/router.py` (remove the OpenAI provider, `ESCALATION_PHRASES`, `wants_escalation`, `_looks_degenerate`, fallback switching)
- Modify: `server/bt/llm/streaming.py` (`completion_kwargs` loses the OpenAI branch)
- Modify: `server/bt/voice/routing.py` (remove `CloudLLMService`, `CLOUD_HISTORY_CHARS` and the second provider; Ollama only)
- Modify: `server/bt/personality/system_prompt.py` (`situation()` model line)
- Modify: `server/bt/tools/builtin.py` (`environment_report` model line)
- Modify: `server/bt/gateway/gateway.py` (`/ready`, `/config`)
- Modify: `server/bt/devui/routes.py` and `server/bt/devui/static/app.js` (drop `cloud_enabled`)
- Modify: `server/.env.example`
- Test: `server/tests/conftest.py`, `test_config.py`, `test_router.py`, `test_llm.py`, `test_streaming.py`, `test_voice_routing.py`, `test_gateway.py`, `test_builtin_tools.py`, `test_system_prompt.py`

**Interfaces:**
- Produces: `Config.local: bool`, `Config.claude_bin: str`, `Config.claude_model: str | None`, `Config.claude_cwd: str`, `Config.active_provider -> str` (`"ollama"` if `local` else `"claude"`). `Config.validate_llm()` raises `ValueError` when `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is set and non-blank (message names the variable and says BT runs on subscriptions only), and when `BT_VOICE=1` without `BT_LOCAL=1` ("Voice runs on Ollama; set BT_LOCAL=1").
- `respond()` keeps its signature minus the `provider` argument and always uses Ollama. `LLMResponse.compute` is always `"ollama"`.

- [ ] **Step 1: Update the tests first**

In `conftest.py`: delete `BT_LLM_PROVIDER`, add `os.environ.pop('ANTHROPIC_API_KEY', None)`, `os.environ.pop('OPENAI_API_KEY', None)`, `os.environ['BT_LOCAL'] = '1'` (Task 5 flips the default), and `os.environ['BT_CLAUDE_BIN'] = <tests/fakes/blocked-claude>`. Create `server/tests/fakes/blocked-claude`, an executable shell script that prints `real claude is blocked in tests` to stderr and exits 97.

Delete every test about OpenAI, escalation, degenerate-reply escalation, cloud fallback and the `cloud_enabled` field. Add to `test_config.py`:

```python
@pytest.mark.parametrize("var", ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"])
def test_api_keys_in_the_environment_stop_startup(monkeypatch, var):
    monkeypatch.setenv(var, "sk-test")
    with pytest.raises(ValueError, match=var):
        Config().validate_llm()

def test_voice_requires_local(monkeypatch):
    monkeypatch.setenv("BT_VOICE", "1")
    monkeypatch.delenv("BT_LOCAL", raising=False)
    with pytest.raises(ValueError, match="BT_LOCAL=1"):
        Config().validate_llm()

def test_active_provider_follows_bt_local(monkeypatch):
    monkeypatch.delenv("BT_LOCAL", raising=False)
    assert Config().active_provider == "claude"
    monkeypatch.setenv("BT_LOCAL", "1")
    assert Config().active_provider == "ollama"
```

Change `test_config_reports_selected_provider_and_model_without_credentials` to expect `{"provider": "ollama", "model": <BT_OLLAMA_MODEL>}` with `BT_LOCAL=1` and `{"provider": "claude", "model": "default"}` without it.

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run python -m pytest -q` from `server/`
Expected: the new config tests fail (`AttributeError: ... 'active_provider'` or no `ValueError` raised).

- [ ] **Step 3: Make the deletions and config changes**

Delete code rather than leave flags. `/ready` keeps its Ollama check whenever `active_provider == "ollama"`; when it is `"claude"`, return ready after the store check (Task 3 adds the Claude check). `/config` returns `{"voice_enabled", "provider": active_provider, "model"}`, with `model` being `ollama_model` or `claude_model or "default"`. `situation()` says `Your model is <ollama_model> via Ollama.` or `You run on Claude through the owner's subscription.`; Task 5 doesn't need to touch it again. `environment_report` keeps the Ollama reachability line only in local mode and otherwise says `BT runs on Claude.` In `.env.example`, replace the OpenAI block with a commented `# BT_LOCAL=1  # use Ollama instead of Claude` and keep the Ollama settings under it. The `openai` package stays in `pyproject.toml`: the Ollama path and Pipecat use its client.

- [ ] **Step 4: Run the tests**

Run: `uv run python -m pytest -q`
Expected: all pass. Then `grep -rn "openai_api_key\|OPENAI_API_KEY\|llm_provider\|wants_escalation" server/bt server/.env.example` prints nothing.

- [ ] **Step 5: Commit**

```bash
git add server/
git commit -m "refactor: remove OpenAI API paths, keep Ollama behind BT_LOCAL"
```

### Task 2: Provider interface, turn runner, `OllamaProvider` and `FakeProvider`

**Files:**
- Create: `server/bt/llm/provider.py` (types only)
- Create: `server/bt/llm/turns.py` (turn runner)
- Rename: `server/bt/llm/router.py` → `server/bt/llm/ollama.py` (`git mv`), then wrap the loop as a provider
- Modify: `server/bt/voice/persist.py` (import `strip_thinking` from `bt.llm.ollama`)
- Modify: `server/bt/gateway/chat_ws.py`, `server/bt/gateway/gateway.py` (`POST /chat`)
- Create: `server/tests/fakes/__init__.py`, `server/tests/fakes/provider.py` (`FakeProvider`)
- Test: `server/tests/test_turns.py`; adapt `test_chat_ws.py`, `test_gateway.py`, `test_router.py` → `test_ollama.py`

**Interfaces:**
- Produces, in `bt/llm/provider.py` (all frozen dataclasses unless noted):
  - `Failure(kind: Literal["usage_limit", "auth", "crashed", "other"], message: str, retryable: bool, reset_at: float | None = None)`
  - `TextDelta(item_id: str, offset: int, chunk: str)`; `offset` is the character offset of `chunk` within its item.
  - `ToolItem(name: str)`, a finished tool call. Arguments and results are not carried.
  - `TurnEnd(status: Literal["completed", "interrupted", "failed"], failure: Failure | None = None)`
  - `ProviderEvent = TextDelta | ToolItem | TurnEnd`. The spec's `request` event arrives in phase 3.
  - `TurnInput(text: str, note: str, history: list[LLMContextMessage], preamble: str | None = None)`. `history` ends with the current user message; `note` is the `turn_note(...)` string.
  - `TurnIO(call_client: Callable[[str, str, str], Awaitable[str]] | None = None, telemetry: TurnMetrics | None = None)`, the per-turn hooks. A session outlives a socket, so these come with each turn.
  - `Conversation(session_id: str, ctx: ToolContext | None, client_tools: tuple[dict[str, Any], ...] = ())`
  - `class Session(Protocol)`: `native_ref: str | None`; `def events(self) -> AsyncIterator[ProviderEvent]` (one iterator for the session's life; each turn ends with exactly one `TurnEnd`); `async def start_turn(self, turn: TurnInput, io: TurnIO) -> None`; `async def interrupt(self) -> None`; `async def close(self) -> None`.
  - `class Provider(Protocol)`: `key: str`; `model: str`; `async def open_session(self, conv: Conversation, resume_ref: str | None) -> Session`; `async def status(self) -> ProviderStatus` (type from Task 3; until then annotate as `Any`).
  - `class TurnFailed(Exception)` with attribute `failure: Failure`.
- Produces, in `bt/llm/turns.py`:
  - `TurnResult(text: str, compute: str, tools_used: tuple[str, ...])`
  - `async def run_turn(session: Session, provider_key: str, turn: TurnInput, io: TurnIO, on_delta: Callable[[str], Awaitable[None]] | None) -> TurnResult`. Calls `start_turn`, reads `events()` until `TurnEnd`, forwards each `TextDelta.chunk` to `on_delta`, collects text and tool names. Returns on `completed`; raises `TurnFailed` on `failed`; raises `TurnFailed(Failure("other", "interrupted", True))` on `interrupted`. On `CancelledError` it awaits `session.interrupt()` (suppressing its errors) and re-raises.
  - `async def prepare_turn(session_id: str, text: str, context: str | None) -> TurnInput`. Stores the user turn, loads history, and builds the note with `turn_note(recent_user_text(history), session_id=..., turns=..., context=context)`. This is the code currently at the top of `_Connection.answer` and `chat()`.
  - `def open_conversation_session(conv: Conversation) -> Awaitable[Session]` returns `OllamaProvider().open_session(conv, None)` in this task. Task 5 replaces its body with the session manager. Callers use only this name.
- Produces, in `bt/llm/ollama.py`: `OllamaProvider` with `key = "ollama"`, `model = CONFIG.ollama_model`. Its session runs the existing loop for each `start_turn` in a task and turns the loop's `on_delta` calls into `TextDelta` events, tool calls into `ToolItem`, the return into `TurnEnd("completed")`, and an exception into `TurnEnd("failed", Failure("other", type(exc).__name__, True))`. It uses `turn.history` and `turn.note` with `with_turn_note`, as `respond` does now. `interrupt()` cancels the task and emits `TurnEnd("interrupted")`. Telemetry stays inside the loop, unchanged.
- Produces, in `tests/fakes/provider.py`: `FakeProvider(script: list[list[ProviderEvent]], key="fake", model="fake-1")`. Each `start_turn` emits the next inner list. It records `opened: list[str | None]` (the resume refs), `turns: list[TurnInput]` and `interrupted: int`.

- [ ] **Step 1: Write `test_turns.py`**

```python
async def test_run_turn_streams_text_and_returns_the_result():
    provider = FakeProvider([[TextDelta("m1", 0, "Hel"), TextDelta("m1", 3, "lo"), ToolItem("memory_search"), TurnEnd("completed")]])
    session = await provider.open_session(Conversation("s1", None), None)
    seen = []
    async def collect(chunk): seen.append(chunk)
    result = await run_turn(session, "fake", TurnInput("hi", "note", []), TurnIO(), on_delta=collect)
    assert seen == ["Hel", "lo"]
    assert result == TurnResult("Hello", "fake", ("memory_search",))

async def test_failed_turn_raises_typed_failure():
    failure = Failure("usage_limit", "limited", True, reset_at=1_800_000_000.0)
    ...  # script [TurnEnd("failed", failure)]
    with pytest.raises(TurnFailed) as err:
        await run_turn(...)
    assert err.value.failure == failure

async def test_cancelled_turn_interrupts_the_session():
    ...  # script a turn that never ends; cancel the run_turn task
    assert provider.interrupted == 1
```

In `test_chat_ws.py`, replace `_install(monkeypatch, fake)` (which patched `respond`) with a helper that patches `bt.llm.turns.open_conversation_session` to return a `FakeProvider` session. Keep every existing test's assertions on frames. Add `test_disconnect_interrupts_the_session`: start a turn whose script never ends, close the socket, and assert `provider.interrupted == 1` and that no `bt` turn was stored.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_turns.py tests/test_chat_ws.py`
Expected: `ModuleNotFoundError: No module named 'bt.llm.provider'`.

- [ ] **Step 3: Implement the types, runner, `OllamaProvider` and `FakeProvider`**

`_Connection.answer` and `chat()` become: `turn = await prepare_turn(...)`, `session = await open_conversation_session(Conversation(sid, ctx, tuple(self.client_tools or ())))`, `result = await run_turn(session, ..., TurnIO(self.call_client, telemetry), on_delta=delta)`, then store and send `done` exactly as now. In this task only, close the session after the turn. `call_client` keeps its current signature and behaviour, including `tool_approval` handling. `_tools_problem` keeps checking client tool names against `openai_tools()`.

- [ ] **Step 4: Run all server tests**

Run: `uv run python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/
git commit -m "refactor: drive chat through a provider interface and turn runner"
```

### Task 3: Provider status checks, `/ready` and the `session` frame

**Files:**
- Create: `server/bt/llm/status.py`
- Create: `server/tests/fakes/claude` (executable Python stub)
- Modify: `server/bt/gateway/gateway.py` (`/ready`), `server/bt/gateway/chat_ws.py` (`session` frame)
- Test: `server/tests/test_status.py`, `test_gateway.py`, `test_chat_ws.py`

**Interfaces:**
- Produces, in `bt/llm/status.py`:
  - `ProviderStatus(key: str, installed: bool, version: str | None, signed_in: bool, account_label: str | None, status: Literal["ready", "limited", "error"], reset_at: float | None = None, message: str | None = None)`, frozen, with `def wire(self) -> dict[str, Any]` (`dataclasses.asdict`).
  - `async def claude_status(bin: str) -> ProviderStatus`. Runs `[bin, "--version"]` and `[bin, "auth", "status", "--json"]` with `asyncio.create_subprocess_exec`, 10 s timeout each. Reads only `loggedIn`, `authMethod` and `subscriptionType` from the JSON. `signed_in` is `loggedIn is True and authMethod == "claude.ai"`. `account_label` is `subscriptionType` (for example `"pro"`), never the email. Messages: missing binary → `installed=False, status="error", message="The claude CLI is not installed."`; logged out → `"Claude is signed out. Run \`claude auth login\` on the server as the BT user."`; logged in with another `authMethod` → `"Claude is not signed in with a subscription."`; timeout or bad JSON → `"Could not check Claude's status."`. Never log the CLI's output.
  - `async def ollama_status() -> ProviderStatus`, the check `/ready` does today (`/api/tags`, model installed), as a status.
  - `class StatusBoard`, one module-level instance `STATUS`: `async def get(self, key: str) -> ProviderStatus` (cached for 300 s; concurrent callers share one check through an `asyncio.Lock`), `def invalidate(self, key: str) -> None`, `def mark_limited(self, key: str, reset_at: float | None) -> None` (the next `get` returns `status="limited"` with that `reset_at` until the time passes, then re-checks), and `async def active(self) -> list[ProviderStatus]` returning `[await self.get(CONFIG.active_provider)]`.
- `/ready`: 503 when the store check fails or the active provider has `installed=False` (for Ollama, also unreachable or model missing, keeping today's reasons). Otherwise 200 with `{"status": "ready", "voice_enabled": ..., "providers": [s.wire() ...]}`. A signed-out or limited Claude still returns 200, so `bt-deploy` doesn't roll back a good release over a sign-in problem; the status is in the body.
- `session` frame: `{"type": "session", "session_id": ..., "providers": [...]}`. The spec calls this the `hello` frame, but `hello` is the client's frame here, so the server's greeting carries it. Pushing updates when status changes comes with the provider switch in phase 5.

- [ ] **Step 1: Write the fake CLI and `test_status.py`**

`tests/fakes/claude`: `#!/usr/bin/env python3`. `--version` prints `$FAKE_CLAUDE_VERSION` (default `2.1.330 (Claude Code)`); `auth status --json` prints `$FAKE_CLAUDE_AUTH` (default `{"loggedIn": true, "authMethod": "claude.ai", "subscriptionType": "pro", "email": "someone@example.com"}`); if `$FAKE_CLAUDE_SLEEP` is set it sleeps that many seconds first. Anything else exits 2.

Tests (each sets `BT_CLAUDE_BIN` to the fake and resets `STATUS`):
- `test_signed_in_subscription_is_ready`: `status == "ready"`, `version == "2.1.330"`, `account_label == "pro"`, and `"someone@example.com" not in json.dumps(s.wire())`.
- `test_logged_out_is_an_error_with_the_sign_in_command`: `loggedIn: false` → `status == "error"`, `"claude auth login" in message`.
- `test_non_subscription_auth_is_rejected`: `authMethod: "api-key"` → `signed_in is False`, `status == "error"`.
- `test_missing_binary_is_not_installed`: bin `/nonexistent/claude` → `installed is False`.
- `test_hung_cli_times_out`: `FAKE_CLAUDE_SLEEP=30`, patch the timeout to 0.2 → `status == "error"`.
- `test_status_is_cached_and_limited_overrides`: two `get` calls run the CLI once (count invocations with a file the fake appends to); after `mark_limited("claude", time.time() + 60)` the result is `limited` with that `reset_at`.

In `test_gateway.py`, change the readiness tests: Claude mode returns 200 with `providers[0]["key"] == "claude"`, a missing CLI returns 503, and the Ollama cases stay as they are under `BT_LOCAL=1`. In `test_chat_ws.py`, assert the `session` frame has a `providers` list.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_status.py`
Expected: `ModuleNotFoundError: No module named 'bt.llm.status'`.

- [ ] **Step 3: Implement `status.py` and wire `/ready` and the `session` frame**

- [ ] **Step 4: Run all server tests**

Run: `uv run python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/
git commit -m "feat: report provider status in /ready and the session frame"
```

### Task 4: `ClaudeProvider` with replay tests

**Files:**
- Modify: `server/pyproject.toml` (add `claude-agent-sdk==0.2.190`), `server/uv.lock`
- Create: `server/bt/llm/claude.py` (provider and session)
- Create: `server/bt/llm/claude_tools.py` (registry → SDK MCP server)
- Create: `server/scripts/record_claude_fixture.py` (manual, never in CI)
- Create: `server/tests/fakes/claude_replay.py` (`ReplayTransport`)
- Create: `server/tests/fixtures/claude/text.ndjson`, `tool.ndjson`, `usage_limit.ndjson`
- Test: `server/tests/test_claude.py`

**Interfaces:**
- Consumes: everything in `bt/llm/provider.py`; `ProviderStatus`, `claude_status`, `STATUS` from Task 3; `specs()`, `run_tool`, `ToolContext` from `bt/tools/registry.py`; `render_system_prompt` from `bt/personality/system_prompt.py`.
- Produces, in `bt/llm/claude_tools.py`: `def bt_mcp_server(ctx: ToolContext | None, client_tools: Sequence[dict[str, Any]], io: Callable[[], TurnIO]) -> tuple[McpSdkServerConfig, list[str]]`. Returns the server (named `"bt"`) and the allowed tool names (`"mcp__bt__<name>"`). Each registry `ToolSpec` becomes an `SdkMcpTool` with `input_schema={"type": "object", "properties": spec.properties, "required": list(spec.required)}`; its handler returns `{"content": [{"type": "text", "text": await run_tool(spec, ctx, args)}]}`. Each client tool (OpenAI shape, as `hello` stores it) becomes a tool whose handler calls `io().call_client(str(uuid4()), name, json.dumps(args))` and appends `name` to `ctx.used`, matching today's client-tool path. If `io().call_client` is `None`, it returns `"<name> is not available right now."`. With `ctx is None` (tools disabled), there are no tools.
- Produces, in `bt/llm/claude.py`:
  - `def claude_options(conv: Conversation, resume_ref: str | None, server: McpSdkServerConfig, allowed: list[str], can_use_tool) -> ClaudeAgentOptions` with exactly: `system_prompt=render_system_prompt(surface="text")` (a plain string, not the Claude Code preset), `tools=[]`, `allowed_tools=allowed`, `setting_sources=[]`, `strict_mcp_config=True`, `plugins=[]`, `mcp_servers={"bt": server}`, `permission_mode="default"`, `can_use_tool=can_use_tool`, `include_partial_messages=True`, `resume=resume_ref`, `cli_path=CONFIG.claude_bin`, `cwd=CONFIG.claude_cwd`, `model=CONFIG.claude_model`. Check each name against 0.2.190's `ClaudeAgentOptions`; the names above were checked on 2026-12-08.
  - `async def deny_unlisted(tool_name, input, context) -> PermissionResultAllow | PermissionResultDeny`: allows names starting with `mcp__bt__`, denies everything else with message `"BT does not allow that tool."`. Phase 3 replaces this with saved approvals.
  - `class ClaudeProvider` with `key = "claude"`, `model = CONFIG.claude_model or "default"`, and a constructor argument `transport_factory: Callable[[], Transport] | None = None` (tests pass a `ReplayTransport`; production passes nothing). `status()` returns `await STATUS.get("claude")`.
  - `class ClaudeSession`. `open_session` creates `ClaudeSDKClient(options, transport=...)`, awaits `connect()` with no prompt, and starts one reader task over `receive_messages()` that pushes `ProviderEvent`s onto an `asyncio.Queue`; `events()` reads that queue. `start_turn` composes the prompt as `"\n\n".join(p for p in (turn.preamble, turn.text, turn.note) if p)`, stores `io` for the tool handlers, and calls `client.query(prompt)`. `interrupt()` calls `client.interrupt()`. `close()` calls `client.disconnect()` and cancels the reader.
  - Message mapping:

| SDK message | Event |
| --- | --- |
| `SystemMessage` with `subtype == "init"` | sets `native_ref = data["session_id"]` |
| `StreamEvent`, `event["type"] == "content_block_delta"`, `delta.type == "text_delta"` | `TextDelta(item_id=f"{message_id}:{index}", offset, text)`. Thinking deltas are ignored. When a new text block starts after earlier text in the same turn, first emit `TextDelta(..., "\n\n")` so text before and after a tool call doesn't run together. |
| `AssistantMessage` content `ToolUseBlock` | `ToolItem(name)` with the `mcp__bt__` prefix stripped |
| `RateLimitEvent` with `rate_limit_info.status == "rejected"` | remember `resets_at` for the result |
| `ResultMessage`, `is_error` false | `native_ref = session_id`; `TurnEnd("completed")` |
| `ResultMessage`, `is_error` true, `api_error_status == 429` or a rejected rate limit was seen | `TurnEnd("failed", Failure("usage_limit", "Claude's usage limit was reached.", True, reset_at))`, and `STATUS.mark_limited("claude", reset_at)` |
| `ResultMessage`, `is_error` true, `api_error_status in (401, 403)` | `Failure("auth", ..., False)` and `STATUS.invalidate("claude")` |
| `ResultMessage`, other errors | `Failure("other", subtype, True)` |
| reader ends, or raises `CLIConnectionError` / `ProcessError`, during a turn | `TurnEnd("failed", Failure("crashed", type(exc).__name__, True))`; the session marks itself `dead = True` so Task 5 reopens it |

  - Telemetry: on `start_turn`, `io.telemetry.start_call(SimpleNamespace(key="claude", model=self.model))`; first `TextDelta` calls `output()` and `visible()`; the `ResultMessage.usage` dict maps `input_tokens` → `prompt_tokens` and `output_tokens` → `completion_tokens` (pass a `SimpleNamespace` to `CallMetrics.usage`); `finish("completed" | "error")`; then `await telemetry.publish()`.
- Produces, in `tests/fakes/claude_replay.py`: `class ReplayTransport(Transport)` built from a fixture path, plus `die_after_lines: int | None` for crash tests. Before writing it, read how 0.2.190 talks to the CLI (`claude_agent_sdk/_internal/query.py`: `initialize` around line 376, control handling around lines 431–760). Behaviour:
  - `write()` parses each JSON line the SDK sends. A `control_request` with `subtype == "initialize"` is answered with a `control_response` carrying the same `request_id` and the response shape `query.py` expects. A user message releases the fixture's next turn.
  - `read_messages()` yields fixture lines in order. A line `{"replay": "call_tool", "name": ..., "arguments": {...}}` becomes a `control_request` with `subtype: "mcp_message"`, `server_name: "bt"` and a JSON-RPC `tools/call` message; the transport waits for the SDK's `control_response`, then records the result in `tool_results`. A line `{"replay": "end_turn"}` waits for the next user message.
  - It records `writes` (the parsed lines it received) so tests can assert on what the SDK sent.
- Produces, in `scripts/record_claude_fixture.py`: `uv run python scripts/record_claude_fixture.py OUT.ndjson "prompt" ["prompt" ...]`. Runs a real `ClaudeSession` (the options above, real CLI) with a transport that wraps the SDK's subprocess transport and writes each CLI-to-SDK line to OUT. It rewrites `mcp_message` control requests as `{"replay": "call_tool", ...}` lines, adds `{"replay": "end_turn"}` between prompts, and scrubs values: the home directory → `/home/bt`, the `claude_cwd` path → `/srv/bt/claude-home`, `email`, `orgId`, `orgName` and any UUID-looking `session_id` other than the first → fixed placeholders.

- [ ] **Step 1: Record the fixtures (manual, uses the owner's plan once)**

Run from `server/`, on the Mac, signed in:

```bash
uv run python scripts/record_claude_fixture.py tests/fixtures/claude/text.ndjson "Say hello in five words."
uv run python scripts/record_claude_fixture.py tests/fixtures/claude/tool.ndjson "Search your memories for coffee and tell me what you find."
```

Then check for anything private: `grep -c "$USER\|@" tests/fixtures/claude/*.ndjson` must print `0` for each file (adjust the scrubber if not). Write `usage_limit.ndjson` by hand from `text.ndjson`: replace the assistant output with one `rate_limit_event` whose `rate_limit_info.status` is `"rejected"` and `resetsAt` is `1800000000`, followed by a `result` with `is_error: true` and `api_error_status: 429`. Field spellings come from the recorded lines and the SDK's `message_parser.py`.

- [ ] **Step 2: Write `test_claude.py`**

- `test_claude_options_isolate_the_session`: build options for a `Conversation` with a `ToolContext` and assert `tools == []`, `setting_sources == []`, `strict_mcp_config is True`, `plugins == []`, `cli_path == CONFIG.claude_bin`, every `allowed_tools` entry starts with `mcp__bt__`, `memory_search` is among them, and `system_prompt` is a `str` containing SOUL.md's first line.
- `test_deny_unlisted_blocks_builtin_tools`: `Bash` → `PermissionResultDeny`; `mcp__bt__memory_search` → `PermissionResultAllow`.
- `test_text_replay_streams_and_records_native_ref`: replay `text.ndjson`, run one turn through `run_turn`; the joined deltas equal the recorded reply, `TurnEnd` is `completed`, `session.native_ref` equals the fixture's session id, and the user line in `transport.writes` contains the turn note after the text.
- `test_tool_replay_runs_the_registry_tool`: put a memory file in the test memory dir, replay `tool.ndjson`; `transport.tool_results[0]` contains that memory's body, `ToolItem("memory_search")` was emitted, and `ctx.used == ["memory_search"]`.
- `test_client_tool_goes_through_call_client`: a `Conversation` with one client tool `calendar_list`, and a hand-written fixture that calls it; the fake `call_client` receives name `calendar_list` and the JSON arguments, and its return value is the tool result.
- `test_usage_limit_becomes_a_typed_failure`: replay `usage_limit.ndjson`; `TurnFailed.failure.kind == "usage_limit"`, `reset_at == 1800000000`, and `(await STATUS.get("claude")).status == "limited"`.
- `test_crash_mid_turn_is_typed`: `text.ndjson` with `die_after_lines=3`; `failure.kind == "crashed"` and `session.dead is True`.
- `test_resume_ref_is_passed`: `open_session(conv, "abc")` builds options with `resume == "abc"`.

- [ ] **Step 3: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_claude.py`
Expected: `ModuleNotFoundError: No module named 'bt.llm.claude'`.

- [ ] **Step 4: Add the dependency and implement**

Run `uv add claude-agent-sdk==0.2.190 --python 3.14` from `server/`, then write `claude_tools.py`, `claude.py`, `ReplayTransport` and the recording script.

- [ ] **Step 5: Run all server tests**

Run: `uv run python -m pytest -q`
Expected: all pass, and the blocked-claude stub was never run (no `real claude is blocked` in the output).

- [ ] **Step 6: Commit**

```bash
git add server/pyproject.toml server/uv.lock server/bt/llm/claude.py server/bt/llm/claude_tools.py server/scripts/record_claude_fixture.py server/tests/fakes/claude_replay.py server/tests/fixtures/claude server/tests/test_claude.py
git commit -m "feat: add ClaudeProvider on the Claude Agent SDK"
```

### Task 5: Session manager, resume and history, and Claude as the default

**Files:**
- Create: `server/bt/llm/sessions.py`
- Create: `server/bt/llm/handoff.py`
- Modify: `server/bt/transcript/store.py` (new table and two methods)
- Modify: `server/bt/llm/turns.py` (`open_conversation_session`, stale-resume retry)
- Modify: `server/bt/gateway/gateway.py` (lifespan closes sessions), `server/bt/gateway/chat_ws.py` (error frames for typed failures)
- Modify: `server/tests/conftest.py` (drop `BT_LOCAL=1`; Claude becomes the test default, still with the blocked stub)
- Modify: `server/bt/client/app.mjs` (labels), `apple/BTKit/Sources/BTKit/Screens/BT/BTLive.swift` (label)
- Test: `server/tests/test_sessions.py`, `test_handoff.py`, `test_store.py`, `test_chat_ws.py`, `apple/BTKit/Tests/BTKitTests/BTLiveTests.swift`

**Interfaces:**
- Consumes: `ClaudeProvider`, `OllamaProvider`, `run_turn`, `prepare_turn`, `STATUS`.
- Produces, in `store.py`: table `provider_refs(session_id TEXT NOT NULL REFERENCES sessions(id), provider TEXT NOT NULL, native_ref TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (session_id, provider))`, created by `SCHEMA`. Phase 5 adds its last-seen column here. Methods `native_ref(session_id: str, provider: str) -> str | None` and `set_native_ref(session_id: str, provider: str, ref: str | None) -> None` (`None` deletes the row).
- Produces, in `handoff.py`: `def history_preamble(turns: Sequence[Turn], limit_bytes: int = 64_000) -> str | None`. `turns` are the turns before the current message. It returns `None` when there are none. Otherwise it returns `"Earlier in this conversation, from BT's transcript:\n"` followed by lines `Pilot: <text>` / `BT: <text>`, keeping the newest turns that fit in `limit_bytes` (UTF-8). When older turns were dropped, it starts with `"Older messages were left out."`. Phase 5 extends this file with last-seen markers and `bt_conversation_read`.
- Produces, in `sessions.py`: `class SessionManager(providers: Mapping[str, Provider], idle_secs: float = 120.0)`, one module instance `SESSIONS` built with `{"claude": ClaudeProvider(), "ollama": OllamaProvider()}`:
  - `async def acquire(self, conv: Conversation, provider_key: str) -> tuple[Session, bool]`. Returns the live session and `fresh` (True when it was opened without a resume ref). It reuses the live session unless that session is `dead`, belongs to another provider, or was opened with different client tool names, in which case it closes it first. When opening, it reads `store.native_ref(...)` and passes it as `resume_ref`. It cancels any pending idle close.
  - `def release(self, session_id: str) -> None` schedules `close` after `idle_secs` with `loop.call_later`.
  - `async def discard(self, session_id: str, *, forget_ref: bool) -> None` closes now, and with `forget_ref=True` also calls `set_native_ref(..., None)`.
  - `async def close_all(self) -> None`, called from the gateway lifespan on shutdown.
- `open_conversation_session` is removed. `turns.py` gains `async def answer_turn(session_id: str, text: str, context: str | None, conv: Conversation, io: TurnIO, on_delta) -> TurnResult`, which both callers now use. It runs `prepare_turn`, then `acquire(conv, CONFIG.active_provider)`. If the session is fresh, it sets `preamble = history_preamble(<transcript turns before this one>)`. It runs the turn and, after success, saves `session.native_ref` with `set_native_ref`. It always calls `release` in `finally`. Retry rule: if the turn ran with a resume ref and ended `failed` before any `TextDelta`, it calls `discard(forget_ref=True)`, reopens fresh with the preamble, and runs the turn once more. A second failure raises.
- Error frames: `chat_ws` maps `TurnFailed` by kind. `usage_limit` → `"Claude is limited until <h:mm AM/PM>."` (server local time from `reset_at`; `"Claude's usage limit was reached."` when `reset_at` is `None`), plus `"reset_at": <epoch>` in the frame. `auth` → `"Claude is signed out. Run claude auth login on the server."`. `crashed` and `other` → today's `FAILED`. `POST /chat` returns 502 with the same messages. The frame shape is otherwise unchanged; the Mac app shows the `message`.
- Labels: `compute: "claude"` shows as `Claude` in the Mac app (`BTLive.providerName`) and the browser client (`app.mjs` lines 42 and 187 use a lookup `{claude: 'Claude', ollama: 'Ollama', openai: 'OpenAI'}`). Old transcripts still contain `openai`, so that label stays.

- [ ] **Step 1: Write the tests**

`test_handoff.py`: no prior turns → `None`; three short turns → the exact rendered string; turns totalling more than `limit_bytes` → starts with `Older messages were left out.`, contains the newest turn, and `len(result.encode()) <= limit_bytes + 100`.

`test_store.py`: `set_native_ref` then `native_ref` round-trips; `None` deletes it; refs are per provider.

`test_sessions.py` (with `FakeProvider` registered as `"claude"` via `monkeypatch`):
- `test_second_turn_reuses_the_live_session`: two `answer_turn` calls open one session.
- `test_idle_session_is_closed_and_resumed_by_ref`: `idle_secs=0.05`; after a turn, wait 0.1 s; the session is closed; the next turn opens with `resume_ref` equal to the stored ref.
- `test_first_claude_turn_gets_the_history_preamble`: store two earlier turns, then `answer_turn`; `provider.turns[0].preamble` contains both texts. A second turn's `preamble` is `None`.
- `test_stale_resume_falls_back_to_a_fresh_session`: stored ref `"gone"`, and the script's first turn is `[TurnEnd("failed", Failure("other", "error_during_execution", True))]`; the result is the second turn's text, `provider.opened == ["gone", None]`, and the stored ref is the new one.
- `test_changed_client_tools_reopen_the_session`: different tool names on the second turn → two opens.
- `test_dead_session_is_reopened`.

`test_chat_ws.py`: change the Task 2 helper to register a `FakeProvider` as `"claude"` in `SESSIONS` (it can no longer patch `open_conversation_session`). Add `test_usage_limit_is_reported_with_reset_time` (an error frame with `reset_at` and a message starting `Claude is limited until`), plus `test_signed_out_is_reported`.

`BTLiveTests.swift`: add `#expect(BTLive.providerName("claude") == "Claude")`.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_handoff.py tests/test_sessions.py tests/test_store.py`
Expected: import errors for `bt.llm.handoff` and `bt.llm.sessions`, and an `AttributeError` for `set_native_ref`.

- [ ] **Step 3: Implement, then flip the default**

Remove `BT_LOCAL=1` from `conftest.py`. Tests that need Ollama set it themselves with `monkeypatch`.

- [ ] **Step 4: Run every suite**

Run: `uv run python -m pytest -q` from `server/`, then `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build` from the repo root.
Expected: both pass.

- [ ] **Step 5: Commit**

```bash
git add server/ apple/BTKit/Sources/BTKit/Screens/BT/BTLive.swift apple/BTKit/Tests/BTKitTests/BTLiveTests.swift
git commit -m "feat: answer chat through Claude by default with resumable sessions"
```

### Task 6: Smoke script, end-to-end check and docs

**Files:**
- Create: `server/scripts/smoke_provider.py`
- Modify: `README.md`, `AGENTS.md`, `docs/DEVELOPMENT.md` (only the parts phase 2 changes)

**Interfaces:**
- Consumes: `SESSIONS`, `answer_turn`, `STATUS`.
- Produces: `uv run python scripts/smoke_provider.py [claude|ollama]`. It prints the provider status (key, version, status; never the account fields), opens a scratch conversation in a temporary database, sends `"Reply with the single word: ready"`, and prints the reply, the elapsed time and `tools_used`. Exit 0 on a completed turn, 1 otherwise. Not run in CI or by pytest.

- [ ] **Step 1: Write the smoke script and run it on the Mac**

Run: `uv run python scripts/smoke_provider.py claude` from `server/`
Expected: status `ready`, a one-word reply, exit 0.

- [ ] **Step 2: Check the Mac app end to end**

Start the server with `make server` (no `BT_LOCAL`, no API keys in the environment), point the Mac app at it, and in one conversation:
1. Send a message: text streams in, and the badge says Claude.
2. Ask "what do you remember about me?": the reply uses `memory_search`, and `tools_used` in the `done` frame lists it.
3. Ask BT to open a skill: `load_skill` runs.
4. Ask about today's calendar: the client tool call reaches the app and the answer uses it.
5. Restart the server and send another message in the same conversation: Claude still knows the earlier turns (resumed by `native_ref`).
6. `curl -s localhost:8081/ready` shows `providers[0].status == "ready"`.

Write down anything that failed and fix it before step 3.

- [ ] **Step 3: Update the docs**

Run the `humanizer:humanizer` skill on the new text. README: BT answers through the owner's Claude subscription by running the official `claude` CLI through the Agent SDK; sign in once with `claude auth login` as the user that runs BT; no API keys, and startup refuses to run if one is set; `BT_LOCAL=1` switches to Ollama, which voice needs. AGENTS.md: update the first paragraph (OpenAI default → Claude via the Agent SDK, Ollama with `BT_LOCAL=1`), add `bt/llm/` files to the module table (`provider.py`, `turns.py`, `claude.py`, `ollama.py`, `sessions.py`, `status.py`), and add two learned items: "Claude sessions must keep `setting_sources=[]` and `tools=[]`, or the owner's own Claude Code settings and built-in tools load into BT" and "Tests block the real `claude` binary through `BT_CLAUDE_BIN`; record new fixtures with `scripts/record_claude_fixture.py` and scrub them before committing". DEVELOPMENT.md: the fixture recording and smoke commands.

- [ ] **Step 4: Run the full test suites once more**

Run: `uv run python -m pytest -q` from `server/`, and the Swift tests.
Expected: both pass.

- [ ] **Step 5: Commit**

```bash
git add server/scripts/smoke_provider.py README.md AGENTS.md docs/DEVELOPMENT.md
git commit -m "docs: describe Claude subscription chat and BT_LOCAL"
```

## Not in this plan

- Approvals table, `/mcp` endpoint and `needs_approval` (phase 3). Until then `can_use_tool` denies anything outside `mcp__bt__*`.
- `CodexProvider` (phase 4). `codex` isn't installed on the Mac yet.
- Provider switching, last-seen markers, `bt_conversation_read`, status push on change, and the switch UI (phase 5).
- Marking interrupted turns after a restart: nothing about an unfinished turn is stored today, so there's nothing to mark.
