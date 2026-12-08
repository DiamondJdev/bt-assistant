# MCP Endpoint, Client-Tool Relay and Approvals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** BT's tools are reachable over a streamable-HTTP MCP endpoint at `/mcp`, client tools relay to the conversation's connected app from either path, and tool approvals become saved rows any connected client can answer, replacing `deny_unlisted`.

**Architecture:** One tool catalog (`bt/llm/tool_catalog.py`) builds the per-conversation tool list (registry plus the client's tools) and is wrapped twice: as the in-process SDK MCP server for Claude, and as a low-level `mcp` server mounted at `/mcp`. `/mcp` authenticates every call with a bearer token: a per-conversation token (minted for Codex in phase 4) or the long-lived agent token `BT_MCP_TOKEN`. Approvals live in a new `requests` table managed by `bt/approvals.py`; a waiting tool call awaits an `asyncio.Future` with no timeout, and every connected chat socket gets `request` and `request_resolved` frames. Claude's `can_use_tool` sends anything not pre-allowed through the same table.

**Tech Stack:** Python 3.14, FastAPI, `mcp==2.3.0` (already in `uv.lock` through `claude-agent-sdk`; this plan pins it directly), `claude-agent-sdk==0.2.190`, SQLite, pytest; Swift (BTKit) for the Mac card; plain JavaScript for the browser client.

**Spec:** `docs/superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md`, phase 3 ("Tool layer", "Approvals", "Restarts and idle sessions"). Read "Policy constraints" first. `docs/superpowers/specs/2026-12-07-project-triage-design.md` relies on `needs_approval` and on requests from outside agents waiting until the owner answers from any device; this plan provides both.

## Owner decisions (2026-12-08)

- The approval card goes into the server, the Mac app and the browser client in this plan.
- Every connected client sees every pending request, whatever conversation it has open. Requests from outside agents have no conversation.
- `needs_approval` applies only to calls made with the outside-agent token. BT's own chats (Claude in-process now, Codex over a per-conversation token in phase 4) run `memory_write` without asking, as today.
- `/mcp` answers 401 to any request without a valid bearer token, reads included.

## Global Constraints

- No API keys anywhere. `BT_MCP_TOKEN` is a BT-issued shared secret, not a provider key; never log it, never put a value in `.env.example` (only a commented `# BT_MCP_TOKEN=` line).
- Never read, copy or parse anything under `~/.claude/` or `~/.codex/`.
- Tests never call a real model or spawn the real `claude`; the blocked stub in `tests/conftest.py` stays. Use `FakeProvider`, `ReplayTransport` and hand-written fixtures.
- Diagnostics and logs stay content-free: request ids, kinds, counts and timings only. Never log a request's `summary`, tool arguments, feedback text or tokens.
- Don't touch the Obsidian vault. Don't commit `docs/superpowers/plans/2026-10-27-pr-preview-pipeline.md`.
- Server tests: `uv run python -m pytest -q` from `server/`. Swift tests: `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build` from the repo root. Browser tests: `node --test server/tests/*.test.mjs`.
- Claude sessions keep `setting_sources=[]` and `tools=[]` (AGENTS.md).
- Values from the spec: `CLIENT_TOOL_TIMEOUT_SECS` (120 s) stays for client tools only; approval waits have no timeout; decisions are exactly `accept | accept_for_session | decline | cancel`; request statuses are exactly `pending | resolved | expired | cancelled`.
- New setting, read in `bt/config.py`: `BT_MCP_TOKEN` (default unset; when unset only per-conversation tokens work). `Config.mcp_token: str | None`; `validate_access()` rejects a value shorter than 32 characters.
- Commit messages: `<type>: <description>`, ending with the `Co-Authored-By` line.

## Review Focus

1. **A client disconnects while a request is pending, and another client answers.** Expected: the tool call continues with that answer; the first client's socket closing does not cancel the request (only the turn ending does). Pinned by `test_decision_from_a_second_socket_releases_the_tool` in Task 4.
2. **The turn ends (interrupt, failure, disconnect of the socket that owns the turn) while a request is pending.** Expected: the row becomes `cancelled`, every client gets `request_resolved`, and the waiting handler returns without running the tool. Pinned by `test_turn_end_cancels_pending_requests` in Task 3.
3. **The server restarts with pending rows.** Expected: they are `expired` on startup and never shown as pending. Pinned by `test_startup_expires_pending_requests` in Task 1.
4. **A stale or wrong token, or a token sent to `/chat/ws` origin rules.** Expected: `/mcp` returns 401 without revealing whether a conversation exists; a per-conversation token stops working when that conversation's session is discarded. Pinned by `test_unknown_and_revoked_tokens_are_rejected` in Task 2.
5. **An outside agent calls a client tool or a conversation-only tool.** Expected: client tools are not listed for the agent token, and a call by name returns an MCP error, not a hang. Pinned by `test_agent_token_sees_no_client_tools` in Task 2.

---

### Task 1: `requests` table and `bt/approvals.py`

**Files:**
- Modify: `server/bt/transcript/store.py` (`SCHEMA`, four methods)
- Create: `server/bt/approvals.py`
- Modify: `server/bt/gateway/gateway.py` (lifespan calls `APPROVALS.expire_pending()` before `yield`)
- Test: `server/tests/test_approvals.py`, `server/tests/test_store.py`

**Interfaces:**
- Produces, in `store.py`: table `requests(id TEXT PRIMARY KEY, conversation_id TEXT REFERENCES sessions(id), provider TEXT NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL, decision TEXT, created_at REAL NOT NULL)`; `conversation_id` is NULL for outside agents. Methods: `add_request(row: RequestRow) -> None`, `set_request(id: str, status: str, decision: str | None) -> bool` (only changes a `pending` row; returns whether it did), `pending_requests() -> list[RequestRow]` (oldest first), `expire_pending() -> int`.
- Produces, in `bt/approvals.py`:
  - `Decision = Literal["accept", "accept_for_session", "decline", "cancel"]`
  - `RequestRow(id, conversation_id: str | None, provider: str, kind: str, summary: str, status: str, decision: str | None, created_at: float)`, frozen, with `wire() -> dict`.
  - `Answer(decision: Decision, feedback: str | None)`, frozen.
  - `class Approvals(store: TranscriptStore)`, module instance `APPROVALS`:
    - `async def ask(self, conversation_id: str | None, provider: str, kind: str, summary: str) -> Answer`. If `(conversation_id, kind)` was accepted for the session, returns `Answer("accept", None)` without a row. Otherwise inserts a `pending` row, calls every listener with `("request", row)`, and awaits a Future. If the awaiting task is cancelled, it settles the row as `cancelled` before re-raising.
    - `def answer(self, request_id: str, decision: Decision, feedback: str | None) -> bool`. Settles a pending row (`status="cancelled"` for `cancel`, else `resolved`), records the decision, resolves the Future, notifies listeners with `("resolved", row)`, and remembers `accept_for_session`. Returns False for unknown or settled ids.
    - `def cancel_for(self, conversation_id: str) -> int`: cancels every pending request of that conversation.
    - `def decline_for(self, conversation_id: str, feedback: str) -> bool`: declines the oldest pending request of that conversation with that feedback.
    - `def forget_session(self, conversation_id: str) -> None`: drops its `accept_for_session` grants.
    - `def pending(self) -> list[RequestRow]`, `def expire_pending(self) -> int`.
    - `def listen(self, fn: Callable[[str, RequestRow], None]) -> Callable[[], None]` (returns an unsubscribe). Listener errors are logged by type and never stop the others.

- [ ] **Step 1: Write the failing tests**

`test_approvals.py` (a temp store, no providers):
- `test_ask_waits_until_answered`: start `ask(...)` as a task; `pending()` has one row; `answer(id, "accept", None)` is True; the task returns `Answer("accept", None)`; the row is `resolved` with decision `accept`.
- `test_decline_carries_feedback`: answer `decline` with `"use the other name"`; the Answer has that feedback.
- `test_cancel_and_cancel_for_settle_as_cancelled`: both leave `status == "cancelled"`; a second `answer` on the same id returns False.
- `test_cancelled_waiter_settles_its_row`: cancel the `ask` task; the row is `cancelled`.
- `test_accept_for_session_skips_the_next_ask`: after `accept_for_session` for kind `memory_write`, a second `ask` with the same conversation and kind returns at once and adds no row; after `forget_session` it waits again. A `None` conversation never gets a session grant.
- `test_listeners_see_request_and_resolved`: a recording listener gets `("request", row)` then `("resolved", row)`.
- `test_startup_expires_pending_requests`: insert a pending row, build a fresh `Approvals` over the same DB, call `expire_pending()`; the row is `expired` and `pending()` is empty.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_approvals.py`
Expected: `ModuleNotFoundError: No module named 'bt.approvals'`.

- [ ] **Step 3: Implement the table, `Approvals` and the startup call**

Ids are `uuid4` strings. Futures live in a dict keyed by request id; store writes go through `asyncio.to_thread` in `ask`, directly in the sync methods (they are quick single-row updates under the store lock).

- [ ] **Step 4: Run all server tests**

Run: `uv run python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/bt/approvals.py server/bt/transcript/store.py server/bt/gateway/gateway.py server/tests/test_approvals.py server/tests/test_store.py
git commit -m "feat: save approval requests in SQLite"
```

### Task 2: Shared tool catalog and the `/mcp` endpoint

**Files:**
- Create: `server/bt/llm/tool_catalog.py`
- Modify: `server/bt/llm/claude_tools.py` (builds from the catalog)
- Modify: `server/bt/tools/registry.py` (`ToolSpec.needs_approval`, `tool(..., needs_approval=False)`)
- Modify: `server/bt/tools/builtin.py` (`memory_write` gets `needs_approval=True`)
- Create: `server/bt/gateway/mcp.py` (tokens, server, ASGI mount)
- Modify: `server/bt/gateway/gateway.py` (mount and run the session manager in the lifespan), `server/bt/config.py` (`mcp_token`), `server/bt/llm/sessions.py` (revoke tokens and `forget_session` on discard and idle close), `server/bt/llm/turns.py` (live-turn registry), `server/pyproject.toml`, `server/uv.lock`, `server/.env.example`
- Test: `server/tests/test_mcp.py`, `server/tests/test_claude.py`, `server/tests/test_config.py`

**Interfaces:**
- Consumes: `APPROVALS`, `Answer` from Task 1; `TurnIO`, `Conversation` from `bt/llm/provider.py`.
- Produces, in `tool_catalog.py`:
  - `CatalogTool(name: str, description: str, input_schema: dict, needs_approval: bool, run: Callable[[dict[str, Any]], Awaitable[str]])`, frozen.
  - `def catalog(ctx: ToolContext | None, client_tools: Sequence[dict], io: Callable[[], TurnIO]) -> list[CatalogTool]`. Registry tools use `input_schema={"type": "object", "properties": spec.properties, "required": list(spec.required)}` and `run_tool`; client tools use `io().call_client` exactly as `claude_tools._client_tool` does today. With `ctx is None`, an empty list.
  - `async def guarded(tool: CatalogTool, args: dict, *, conversation_id: str | None, provider: str) -> str`. If `tool.needs_approval`, calls `APPROVALS.ask(conversation_id, provider, tool.name, summary)` with `summary = f"{tool.name} {json.dumps(args, sort_keys=True)}"[:500]`; on `decline` returns `"The owner declined {name}."` plus `" They said: {feedback}"` when given; on `cancel` returns `"{name} was cancelled."`; otherwise runs the tool.
- `bt_mcp_server(...)` keeps its signature and output; it now wraps `catalog(...)` and calls `tool.run` directly (BT's own chat never asks, per the owner's decision).
- Produces, in `turns.py`: `LIVE: dict[str, tuple[Conversation, TurnIO]]`, set at the start of `answer_turn` (before `acquire`) and removed in its `finally`. `/mcp` uses it to find a conversation's tools and its `call_client`.
- Produces, in `gateway/mcp.py`:
  - `class Tokens`, module instance `TOKENS`: `issue(session_id: str) -> str` (`secrets.token_urlsafe(32)`, one per conversation, reissue returns the same token while live), `revoke(session_id: str) -> None`, `resolve(token: str) -> Caller | None`. `Caller(kind: Literal["conversation", "agent"], session_id: str | None)`. The agent token is compared with `hmac.compare_digest` against `CONFIG.mcp_token`.
  - A low-level `mcp.server.lowlevel.Server("bt", on_list_tools=..., on_call_tool=...)` served by `streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))`. DNS-rebinding checks are off because `OriginMiddleware` already guards the app and the tailnet host name is not loopback. Check every name against `mcp==2.3.0` (`mcp/server/lowlevel/server.py:732`, `streamable_http_manager.py`) before writing.
  - Auth: an ASGI wrapper in front of the MCP app reads `Authorization: Bearer <token>`; no or unknown token → 401 JSON `{"detail": "Unauthorized"}`, before any MCP handling. The resolved `Caller` reaches the handlers through a `contextvars.ContextVar`.
  - Tool list per caller: `conversation` → `catalog(LIVE ctx or default_context(sid, "text"), the conversation's client tools if a turn is live, lambda: LIVE[sid][1])`, run with `tool.run` (no approval); `agent` → registry tools only (`default_context("mcp-agent", "text")`, no client tools), run through `guarded(..., conversation_id=None, provider="mcp")`.
  - Unknown tool name → an MCP error result (`isError: true`) with `"No tool named {name} is available."`.
  - Mounted at `/mcp` in `gateway.py`; the lifespan enters the session manager's `run()` context, since a mounted sub-app's own lifespan does not run.
- `SessionManager` calls `TOKENS.revoke(sid)` and `APPROVALS.forget_session(sid)` whenever it drops a live session (discard, idle close, `close_all`). Import `TOKENS` lazily to avoid a gateway → llm cycle, or move `Tokens` to `bt/llm/tokens.py` if the cycle bites.

- [ ] **Step 1: Write the failing tests**

`test_mcp.py` drives the app with the `mcp` client's streamable-HTTP client over `httpx.ASGITransport` (or, if that client cannot take a custom transport in 2.3.0, raw JSON-RPC POSTs with `Accept: application/json, text/event-stream`):
- `test_requests_without_a_token_get_401`: no header and `Bearer nope` both → 401.
- `test_registry_tools_match_the_openai_rendering`: with the agent token, `tools/list` names equal the `openai_tools()` names, and each `inputSchema` equals that tool's OpenAI `parameters` (the spec's MCP contract test).
- `test_conversation_token_runs_memory_write_without_asking`: issue a token for a new session; `tools/call memory_write` saves the memory; `APPROVALS.pending()` stays empty.
- `test_agent_memory_write_waits_for_approval`: with the agent token, start the call as a task; a pending row appears with `provider == "mcp"`, `conversation_id is None`, `kind == "memory_write"`; answering `accept` lets the call return `Saved as ...`; answering `decline` with feedback returns the decline text and writes nothing.
- `test_client_tool_relays_to_the_live_turn`: put a `Conversation` with client tool `calendar_list` and a `TurnIO` whose fake `call_client` returns `"2 events"` into `LIVE`; a `tools/call calendar_list` with the conversation token returns `"2 events"` and the fake saw the JSON arguments.
- `test_agent_token_sees_no_client_tools`: same `LIVE` entry; the agent token's list has no `calendar_list`, and calling it is an error result.
- `test_unknown_and_revoked_tokens_are_rejected`: after `TOKENS.revoke(sid)` the old token gets 401.

