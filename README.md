# BT

BT is a voice-native personal assistant with a personality inspired by BT-7274 from *Titanfall 2*. Text chat answers through your Claude subscription, by running the official `claude` CLI through the Claude Agent SDK, or through your ChatGPT plan, by running `codex app-server`. No API key is involved. Each conversation can use either one. Set `BT_LOCAL=1` to answer through Ollama instead, which voice needs. Transcripts are kept in SQLite.

This repository is a monorepo. `server/` holds the FastAPI server with text chat, an optional voice pipeline, and a browser client for foreground use on macOS and iOS. `apple/` holds the native macOS app and shared Swift package. `editors/vscode/` is the VS Code extension for the Coding module. Remaining work is in [the roadmap](docs/ROADMAP.md). See [the design document](docs/DESIGN.md) for the architecture, routing policy, and future direction.

## Architecture

```mermaid
flowchart LR
    Client[Client device]
    BT[BT Server]
    STT["Speech-to-text"]
    RequestTranscript[("Transcript<br/>Request + history")]
    Claude["Claude (default)"]
    Codex["Codex (per conversation)"]
    Ollama["Ollama (BT_LOCAL=1)"]
    ResponseTranscript[("Transcript<br/>Stored response")]
    TTS[Text-to-speech]

    Client --> BT --> STT --> RequestTranscript
    RequestTranscript --> Claude
    RequestTranscript --> Codex
    RequestTranscript -.-> Ollama
    Claude --> ResponseTranscript
    Codex --> ResponseTranscript
    Ollama --> ResponseTranscript
    ResponseTranscript --> TTS --> Client
```

## Current status

The text conversational core is ready for development use. The voice pipeline is available behind an opt-in setting.

