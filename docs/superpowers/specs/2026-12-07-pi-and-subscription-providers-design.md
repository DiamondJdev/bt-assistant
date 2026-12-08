# BT on a Raspberry Pi with subscription providers: design

Date: 2026-12-07. Status: approved, ready for Phase 1. Revised the same day after reviewing T3 Code (see References).

## Why

BT runs on the NixOS desktop and answers through the OpenAI API, with Ollama as a local fallback. The owner wants BT off the desktop and onto his Raspberry Pi cluster. He also wants it to run on the Claude and ChatGPT subscriptions he already pays for. He has no API keys. A Pi can't run a useful local model, so BT stops being "a model plus fallbacks" and becomes an orchestrator around two official agent runtimes: the Claude Agent SDK and the Codex app-server.

This spec comes before [project triage](2026-12-07-project-triage-design.md), which depends on the MCP tool server and approval flow described here.

## Success for version 1

1. BT runs on one cluster node as a NixOS service, starts at boot, restarts after a crash, and redeploys from `main` the way `bt-deploy` does today.
2. Typed chat from the Mac app and the browser client works end to end through either subscription, with streaming text and BT's server tools (memory, skills).
3. The owner can switch between Claude and Codex in the middle of a conversation, and the new provider knows what was said.
4. Mac client tools (calendar, Pomodoro) still work, and approvals can be answered from any connected client.
5. The clients show each provider's status (signed in, limited until a given time, unavailable) before the owner sends a message.
6. No API key of any kind is required.

## Non-goals

- Running a local model on the Pi. Ollama code can stay behind a flag but isn't part of the Pi deployment.
- Server-side voice on the Pi. The iOS design already moves speech to the phone, which sends text over `/chat/ws`.
- Multi-user support, or several accounts for one provider.
- Any custom client for the model APIs that uses subscription credentials. See Policy constraints.
- T3 Code's heavier machinery: a full event-sourced store with projections and an outbox, thread fork and rollback, steering a running turn, subagents, and capability flags for many providers.

## Policy constraints (read before building)

- **Claude:** use only the official Claude Agent SDK (which runs the `claude` CLI), signed in to the owner's own plan. Never read, copy or extract credentials, and never call the Messages API with them. Anthropic forbids third-party apps from offering Claude.ai login or routing requests through consumer-plan credentials. BT is a personal tool running Anthropic's own runtime, and it must stay that way. Programmatic usage is metered against the plan; check the current terms on support.claude.com before launch, since they changed several times in 2026.
- **Codex:** use `codex app-server`, signed in with ChatGPT. OpenAI recommends API keys for programmatic workflows, so treat ChatGPT sign-in as personal use and expect rate limits.
- BT never opens `~/.claude/` or `~/.codex/auth.json`. The CLIs own their credentials. Sign-in and status go through the CLIs' own commands and RPCs (see Auth).
- `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` must be **unset** in the service environment, so neither runtime silently switches to API billing. `/ready` fails if either is set.

## Owner decisions (2026-12-07)

- **Host: the owner's Pi cluster.** BT is one process with a SQLite database and needs the vault folder on local disk, so it runs pinned to **one node**. That node also runs Syncthing (see the triage spec) and keeps BT's state on its SSD or HDD, not the SD card. The builder confirms which node, and how much RAM it has, before Phase 1.
- **OS: NixOS on the cluster.** Port the existing host modules (`services.bt-assistant`, `services.bt-deploy`) to aarch64 and the cluster's NixOS config. Expect Pi 5 board-support work.
- **Providers are used interchangeably.** No automatic routing by task. The owner picks Claude or Codex per conversation and can switch at any point; BT hands over the context (see Switching providers).
- **No API keys.** The only fallback is the other subscription. If both are limited or signed out, BT says so and stops.

## Architecture

### Provider interface

`bt/llm/router.py::respond` currently calls OpenAI or Ollama and runs the tool loop itself. Both runtimes run their own tool loops, so BT instead drives them through one small interface. Following T3 Code, commands return nothing: everything a provider produces arrives as events.

```python
class Provider(Protocol):
    key: str  # "claude" | "codex"
    async def open_session(self, conv: Conversation, resume_ref: str | None) -> Session: ...
    async def status(self) -> ProviderStatus: ...   # passive; never starts a real session

class Session(Protocol):
    events: AsyncIterator[ProviderEvent]
    native_ref: str | None                           # Claude session_id / Codex thread id
    async def start_turn(self, text: str, context: str | None) -> None: ...
    async def interrupt(self) -> None: ...
    async def respond(self, request_id: str, decision: Decision, feedback: str | None = None) -> None: ...
    async def close(self) -> None: ...
```