`test_config.py`: `BT_MCP_TOKEN` shorter than 32 characters fails `validate_access()`; unset is fine.

`test_claude.py`: `test_claude_options_isolate_the_session` still passes unchanged (the catalog refactor keeps names and schemas).

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_mcp.py`
Expected: `ModuleNotFoundError: No module named 'bt.gateway.mcp'`.

- [ ] **Step 3: Pin the dependency and implement**

Run `uv add mcp==2.3.0 --python 3.14` from `server/`. Then the catalog, `needs_approval`, `Tokens`, the server, the mount, `LIVE`, and the session-manager hooks. Add `# BT_MCP_TOKEN=  # long-lived token for outside agents (32+ characters)` to `.env.example`.

- [ ] **Step 4: Run all server tests**

Run: `uv run python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/
git commit -m "feat: serve BT's tools over /mcp with bearer tokens"
```

### Task 3: Claude approvals replace `deny_unlisted`, and turns settle their requests

**Files:**
- Modify: `server/bt/llm/claude.py` (`deny_unlisted` → `ask_owner`)
- Modify: `server/bt/llm/turns.py` (`answer_turn` cancels pending requests in `finally`)
- Modify: `server/tests/fakes/claude_replay.py` (a `can_use_tool` replay line)
- Create: `server/tests/fixtures/claude/permission.ndjson` (hand-written from `tool.ndjson`)
- Test: `server/tests/test_claude.py`, `server/tests/test_sessions.py`