- [x] Chat through your Claude subscription by default or your ChatGPT plan through Codex, or locally through Ollama with `BT_LOCAL=1`
- [x] A per-conversation provider switch, one-turn "ask Codex" / "ask Claude" overrides, and fallback to the other subscription before any output
- [x] Resumable Claude sessions and Codex threads that survive a server restart
- [x] SQLite-backed session transcripts
- [x] Optional speech-to-text and text-to-speech pipeline
- [x] Developer dashboard for live transcripts
- [x] Browser client with typed chat, push-to-talk, saved sessions and reconnect
- [x] Open HTTP and WebSocket access inside the tailnet, with a same-origin check
- [x] Deployment on a Raspberry Pi (`firefly-pi`) behind Tailscale Serve, with nightly transcript backups
- [x] Obsidian vault sync between the Mac and the Pi through Syncthing (BT doesn't read the vault yet)
- [x] Native macOS app with Today, Focus, Code, Calendar and BT screens, and Codex sign-in (`apple/`)
- [ ] Native voice, and live data for the screens that still show samples (see `docs/PLACEHOLDERS.md`)
- [ ] Native iOS app with equal capabilities to macOS client.
- [ ] External integrations

## Requirements

- Python 3.11 to 3.14 (`ctranslate2` has no 3.15 wheels yet; use `uv sync --python 3.14` if uv picks a newer one)
- [uv](https://docs.astral.sh/uv/)
- The [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) (`claude`) signed in to a Claude subscription. No API key is needed.
- For Codex: the Codex CLI at the pinned version, 0.175.0 (`npm install -g @openai/codex@0.175.0`), signed in to a ChatGPT plan through BT (see below)
- For `BT_LOCAL=1` and voice: [Ollama](https://ollama.com/) running locally and a chat model that matches `BT_OLLAMA_MODEL`

Voice mode also needs FFmpeg, PortAudio, and Piper. The Nix development shell provides these dependencies.

## Quick start

Run every command in this section and the next from `server/`.

### NixOS / Nix

Enter the development shell and install the Python dependencies:

```sh
nix develop ./nix
uv sync
```

Sign in to Claude once, as the user that runs BT:

```sh
claude auth login
```

Codex signs in through BT. BT keeps Codex's state in `codex-home` next to its database, so your own `~/.codex` login is never used. Once BT is running, open the Codex section of the Mac app's settings; it shows a code and a link to enter it on.

For `BT_LOCAL=1`, ensure the Ollama service is running, then pull a model. For example:

```sh
ollama pull qwen2.5:14b
```

Create your local configuration:

```sh
cp .env.example .env
```

For Claude, `.env` needs nothing. To use Ollama instead, set `BT_LOCAL=1` and name the model you pulled:

```dotenv
BT_LOCAL=1
BT_OLLAMA_MODEL=qwen2.5:14b
```

Start BT:

```sh
uv run bt
```

### Other systems

Install the system dependencies required by the features you intend to use, then install the project dependencies:

```sh
uv sync
```

Copy the configuration and fill it in as above. For Ollama mode, also install and start Ollama and pull a model:

```sh
cp .env.example .env
ollama pull qwen2.5:14b
```

Then run:

```sh
uv run bt
```

## Using BT

`uv run bt` starts the service on `http://127.0.0.1:8080`. Confirm it is available with:

```sh
curl http://127.0.0.1:8080/health
```

Send a text turn to the chat API:

```sh
curl http://127.0.0.1:8080/chat \
  -H 'content-type: application/json' \
  -d '{"text":"Hello, BT."}'
```

The response includes a `session_id`; pass it back as `session_id` in later requests to continue that conversation. BT records the input and response, along with the provider that answered, in its SQLite transcript database.

For a development server on port 8081, run:

```sh
uv run bt-dev
```

To enable the developer dashboard, set `BT_DEVUI=1` in `.env`, or in `.env.dev` for `bt-dev`. `BT_DEVELOPER_MODE=1` also turns it on, but only when `BT_DEVUI` is unset, and the copied `.env.example` sets it to `0`. Then open `/dev` on the active server, for example `http://127.0.0.1:8081/dev` when using `bt-dev`.

## Browser client and full-time server

Open `/` on the running server. BT has no login: anyone who can reach it on your tailnet can use it, so it only binds to loopback or a Tailscale address. Requests from another website's origin are rejected. Native clients that send no `Origin` header are accepted.

The client supports typed chat, saved conversations, foreground push-to-talk and automatic reconnect after a network drop. Voice needs `BT_VOICE=1` and HTTPS or localhost for microphone access. One device can use voice at a time. End voice to type in that conversation. The header and sidebar show server, model and voice connection status.

To run BT on `firefly-pi`, with private Tailscale HTTPS, backups and restore, follow [the deployment guide](docs/DEPLOYMENT.md). BT stays bound to loopback behind Tailscale Serve. Developer mode is not needed by the browser client.

`GET /health` reports process availability. `GET /ready` checks storage and the active provider. The active provider is Ollama with `BT_LOCAL=1`, otherwise `BT_PROVIDER`. For Claude it runs `claude --version` and `claude auth status`; for Codex, `codex --version`, `codex login status` and an account check on the app-server. Results are cached for five minutes, or 30 seconds after an error. It returns 503 only when that CLI isn't installed; a signed-out CLI still returns 200 and shows its status in `providers`. For Ollama it checks that Ollama is reachable and the model is installed. It never makes a model call. `GET /providers` lists every provider's status. Run one server process; conversation leases are process-local.

## Approvals and tools for outside agents

BT serves its tools over MCP at `/mcp` (streamable HTTP). Every request needs a bearer token; without one BT answers 401. There are two kinds:

- A per-conversation token, which BT issues for its own provider sessions. It stops working when that conversation's session closes.
- The long-lived agent token in `BT_MCP_TOKEN`, for agents such as Claude Code on your Mac. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"` and add BT to the agent as an HTTP MCP server at `https://<your BT host>/mcp` with the header `Authorization: Bearer <token>`.

Agents see BT's own tools but never the Mac app's calendar or Pomodoro tools. When an agent calls a tool that changes something (today, `memory_write`), BT queues it and answers at once. The call waits for you and runs only if you allow it. Waiting and allowed calls both survive a restart. If BT stops partway through a call, it checks whether the change was made and never repeats it. If the memory changed after the agent asked, BT asks you again. Unsetting `BT_MCP_TOKEN` cancels calls you allowed that haven't run.

Approval requests show up in the browser client above the message box and in the Mac app's BT pane, whichever conversation is open. In BT Dev, agents' calls are in Inbox instead. Answer from any of them. BT's own chats don't ask before `memory_write`. If Claude asks for a tool BT hasn't pre-allowed, that request waits for your answer and is cancelled when the turn ends. Codex asks the same way before it runs a shell command or changes a file, and when a ChatGPT app wants confirmation, such as before sending mail.

## Native macOS client

Open `apple/BT.xcodeproj`, select the `BTMac` scheme and run it. The app requires macOS 14 or later and Xcode with Swift 6 support. Once you set the server address under BT › Settings, the BT screen chats with the server; until then it shows sample threads. `docs/PLACEHOLDERS.md` lists what still runs on sample data.

See [apple/README.md](apple/README.md) for terminal build commands, package tests and the module contract.

## Configuration

Copy [server/.env.example](server/.env.example) to `server/.env`. Every option has a default. The table lists the main ones; `.env.example` lists them all.

| Setting | Purpose | Default |
| --- | --- | --- |
| `BT_LOCAL` | Answer through Ollama instead of Claude or Codex when set to `1`; voice requires it | off |
| `BT_PROVIDER` | Provider for new conversations, `claude` or `codex` | `claude` |
| `BT_CLAUDE_BIN` | Path to the `claude` CLI | `claude` |
| `BT_CLAUDE_MODEL` | Claude model; unset uses the CLI default | none |
| `BT_CLAUDE_CWD` | Working directory for Claude sessions | `claude-home` next to `BT_DB_PATH` |
| `BT_CODEX_BIN` | Path to the `codex` CLI | `codex` |
| `BT_CODEX_MODEL` | Codex model; unset uses the CLI default | none |
| `BT_OLLAMA_URL` | Ollama server URL | `http://127.0.0.1:11434` |
| `BT_OLLAMA_MODEL` | Local chat model | `qwen3:8b` |
| `BT_MCP_TOKEN` | Bearer token for outside agents on `/mcp`, at least 32 characters; unset turns agent access off | none |
| `BT_HOST` | Server bind address, loopback or a Tailscale address (see [Browser client and full-time server](#browser-client-and-full-time-server)) | `127.0.0.1` |
| `BT_PORT` | Server port; Codex reaches `/mcp` on it | `8080` |
| `BT_DB_PATH` | SQLite transcript database path | `bt.sqlite3` |
| `BT_VOICE` | Enable voice mode when set to `1` | off |
| `BT_DEVELOPER_MODE` | Enable developer tooling and dashboard when set to `1` | off |
| `BT_DEVUI` | Enable only the developer dashboard when set to `1` | off |

`bt-dev` reads `server/.env.dev` and never `.env`. It listens on port 8081 and keeps its state in `~/.bt-dev` unless you set those options yourself. Shell environment variables take precedence over either file.

## Model routing

`BT_LOCAL` and `BT_PROVIDER` are read at startup, so restart BT after changing them. Voice runs on Ollama only, so BT refuses to start with `BT_VOICE=1` unless `BT_LOCAL=1` is also set.

By default new conversations go to Claude through the Agent SDK, using your subscription. Codex runs as one `codex app-server` process, with one Codex thread per conversation. BT never uses `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `OPENAI_API_KEY` and refuses to start if any of them is set, so a stray key cannot move you onto per-token billing. BT resumes each conversation's Claude session or Codex thread after a restart. If a provider hits a usage limit, the Mac app and browser say so and show when it resets in your local time.

Each conversation remembers its provider. Pick Claude or Codex from the switch beside the message box (Mac app or browser), or start one message with "ask Codex" or "ask Claude" to send just that turn to the other one. `BT_PROVIDER` only sets the provider for new conversations. When the provider you picked fails before it says anything, BT sends the same message to the other subscription and tells you why. A usage limit or sign-out moves the conversation to the other provider until you switch back, and the switch reads "Codex (fell back from Claude)" while it does. The other provider gets the part of the conversation it hasn't seen yet. Long gaps are trimmed to the newest messages plus your first one, and the model can read the rest with the `bt_conversation_read` tool.

Claude runs with your own Claude Code settings turned off. Its built-in file and command tools are off too, except in a BT Dev chat where you've picked a folder; that chat's [permission mode](docs/DEVELOPMENT.md#companion-runtime) sets what needs your approval. Otherwise it can use only BT's tools: memory and skills on the server, plus the Mac app's client tools (calendar, Pomodoro). BT relays client tool calls through its tool server, so they should work under Claude, but nobody has checked one end to end yet. Confirm one calendar call in the Mac app before relying on them.

With `BT_LOCAL=1` BT answers through Ollama. Nothing leaves your machine, and there is no cloud escalation.

## Project layout

- `server/` — Python backend (`pyproject.toml`, `uv.lock`, `tests/`, `nix/`)
- `apple/BTKit/` — shared Swift package with the screens, tool modules and chat client
- `apple/BTMac/` — macOS app entry point and entitlements
- `server/bt/client/` — browser chat, push-to-talk and saved conversations
- `server/bt/gateway/` — HTTP gateway, chat socket, `/mcp`, same-origin check and health endpoints
- `server/bt/llm/` — chat providers (Claude, Codex, Ollama), sessions, turns and handoff
- `server/bt/voice/`, `server/bt/stt/`, and `server/bt/tts/` — optional voice pipeline
- `server/bt/transcript/` — SQLite-backed sessions and turns
- `server/bt/personality/SOUL.md` — personality source used to build the system prompt (voice and text output rules are in `system_prompt.py` beside it)
- `deploy/firefly.yaml` — Kubernetes manifest for `firefly-pi`
- `docs/DESIGN.md` — design decisions and phase-two ideas

## Verification

From `server/`:

```sh
uv run python -m pytest -q
node --test tests/*.test.mjs
```

These checks use temporary databases and fake provider responses. They do not invoke paid models. Real voice and iPhone audio still need device validation.