`ProviderEvent` is a small normalized set:

| Event | Meaning |
| --- | --- |
| `text_delta(item_id, offset, chunk)` | Streaming reply text. `offset` lets clients drop duplicate chunks after a reconnect. |
| `item(item)` | A finished item: assistant message, tool call with result, or error notice. |
| `request(request)` | The runtime wants an approval or an answer (see Approvals). |
| `turn_end(status, failure?)` | `completed`, `interrupted` or `failed`. `failure` is typed (below). |

Failures are typed so BT can act on them: `Failure{kind: "usage_limit" | "auth" | "crashed" | "other", message, retryable, reset_at}`.

A single consumer per conversation reads `events`, writes items to the SQLite transcript, and forwards frames to the connected clients. `chat_ws.py` maps these onto the frames it already sends.

### ClaudeProvider

Use the Python `claude-agent-sdk` package.

- **One live session per conversation.** The SDK's prompt is an async iterable; feed it from an `asyncio.Queue` so each new message is pushed into the running session instead of starting a process.
- **Options:** `include_partial_messages=True` (stream `text_delta` and ignore thinking deltas), `permission_mode="default"`, a `can_use_tool` callback (see Approvals), and `mcp_servers={"bt": <in-process SDK MCP server built from the registry>}`.
- **Tool restriction:** no built-in Claude Code tools (shell, edit, web). Allow only `mcp__bt__*`.
- **System prompt:** a plain string containing `SOUL.md` as rendered today, not the Claude Code preset, because BT is not a coding agent. Keep it stable: per-turn facts (time, recalled memories) stay on the latest user message through `turn_note`, as `AGENTS.md` requires.
- **Resume:** store the `session_id` from the init or result message as the conversation's `native_ref`, and pass `resume=` on the next open.
- **Usage limits:** a result with a 429 status, or a `rate_limit_event` whose status is `rejected`, becomes `Failure{kind: "usage_limit", reset_at: resetsAt}`.

### CodexProvider

Use **`codex app-server`** (JSON-RPC 2.0, newline-delimited, over stdio). Do not use `codex exec`, which starts a process per turn.

- **One process for all conversations.** Spawn it once with `app-server -c thread_unload_delay_secs=0`. Write requests to stdin, read responses and notifications from stdout with an asyncio reader, and keep the last part of stderr for crash messages.
- **Handshake:** `initialize {clientInfo, capabilities}`, then the `initialized` notification, then `account/read`.
- **Conversations:** `thread/start {cwd, model, config}` returns the thread id, which becomes `native_ref`. After a restart, `thread/resume {threadId}`. On an "archived" error, call `thread/unarchive` and retry.
- **Turns:** `turn/start {threadId, input, model, approvalPolicy, sandboxPolicy, additionalContext}`; `turn/interrupt` to stop.
- **Notifications to handle:** `item/agentMessage/delta` (text), `item/started` and `item/completed` (items), `turn/completed`, `error`, and `account/rateLimits/updated`. Ignore the rest.
- **BT's tools:** add them per conversation in the `thread/start` config as `mcp_servers.bt = {url: "http://127.0.0.1:8080/mcp", http_headers: {Authorization: "Bearer <per-conversation token>"}}`.
- **Persona:** BT's `SOUL.md` and per-turn notes go in `additionalContext` entries. Each must stay under about 4 KB because Codex truncates longer ones, so keep `SOUL.md` compact.
- **Tool restriction:** `sandboxPolicy` read-only and `approvalPolicy` "untrusted", so any shell or file action Codex attempts comes to BT as an approval request, which BT declines unless the owner approves.
- **Usage limits:** the error codes `usageLimitExceeded` and `rateLimitExceeded` (and 429 failures) become `Failure{kind: "usage_limit"}`, with `reset_at` from `account/rateLimits/read`.
- **Health:** if a request gets no response within its timeout, kill the process and start a new one on the next turn. Resuming by thread id recovers the conversation.

The builder checks parameter names against the app-server version installed on the node. T3 Code's generated schema (`packages/effect-codex-app-server/src/_generated/`) is a good reference.

### Switching providers

The owner can switch providers in the middle of a conversation. BT's transcript is the source of truth; provider sessions are caches.