**Interfaces:**
- Consumes: `APPROVALS`, `Answer` (Task 1).
- Produces, in `claude.py`: `def ask_owner(conversation_id: str) -> CanUseTool`, a factory returning the `can_use_tool` callback. Names starting with `mcp__bt__` are allowed without a row (defence in depth; they are pre-allowed anyway). Anything else calls `APPROVALS.ask(conversation_id, "claude", tool_name, summary)` with `summary = f"{tool_name} {json.dumps(input, sort_keys=True)}"[:500]` and maps: `accept` / `accept_for_session` → `PermissionResultAllow()`; `decline` → `PermissionResultDeny(message=feedback or "The owner declined.")`; `cancel` → `PermissionResultDeny(message="Cancelled.", interrupt=True)`. `open_session` passes `ask_owner(conv.session_id)`. `deny_unlisted` and `DENIED` are deleted.
- `answer_turn`'s `finally` calls `APPROVALS.cancel_for(session_id)` before `release`.
- Replay: a fixture line `{"replay": "can_use_tool", "tool_name": "Bash", "input": {"command": "ls"}}` becomes a `control_request` with `subtype: "can_use_tool"` (field names from 0.2.190's `query.py` control handling); the transport records the SDK's `control_response` in `permission_results`.

- [ ] **Step 1: Write the failing tests**

- `test_unlisted_tool_waits_for_the_owner`: replay `permission.ndjson` in a task; a pending row appears with `provider == "claude"` and `kind == "Bash"`; answer `decline` with `"no"`; `transport.permission_results[0]` is a deny carrying `"no"`, and the turn completes.
- `test_accepted_permission_is_allowed`: same fixture, answer `accept`; the recorded result is an allow.
- `test_bt_tools_never_create_a_row`: calling the callback directly with `mcp__bt__memory_search` returns allow and `pending()` is empty.
- `test_turn_end_cancels_pending_requests` (`test_sessions.py`, `FakeProvider`): a fake turn that calls `APPROVALS.ask(...)` inside `start_turn` and never ends; cancel the `answer_turn` task; the row is `cancelled` and a recording listener saw `("resolved", row)`.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_claude.py tests/test_sessions.py`
Expected: failures on the missing replay line and on `ask_owner`.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run all server tests**

Run: `uv run python -m pytest -q`
Expected: all pass, and `grep -rn deny_unlisted server/` prints nothing.

- [ ] **Step 5: Commit**

```bash
git add server/
git commit -m "feat: route Claude permission requests through saved approvals"
```

### Task 4: Request frames on `/chat/ws` and the HTTP fallback

**Files:**
- Modify: `server/bt/gateway/chat_ws.py`
- Modify: `server/bt/gateway/gateway.py` (`GET /requests`, `POST /requests/{id}`)
- Test: `server/tests/test_chat_ws.py`, `server/tests/test_gateway.py`

**Interfaces:**
- Consumes: `APPROVALS`, `RequestRow.wire()` (Task 1).
- Frames, server → client:
  - `session` gains `"requests": [row.wire() for row in APPROVALS.pending()]` (all conversations).
  - `{"type": "request", "request": row.wire()}` to every connected socket when a request is created.
  - `{"type": "request_resolved", "id": ..., "status": ..., "decision": ...}` to every connected socket when one settles.
- Frame, client → server: `{"type": "decision", "request_id": str (max 36), "decision": Decision, "feedback": str | None (max 2000)}`. Unknown or settled ids get an `error` frame `"That request was already answered."`.
- Each `_Connection` registers an `APPROVALS.listen(...)` callback on connect and unsubscribes in the socket's `finally`. The callback schedules the send with `asyncio.create_task` (listeners are sync) and ignores send errors. Closing a socket never cancels a request.
- A `message` frame that arrives while the turn is running and its conversation has a pending request: `APPROVALS.decline_for(sid, text)` and no new turn starts (spec: "declined with that text as feedback"). The text is not stored as a separate turn. With no pending request, today's "Wait for the current reply." stays.
- HTTP, for the browser client (which chats over `POST /chat` and has no socket): `GET /requests` → `[row.wire() ...]`; `POST /requests/{id}` with body `{"decision", "feedback"?}` → 204, or 409 `"That request was already answered."`.

- [ ] **Step 1: Write the failing tests**

`test_chat_ws.py`:
- `test_session_frame_lists_pending_requests`.
- `test_request_frames_reach_every_socket`: two sockets on different conversations; an `ask` from a third conversation reaches both as `request`; answering from one makes both get `request_resolved`.
- `test_decision_from_a_second_socket_releases_the_tool`: socket A runs a turn whose fake provider calls `APPROVALS.ask`; socket B sends `decision accept`; A's turn completes. Then repeat with A closed before B answers: the request is still pending until B answers (then the turn is gone, so it was cancelled by A's turn ending; assert the row is `cancelled` and B got `request_resolved`).
- `test_message_during_a_pending_request_declines_it`: the waiting `ask` returns `Answer("decline", "<the text>")` and no second turn starts.
- `test_decision_for_an_unknown_id_is_an_error`.

`test_gateway.py`: `GET /requests` lists a pending row; `POST /requests/{id}` resolves it (204) and a second post gets 409.

- [ ] **Step 2: Run and watch them fail**

Run: `uv run python -m pytest -q tests/test_chat_ws.py tests/test_gateway.py`
Expected: missing `requests` in the session frame, unrecognized `decision` frame.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run all server tests**

Run: `uv run python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/bt/gateway server/tests
git commit -m "feat: send approval requests to every client and accept decisions"
```

### Task 5: Approval card in the Mac app

**Files:**
- Modify: `apple/BTKit/Sources/BTKit/Chat/ChatWire.swift` (frames), `apple/BTKit/Sources/BTKit/Chat/ChatModel.swift` (state and actions), `apple/BTKit/Sources/BTKit/Screens/BT/BTLive.swift` (card), `apple/BTKit/Sources/BTKit/Screens/BT/BTConversation.swift` (shows the cards)
- Test: `apple/BTKit/Tests/BTKitTests/ChatWireTests.swift`, `ChatModelTests.swift`

**Interfaces:**
- Consumes: the frames from Task 4.
- Produces:
  - `public struct ServerRequest: Identifiable, Equatable, Decodable, Sendable { id, conversationID: String?, provider, kind, summary: String, createdAt: Double }`.
  - `ServerFrame` gains `.session(id:requests:)` (requests default to `[]` when absent), `.request(ServerRequest)`, `.requestResolved(id: String)`.
  - `ClientFrame.decision(requestID: String, decision: String, feedback: String?)` encoding `{"type": "decision", "request_id", "decision", "feedback"?}`.
  - `ChatModel.serverRequests: [ServerRequest]` (oldest first; replaced on `session`, appended on `request`, removed on `requestResolved`), and `func answer(_ id: String, _ decision: String) async` which sends the frame on the open socket and removes the card optimistically.
  - `BTRequestCard(request:chat:)` in the same `PaperCard` style as `BTApprovalCard`: label `"\(providerName(request.provider)) asks to run \(request.kind)"` (`providerName` for `"mcp"` is `"An agent"`), the summary in mono, buttons Allow (`accept`), Allow for this chat (`accept_for_session`, hidden when `conversationID == nil`) and Deny (`decline`). It shows above `BTApprovalCard`s in the BT pane whatever thread is selected.
- The existing client-tool `ToolApproval` flow is unchanged.

- [ ] **Step 1: Write the failing tests**

- `ChatWireTests`: decode `session` with and without `requests`; decode `request` and `request_resolved`; encode `.decision` with and without feedback (no `feedback` key when nil).
- `ChatModelTests`: with the existing fake socket, a `request` frame adds a card; `answer(id, "accept")` sends the decision frame and removes it; a `request_resolved` from another client removes it; a new `session` frame replaces the list.

- [ ] **Step 2: Run and watch them fail**

Run: `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build --filter "ChatWireTests|ChatModelTests"`
Expected: compile errors for the missing cases.

- [ ] **Step 3: Implement the wire cases, model state and card**

- [ ] **Step 4: Run the Swift tests**

Run: `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build`
Expected: all pass. Check the card in the running app, not with `ImageRenderer` (AGENTS.md).

- [ ] **Step 5: Commit**

```bash
git add apple/BTKit
git commit -m "feat: answer BT approval requests from the Mac app"
```

### Task 6: Browser approval row, end-to-end check and docs

**Files:**
- Create: `server/bt/client/requests.mjs` (pure helpers), `server/tests/requests.test.mjs`
- Modify: `server/bt/client/app.mjs`, `server/bt/client/index.html`, `server/bt/client/style.css`
- Modify: `README.md`, `AGENTS.md`, `docs/DEVELOPMENT.md`, `docs/DEPLOYMENT.md` (the `/mcp` and `BT_MCP_TOKEN` parts only)

**Interfaces:**
- Consumes: `GET /requests`, `POST /requests/{id}` (Task 4).
- Produces, in `requests.mjs`: `requestLabel(request) -> string` (same wording as the Mac card) and `mergeRequests(current, fetched) -> array` (fetched list wins, order by `created_at`). `app.mjs` polls `GET /requests` every 5 s while the page is visible and while a `POST /chat` is in flight every 1 s, renders one row per request with Allow / Deny buttons, and posts the decision.

- [ ] **Step 1: Write `requests.test.mjs`, watch it fail, implement, watch it pass**

Run: `node --test server/tests/*.test.mjs`
Expected: first a missing-module failure, then all pass.

- [ ] **Step 2: End-to-end check on the Mac**

Start the server with `BT_MCP_TOKEN` set (generate with `python -c "import secrets;print(secrets.token_urlsafe(32))"`, keep it out of git). Then:
1. `curl -s -X POST localhost:8081/mcp` without a token → 401.
2. Add BT as an HTTP MCP server to a Claude Code session on the Mac with that token, and ask it to save a test memory: a card appears in the Mac app and in the browser; Deny from the browser → the agent sees the decline and the Mac card disappears.
3. Repeat and Allow from the Mac → the memory file exists. Delete the test memory afterwards.
4. Typed chat in the Mac app still answers, calendar client tools still run, and `memory_write` from BT chat does not ask.
5. Restart the server with a request pending → it does not come back as pending.

Write down anything that failed and fix it before step 3.

- [ ] **Step 3: Update the docs**

Run the `humanizer:humanizer` skill on the new text. README: `/mcp`, the two token kinds, and how to add BT to an outside agent. AGENTS.md: add `bt/approvals.py`, `bt/gateway/mcp.py` and `bt/llm/tool_catalog.py` to the module table; add a learned item: "`/mcp` is a mounted Starlette app; its session manager runs from BT's lifespan, because mounted sub-apps' lifespans never run." DEPLOYMENT.md: `BT_MCP_TOKEN` lives in `/etc/bt-assistant/bt.env`.

- [ ] **Step 4: Run every suite**

Run: `uv run python -m pytest -q` from `server/`, `node --test server/tests/*.test.mjs`, and the Swift tests.
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add server/bt/client server/tests/requests.test.mjs README.md AGENTS.md docs/DEVELOPMENT.md docs/DEPLOYMENT.md
git commit -m "feat: answer approvals from the browser client and document /mcp"
```

## Not in this plan

- `CodexProvider` and its approval sources (phase 4). Phase 4 calls `TOKENS.issue(sid)` for `thread/start` and maps Codex's request methods onto `APPROVALS.ask`.
- Provider switching and `bt_conversation_read` (phase 5).
- Approvals on the Ollama and voice paths: they call `run_tool` directly and stay as they are.
- Pairing tokens, numbered events for reconnect replay, and the 20-second heartbeat (spec "Left to the builder", later).
- Project triage tools; they only need `needs_approval=True` on their `@tool` declarations.
