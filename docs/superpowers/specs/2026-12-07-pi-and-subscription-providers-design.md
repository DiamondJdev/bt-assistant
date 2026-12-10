# BT on a Raspberry Pi with subscription providers: design

Date: 2026-12-07. Status: phases 2 to 6 done; phase 1 (the Pi) is next. Revised the same day after reviewing T3 Code (see References). Revised 2026-12-10: BT is hosted on the owner's Firefly cluster as a container, so Deployment and phase 1 were rewritten.

## Why

BT runs on the NixOS desktop and answers through the OpenAI API, with Ollama as a local fallback. The owner wants BT off the desktop and onto his Raspberry Pi cluster. He also wants it to run on the Claude and ChatGPT subscriptions he already pays for. He has no API keys. A Pi can't run a useful local model, so BT stops being "a model plus fallbacks" and becomes an orchestrator around two official agent runtimes: the Claude Agent SDK and the Codex app-server.

This spec comes before [project triage](2026-12-07-project-triage-design.md), which depends on the MCP tool server and approval flow described here.

## Success for version 1

1. BT runs as one pod on `firefly-pi`, starts at boot, restarts after a crash, keeps its state on the Pi's hard drive, and redeploys with one approved command.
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

- **Host: `firefly-pi` in the owner's Firefly cluster.** Firefly (`~/Documents/firefly`) is the owner's k3s platform on Pi 5s. Its `docs/hosting-an-app.md` is the how-to for putting an app there, and its `docs/architecture.md` is the target design. BT is one process with a SQLite database and needs the vault folder on local disk, so it runs as one pod pinned to `firefly-pi` (Pi #1, 8GB), the node that holds Firefly's stateful services. Revised 2026-12-10, replacing "pick a node".
- **Storage: HDD 1 on `firefly-pi`.** The owner is adding the drive. BT's state goes on a volume there, never on the SD card. Revised 2026-12-10.
- **Packaging: a container, not a NixOS module.** Firefly owns the node's NixOS config. BT ships an arm64 image and a k8s manifest, deployed with Firefly's `deploy/ship.sh`. The NixOS desktop's `services.bt-assistant` and `services.bt-deploy` are not ported. Revised 2026-12-10, replacing "port the host modules to aarch64".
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

Rewritten 2026-12-10 for Firefly. It assumes HDD 1 is mounted on `firefly-pi` and that k3s's local-path provisioner puts volumes on it, as Firefly's architecture plans.

**Image.** A `server/Dockerfile` builds an arm64 image: Python 3.14 with `uv sync --frozen --no-dev --python 3.14`, the Claude Code CLI that the Agent SDK runs, and the Codex CLI's arm64 Linux binary. Pin both CLI versions in the Dockerfile, so an upgrade is a deliberate change. The voice packages are hard dependencies today. If they make the image too large or have no arm64 wheels, move them to an optional group, since the Pi runs no voice.

**Manifest.** `deploy/firefly.yaml` in this repo, following Firefly's `docs/hosting-an-app.md` with these differences:

- `nodeSelector: role: control`, `replicas: 1` and `strategy: Recreate`. SQLite has one writer, so two BT pods must never overlap.
- `hostNetwork: true` with `BT_HOST=127.0.0.1`, and no Service or Ingress. Every Ingress on `*.diamondjdev.me` is public through the Cloudflare Tunnel, and BT has no login. Binding to the node's loopback keeps BT reachable only through Tailscale Serve, as on the desktop today.
- One PersistentVolumeClaim, `bt-data` (local-path, on HDD 1), mounted at `/data`: `BT_DB_PATH=/data/bt.sqlite3` (so `claude-home/` and `codex-home/` sit beside it), `BT_MEMORY_DIR=/data/memories`, and `HOME=/data/home`. The Claude CLI keeps its sign-in under `HOME`, so `HOME` has to be on the volume. BT itself still never opens it.
- A readiness probe on `/ready` and a liveness probe on `/health`.
- Memory: start at a 1Gi request and a 2Gi limit (Firefly's "large" tier), then set both from what the pod actually uses. `firefly-pi` has about 4.5GB for all workloads.
- Settings come from a ConfigMap. `BT_MCP_TOKEN` comes from a Secret named `bt-env`, created by hand on the node with `kubectl create secret`, because Firefly has no secrets tooling yet. Neither the token nor the Secret goes in git.

**Access.** Tailscale Serve on the `firefly-pi` host forwards HTTPS to `127.0.0.1:<BT_PORT>`. Use a port other than 443 (for example `--https=8443`), because k3s's ServiceLB holds 80 and 443 on the node for Traefik. Serve runs on the host, so the command goes in Firefly's NixOS config as a small systemd unit. That is a Firefly change and needs the owner's approval.

**Deploys.** From this repo's root, with the owner's approval for each run:

```sh
/path/to/firefly/deploy/ship.sh bt server deploy/firefly.yaml
ssh firefly-pi sudo k3s kubectl rollout restart deploy/bt
```

`ship.sh` tags images with Firefly's commit, so the restart is needed whenever Firefly hasn't changed. Auto-deploy from `main` and automatic rollback wait for Firefly's git-push flow. Until then, roll back with `kubectl rollout undo deploy/bt`. Run the test suite before shipping; `ship.sh` doesn't.

**Sign-in.** Codex signs in from the Mac app, as it does now. Claude signs in once with `kubectl exec -it deploy/bt -- claude auth login` (or `claude setup-token`). Never copy credentials from the Mac or the desktop.

**Backups.** A nightly CronJob, pinned to `firefly-pi` and mounting `bt-data`, writes a consistent copy with SQLite's backup API to `/data/backups/` and keeps 7 days. Copying the live database file is not safe. Firefly's planned restic job snapshots every volume to HDD 2, which then picks these copies up. Until that job exists, the copies sit on HDD 1 only, so phase 1 lists HDD 2 backups as a Firefly dependency.

**Moving from the desktop.** The Pi becomes the only BT server: two servers would split the transcripts. Copy the database with SQLite's backup API, and the memories folder, into `bt-data`; sign both CLIs in fresh on the Pi; point the Mac app and the browser at the new Serve address; then stop the desktop service. Server voice and Ollama go with the desktop. Voice returns through on-device speech in the iPhone app.

## Order of work

1. **Firefly bring-up** (done last, after phases 2 to 6, and rewritten 2026-12-10). In order:
   1. Check that the pinned `claude` and `codex` binaries start on `firefly-pi` (16K pages) before building anything else. If one crashes, stop and bring it to the owner.
   2. The image, `deploy/firefly.yaml`, the `bt-data` volume on HDD 1, and the `bt-env` Secret.
   3. Tailscale Serve on the host (a Firefly change).
   4. Sign in to both CLIs on the pod, then run the smoke script through each provider.
   5. The nightly backup CronJob, and a restore test from one of its copies.
   6. Move the desktop's data over and stop the desktop service.
   7. Update `docs/DEPLOYMENT.md` for Firefly.

   Gate: chat from the Mac and the browser over the new address, and `/health` and `/ready` both pass after a reboot of `firefly-pi`. From a device on the home Wi-Fi but off the tailnet, BT must not answer, and neither may any `*.diamondjdev.me` hostname. Needs from Firefly: HDD 1 mounted, with local-path volumes on it; then HDD 2 backups.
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
- **Single node.** If `firefly-pi` or HDD 1 goes down, BT is down. Backups on HDD 2 make a rebuild a restore. Both drives are in the same house, so there is no offsite copy.
- **16K pages.** The Pi 5 kernel uses 16K memory pages, and some arm64 binaries built with jemalloc for 4K pages crash at start. Either CLI could. Phase 1 checks both before anything else.
- **Firefly is still being built.** BT depends on parts of it that are planned, not running: HDD storage, nightly backups to HDD 2, secrets tooling and a registry. Phase 1 lists what it needs from Firefly and works around what's missing.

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