- Each conversation stores, per provider, the `native_ref` and the id of the last transcript item that provider has seen.
- On a switch, BT sends the new provider **only what it hasn't seen** (or, the first time, the recent history), rendered from BT's transcript and placed before the owner's new message. Cap it at about 16k tokens, estimated as bytes ÷ 4. Tool outputs are cut to 2,000 characters.
- If older items had to be left out, the handoff says so and points to a `bt_conversation_read` tool that fetches more on request.
- After a successful turn, update that provider's "last seen" marker so switching back and forth only ever sends the difference.
- Switching is per conversation: the `/chat/ws` `message` frame gains an optional `provider` field, and the client's switch defaults to the conversation's last provider. "Ask Codex …" / "ask Claude …" switches for one turn.

**Fallback:** if the selected provider fails *before any output reaches the client*, BT switches to the other one using the same handoff and tells the owner. After output has started, it shows the error instead.

### Tool layer: the registry becomes an MCP server

- **In-process for Claude:** build an SDK MCP server from the registry at startup.
- **HTTP for Codex and outside agents:** mount a streamable-HTTP MCP endpoint at `/mcp` on the existing FastAPI app. Codex reaches it on loopback with a per-conversation token, which also tells BT which conversation a tool call belongs to. Outside agents (Claude Code or Codex on the Mac) reach it over the tailnet with a long-lived bearer token from `/etc/bt-assistant/bt.env`; tailnet access alone does not allow writes.
- **Client tools stay on the client.** When a session has sent `hello.tools`, those tools are added to that conversation's tool list. Their handler forwards a `tool_call` over `/chat/ws` and waits for `tool_result` within the existing `CLIENT_TOOL_TIMEOUT_SECS`.
- `ToolSpec` keeps one declaration site and gains a `needs_approval` flag for server-side write tools (memory writes, and the project writes from the triage spec).

### Approvals

Approvals become saved rows rather than in-flight messages, so they survive a dropped connection and can be answered from any device.

- **Table:** `requests(id, conversation_id, provider, kind, summary, status, decision, created_at)`, with `status` one of `pending`, `resolved`, `expired` or `cancelled`.
- **Sources:**
  - Claude's `can_use_tool` callback, for any tool not pre-allowed.
  - Codex's `item/commandExecution/requestApproval`, `item/fileChange/requestApproval` and `item/tool/requestUserInput` requests.
  - BT's own `needs_approval` tools.
- **Waiting:** the provider task waits on an `asyncio.Future` raced against turn cancellation, with **no timeout**. The row goes out to every connected client as a `request` frame, and also appears in the conversation snapshot for a client that connects later.
- **Answering:** the client sends `{request_id, decision: accept | accept_for_session | decline | cancel, feedback?}`. BT answers the provider in its own format: for Claude, `{behavior: "allow" | "deny", message}`; for Codex, `{decision}`.
- **Every way a turn can end settles pending requests:** completion, interrupt, error and process exit all cancel them. If the owner types a new message while an approval is pending, it is declined with that text as feedback.
- The 120-second client-tool timeout stays for calendar and Pomodoro calls only.

### Provider status

Each provider reports a status, checked every 5 minutes and after any failure. A check is passive and never opens a real session.

- **Claude:** `claude --version` and `claude auth status --json`.
- **Codex:** `codex --version`, and `account/read` on the running app-server (signed in, plan type).
- **Usage:** the last known reset time from a `usage_limit` failure or Codex's `account/rateLimits`.
- **Shape:** `{key, installed, version, signed_in, account_label, status: ready | limited | error, reset_at?, message?}`.
- It is sent to clients in `hello` and whenever it changes, so the provider switch can show "Codex: limited until 4:10 PM" and grey out an unavailable provider. `/ready` includes it.

### Auth

- **Codex:** sign in from the client. BT calls `account/login/start {type: "chatgptDeviceCode"}`, shows the code and link in the Mac app, and waits for `account/login/completed`.
- **Claude:** sign in once over SSH with `claude auth login` (or `claude setup-token` for a headless token), as the service user. A sign-in flow in the client is a later improvement.
- Credentials live in the service's state directory under the CLIs' control, mode 0600, outside git, logs and diagnostics.

### Restarts and idle sessions

- **On startup:** mark half-finished turns `interrupted` ("BT restarted"), mark pending requests `expired`, and start no provider processes. The next message reopens a session by `native_ref`.
- **Idle:** close a Claude session after 2 minutes without activity. The Codex app-server stays up and unloads idle threads itself.
- Telemetry records provider, duration and usage counts, never message text or tool arguments (the existing diagnostics rule).

