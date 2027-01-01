# Server reference

Settings, endpoints and rules of the BT server. To start one, see [Try it](../README.md#try-it). To run it full time, see [Running BT on Firefly](DEPLOYMENT.md).

## Two ways to start it

| Command, from `server/` | Port | Settings file | Data |
| --- | --- | --- | --- |
| `uv run bt` | 8080 | `server/.env` | `server/`, unless you set the paths |
| `uv run bt-dev` (the same as `make server`) | 8081 | `server/.env.dev` | `~/.bt-dev` |

`bt-dev` never reads `.env`. Shell environment variables win over either file. Run one server process for each database, because the process itself keeps track of which conversations are busy.

## Settings

Every setting has a default. BT reads them when it starts, so restart it after a change. [`server/.env.example`](../server/.env.example) lists them all. These are the main ones:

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
| `BT_HOST` | Server bind address, loopback or a Tailscale address (see [Who can reach it](#who-can-reach-it)) | `127.0.0.1` |
| `BT_PORT` | Server port; Codex reaches `/mcp` on it | `8080` |
| `BT_DB_PATH` | SQLite transcript database path | `bt.sqlite3` |
| `BT_VOICE` | Enable voice mode when set to `1` | off |
| `BT_DEVELOPER_MODE` | Enable developer tooling and dashboard when set to `1` | off |
| `BT_DEVUI` | Enable only the developer dashboard when set to `1` | off |
| `BT_MEMORY_DIR` | Folder for memories | `memory` |
| `BT_OPERATOR_NAME` | Your name, which BT may use | none |

`BT_DEVELOPER_MODE` turns on the page at `/dev` only when `BT_DEVUI` is unset. The copied `.env.example` sets `BT_DEVUI=0`, so change that one.

## Endpoints

| Path | Purpose |
| --- | --- |
| `/` | The browser client |
| `/health` | Whether the process is up |
| `/ready` | Whether the database and the active provider work. See below |
| `/providers`, `/providers/capabilities` | Status of both providers, and what each one can do |
| `/chat` | One message by HTTP. The reply comes back whole |
| `/chat/ws` | Chat over a WebSocket, for the browser and the installed Mac app |
| `/runtime/v1/ws` | Where BT Dev reserves turns and saves replies |
| `/sessions`, `/history`, `/memories`, `/library`, `/requests` | Conversations, messages, memories, skills and waiting approvals |
| `/mcp` | BT's tools for models and outside agents |
| `/dev` | The developer page, when it's on |

To send a message by hand:

```sh
curl http://127.0.0.1:8080/chat \
  -H 'content-type: application/json' \
  -d '{"text":"Hello, BT."}'
```

The answer includes a `session_id`. Send it back as `session_id` to continue that conversation.

### What `/ready` checks

`/ready` checks the database and one provider: Ollama with `BT_LOCAL=1`, otherwise the one in `BT_PROVIDER`. It never sends a message to a model.

- For Claude it runs `claude --version` and `claude auth status`.
- For Codex it runs `codex --version` and `codex login status`, and asks the running Codex process about the account.
- For Ollama it checks that Ollama answers and has the model.

It returns 503 when the database can't be read, when the provider's program isn't installed, or when Ollama doesn't answer or lacks the model. A program that is installed but signed out still gives 200, and the status under `providers` says so. Results for Claude and Codex are kept for five minutes, or 30 seconds after an error. Ollama is asked each time.

## Who can reach it

BT has no login. It accepts only a loopback address or a Tailscale address in `BT_HOST`, so only your own machine or your private network can reach it. It refuses requests that come from another website's pages.

A browser allows the microphone only over HTTPS or on `localhost`. Tailscale Serve provides HTTPS for the live server.

## Which provider answers

- Each conversation remembers its provider. `BT_PROVIDER` only sets it for new ones.
- The switch beside the message box changes it. A message that starts with "ask Codex" or "ask Claude" sends only that message to the other one.
- If the provider fails before it writes anything or uses a tool, the server sends the same message to the other one and tells you why. A failure after that is shown as an error.
- After a usage limit or a sign-out, the conversation stays with the other provider until you switch back. The switch then reads "Codex (fell back from Claude)".
- The other provider gets the messages it hasn't seen. If there are too many, it gets the newest ones and your first one, and it can read the rest with the `bt_conversation_read` tool.
- After a server restart, BT tries to continue each conversation in the same Claude session or Codex thread. If the provider no longer has it, BT starts a new one and gives it the messages from its own copy.

BT Dev answers on the Mac and has its own rules: it never switches by itself. See [Chat turns on this Mac](MAC-RUNTIME.md#chat-turns-on-this-mac).

Claude runs without your own Claude Code settings, and without its file and command tools. On the server it can use only BT's tools and those the Mac app offers. The program also runs in a folder of its own, `BT_CLAUDE_CWD`.

### Chat titles

After a new chat's first reply, the server asks the provider that wrote it for a short title. It uses that provider's lightest model, `haiku` or `gpt-6-luna`, with no tools and no saved session. The question holds the start and end of the first message and of the reply, and counts toward your plan's usage.

- **Each chat gets one title run at most.** If the run fails or takes longer than 45 seconds, the chat keeps its first words as its title.
- **A chat you named never gets one**, and a title you give during the run stays.
- **Only new chats get one.** A chat that began before the server last started keeps its first words. That includes a chat still waiting for its first reply when the server restarts.
- **`BT_LOCAL=1` turns titles off**, and temporary chats never reach the server.

An app renames a chat with the `rename_conversation` command, and hears about both kinds of title through the change feed, as `chat`. A copy of a chat gets its title when it is made, so that one comes with the chat list instead. The `title run` line in the server's log has the provider, the outcome and the time, never the title.

### Schedules

BT can do something by itself at set times, such as looking at something and texting you only when it matters. Ask for it in a chat. BT drafts a schedule with `draft_schedule`, and nothing runs until you accept the draft in Inbox. A change to one waits there too, and the old version runs until you accept it. BT can also list your schedules, and turn one on, pause it or delete it when you ask. Those don't wait in Inbox when you ask in a BT chat. An outside agent can ask to set one, which waits for you, but can't draft one.

- **When it runs.** At a time of day on the days you choose, in your time zone, or at an interval of 15 minutes or more. The server looks every 30 seconds for what is due.
- **After the server was off.** An interval runs once. A time of day still runs if it's less than three hours late, and is skipped after that. Only the newest time it missed counts.
- **One at a time.** A schedule doesn't start again while its last run is open, for example one that waits for a usage limit to end. BT posts once that it's waiting. If you change the schedule meanwhile, the run uses the change, and if you delete it, the run is cancelled. Checks also take turns with each other, but never hold up a job you sent.
- **What a run sees.** Its own instruction, when to post, the last messages in Inbox's conversation, so it doesn't tell you the same thing twice, what waits for your answer there, and what you told BT you do and don't want to hear. It can search the older messages. It starts a fresh provider session with BT's own tools, and the rules in `bt/checks.py`.
- **What it says.** Its final answer is posted in Inbox's conversation. An answer that starts with `SILENT:` posts nothing and is kept with the run. A run that fails always posts. So does one that asks for a change that needs your approval. The run ends there, and the change waits in Inbox.
- **Which model.** Claude runs checks with `sonnet`, and Codex with its own default. The schedule keeps the provider that was BT's default when it was drafted. A usage limit passes the run to the other one, as it does for a job.

No screen shows Inbox's conversation yet. Until the new Inbox ships, ask BT to list your schedules to see whether the last run posted or stayed silent. [Deployment](DEPLOYMENT.md#count-scheduled-turns) has a query that counts them.

### Messages in Inbox

Inbox is one conversation on the server with the id `inbox`. It isn't in the chat list, and it can't be renamed, copied or deleted. Apps read it with `/history`, and the change feed says when it grows. The Mac app doesn't show it yet.

- **`inbox_send`** is the command that sends a message. Its fields are `text`, `quoted_turn_id` (the message it answers, or null) and `seen_turn_id` (the last message the app was showing, or null). The answer comes later, as a new message.
- **Claude answers with Opus**, and Codex with its own default model. `BT_PROVIDER` says which is asked first. If that one can't answer, BT asks the other.
- **Messages sent before BT has started on a reply share one.** A job you sent to the server never holds up a reply. Scheduled checks wait for replies, but one that has started finishes first.
- **A typed "yes" can approve** saving a memory, adding a skill or accepting a schedule, and only what was asked before `seen_turn_id`. Deleting a skill needs the button.
- **BT reports what came of each change you approved**, without using a model.

### Sign in to Codex

Codex needs a ChatGPT plan and the exact version BT was tested with:

```sh
npm install -g @openai/codex@0.175.0
```

Sign in through BT, in the Mac app's settings. The installed BT has a Codex section. BT Dev has a Codex row under "On BT's server" for the server, and another under "On this Mac" for itself. Both show a code and a link to enter it on. Without a Mac, run this in `server/` and then restart BT:

```sh
mkdir -m 700 -p codex-home && CODEX_HOME="$PWD/codex-home" codex login --device-auth
```

That folder is right when `BT_DB_PATH` is unset. BT keeps this sign-in in `codex-home`, beside its database, and never uses your own `~/.codex`.

## Local models and voice

The live server has no local model, so nobody uses this mode day to day. It is tested, but only with fakes.

With `BT_LOCAL=1`, the server sends every message to [Ollama](https://ollama.com/) instead of Claude or ChatGPT. Your messages stay on your machine as long as `BT_OLLAMA_URL` points at it, which is the default. BT Dev is separate: its chats run on the Mac through Claude or ChatGPT, whatever the server uses. Install and start Ollama, then:

1. Get a model:

   ```sh
   ollama pull qwen3:8b
   ```

2. Name it in `server/.env`:

   ```dotenv
   BT_LOCAL=1
   BT_OLLAMA_MODEL=qwen3:8b
   ```

3. Restart BT.

Voice needs this mode, plus `BT_VOICE=1`. It also needs FFmpeg, PortAudio and [Piper](https://github.com/OHF-Voice/piper1-gpl). With Nix, `nix develop ./nix` from `server/` provides all three. Elsewhere, install the first two with your package manager (`brew install ffmpeg portaudio` on macOS), put Piper on your `PATH`, and name its voice in `BT_PIPER_VOICE`. Hold the talk button in the browser client to speak. One device can use voice at a time, and you end voice before typing in that conversation.

## Tools for outside agents

Other agents, such as Claude Code on your Mac, can use BT's memories and skills at `/mcp`. MCP is a common way to offer tools to a model.

1. Make a token:

   ```sh
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Set it as `BT_MCP_TOKEN` in the server's settings and restart BT.
3. Add BT to the agent as an HTTP MCP server, with the header `Authorization: Bearer <token>`. Its address is `http://127.0.0.1:8080/mcp` on the same computer, or `https://firefly-pi.<tailnet>.ts.net:8443/mcp` for the live server.

A request without a valid token gets a 401. BT also makes a token for each of its own conversations, which stops working when that conversation's session closes.

An agent never sees the Mac app's calendar or focus tools. When it calls a tool that changes something, such as `memory_write`, BT answers at once and queues the change for you:

- It waits in the Mac app and above the message box in the browser. In BT Dev it is in Inbox.
- It runs only if you allow it. Waiting and allowed changes both survive a restart.
- If BT stops halfway, it checks whether the change was made and never repeats it.
- If the memory changed after the agent asked, BT asks you again.
- Removing `BT_MCP_TOKEN` cancels the changes you allowed that haven't run.

BT's own chats don't ask before they save a memory or set a schedule. They do ask before anything else the provider wants to use, such as a shell command or a ChatGPT app that sends mail. That question is cancelled when the turn ends.