### Deployment

- aarch64: `uv sync --python 3.14`, the Codex CLI arm64 Linux binary, and the Claude Code CLI that the Agent SDK runs. Pin both CLI versions in the Nix module so an upgrade is a deliberate change.
- Port `bt-deploy` (fetch `main`, run tests, switch, roll back if `/ready` fails within 180 s) to the cluster's NixOS config.
- Daily SQLite backups go to the NAS.
- Tailscale Serve stays the only way in. Keep `BT_HOST` on loopback.

## Order of work

1. **Cluster node bring-up.** No model can answer yet, so this proves the host: the NixOS modules on the chosen node, the service starting with a stub provider, `/health` and the client loading over Tailscale Serve, auto-deploy and rollback, and NAS backups. Sign in to `claude` and `codex` on the node.
2. **Provider interface, ClaudeProvider and status checks.** Text chat with server tools through the in-process SDK MCP server. Remove the OpenAI/Ollama tool loop from `respond`, or put it behind a flag.
3. **MCP endpoint, client-tool relay and approvals table.**
4. **CodexProvider on app-server**, including device-code sign-in from the client.
5. **Switching providers:** the handoff, the provider switch in the clients, overrides for one turn, and fallback before output.
6. **Cleanup.** Update `README.md`, `AGENTS.md`, `docs/DEPLOYMENT.md` and `.env.example`; remove API-key validation from `config.py`.

## Tests

- **Fake CLIs:** small `claude` and `codex` stub executables for status-check and sign-in tests.
- **Replays:** record the real JSON output of both runtimes once (Claude's stream, Codex's JSON-RPC), save it as NDJSON fixtures, and replay it into the providers. Cover streaming, a tool call, an approval, a usage limit, and a crash in the middle of a turn.
- A `FakeProvider` that emits scripted events, so `chat_ws`, handoff and fallback tests need neither runtime.
- **Handoff:** after A → B → A, provider A receives only the items it hasn't seen.
- **Approvals:** a decision from a second client; turn interrupted while a request is pending; restart marks requests expired.
- **MCP contract:** every registry tool through `/mcp` matches the old OpenAI JSON rendering.
- A smoke script (not in CI) that sends one real message through each provider on the node.

## Risks

- **Subscription terms change.** There's no API key to fall back on. Keeping providers behind one interface means adding a provider later is a contained change.
- **CLI protocol drift.** The app-server protocol and SDK messages change between versions. Pinned versions plus replay fixtures catch breakage before deploy.
- **Rate limits.** Claude Code and Codex on the Mac use up the same plans as BT. The status shown in the clients makes this visible.
- **Single node.** If BT's node goes down, BT is down. NAS backups make moving to another node a restore, not a rebuild.

## References (T3 Code, MIT)

[T3 Code](https://github.com/pingdotgg/t3code) solves the same problem for coding agents. The code may be borrowed under the MIT license; the T3 name and branding may not. Files worth reading:

- `packages/effect-codex-app-server/src/client.ts` and `src/_generated/`: the app-server JSON-RPC client and schema.
- `apps/server/src/orchestration-v2/Adapters/CodexAdapterV2.ts`: thread start and resume, approvals, usage-limit errors.
- `apps/server/src/orchestration-v2/Adapters/ClaudeAdapterV2.ts`: the queued-prompt session, `canUseTool`, streaming events.
- `apps/server/src/provider/ClaudeAuth.ts`, `CodexCliAuth.ts`, `CodexProvider.ts`: sign-in and status checks.
- `apps/server/src/orchestration-v2/ContextHandoffService.ts` and `packages/provider-core/src/server/handoffBudget.ts`: the handoff when switching providers.
- `apps/server/src/orchestration-v2/ProviderRuntimeRecoveryService.ts` and `ProviderSessionManager.ts`: startup cleanup and idle sessions.
- `packages/provider-testing/`: fake CLIs and replay fixtures.
- `docs/internals/03_providers.md`: the rules for approvals.

## Left to the builder

- Exact SDK option and app-server parameter names for the pinned versions.
- Whether `/mcp` uses the official `mcp` Python package or a FastAPI-native implementation.
- Later, from T3's client protocol: numbered events so a reconnecting client replays what it missed, a heartbeat every 20 seconds, and pairing tokens instead of a static MCP token.
