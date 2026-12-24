# BT agent guide

BT is a local-first personal assistant. The Python/FastAPI hub handles text chat through the owner's Claude subscription (the Claude Agent SDK driving the official `claude` CLI) or ChatGPT plan (`codex app-server`), chosen per conversation with `BT_PROVIDER` as the default for new ones and fallback to the other before any output; Ollama with `BT_LOCAL=1`, which voice requires; SQLite transcripts; and streaming voice. No API keys are used, and startup refuses `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `OPENAI_API_KEY`.

See `README.md` for setup, `docs/DESIGN.md` for design context and `docs/DEPLOYMENT.md` for the live server on `firefly-pi`.

Debug and profile builds are BT Dev, a separate app with its own data and the Mac 11 window; release is the installed BT. `make run`, `make build MODE=debug|profile|release`, `make companion`, `make test [SUITE=swift|server|all] [FILTER=...]`, `make server` and `make logs` wrap the build, test and log commands; see `docs/DEVELOPMENT.md`. Debug and profile builds compile in `BT_DIAGNOSTICS` (Developer → Diagnostics… in the Mac app); release does not. Keep diagnostics content-free: timings and counts, never message text or tool arguments.

This is a monorepo. The Python backend lives in `server/`; run `uv` and test commands from there. `apple/BTKit/` holds the shared Swift package (screens, tool modules and chat client); `apple/BTMac/` is the thin macOS app target in `apple/BT.xcodeproj`. Run package tests with `swift test --package-path apple/BTKit` from the repository root. `editors/vscode/` is the VS Code heartbeat extension for the Coding module (plain JavaScript, no dependencies); test it with `node --test editors/vscode/*.test.mjs` (a bare folder makes Node load `extension.js`). The Mac UI follows the "Sand Grid" design. Its spec and mockups are no longer in the tree; read them with `git show 0051080^:design/HANDOFF.md` (mockups in `design/screens/` at the same commit). The Mac 11 redesign, still in progress, replaces it: its spec, design system (`design/mac-11/system/`), mockups and developer handoff are in `design/mac-11/` (start with `design/mac-11/README.md`). Until the redesign lands, the shipped app still uses Sand Grid, whose tokens and shared components live in `apple/BTKit/Sources/BTKit/Design/`, the shared `AppStore` in `Store/`, and one folder per screen in `Screens/`. The BT screen talks to the server through `AppStore.chat` (`ChatModel`) once a server address is set in Settings (in BT Dev, `ChatModel` runs turns on the Mac instead), and shows sample threads until then. `docs/PLACEHOLDERS.md` lists what still runs on sample data. `docs/ROADMAP.md` orders the remaining work across the Mac plan and the provider and triage specs.

## Module overview

Paths below are relative to `server/`.

| Module | Purpose |
| --- | --- |
| `bt/main.py`, `bt/dev_entry.py`, `bt/config.py` | Startup and environment configuration |
| `bt/gateway/` | HTTP API and route mounting |
| `bt/companion/`, `companion/` | Entry point, pipe protocol (`wire.py`), child environment (`profiles.py`), direct turns and sign-in (`direct.py`), carrying tool calls to the app (`tools.py`) and locked packages of the Mac app's bundled text-only runtime; `scripts/package_companion.py` builds it, BTKit's `Runtime/CompanionProcess.swift` runs it and `CompanionService.swift` asks it questions, `LocalToolDispatcher.swift` decides which tools a Mac turn may run, and `DirectTurnCoordinator.swift` takes each Chat turn in BT Dev from the server's ticket to its receipt |
| `bt/companion/temporary.py` | Temporary chat: which CLI versions may run one, and each turn's throwaway folder. The app keeps the chat in memory (`TemporaryChat.swift`) |
| `bt/llm/provider.py` | Provider, session and event types |
| `bt/llm/turns.py` | One chat turn: `prepare_turn`, `run_turn`, `answer_turn` |
| `bt/llm/claude.py`, `bt/llm/ollama.py` | `ClaudeProvider` (Agent SDK) and `OllamaProvider` |
| `bt/llm/claude_tools.py` | BT's tools and the client's tools, served to Claude as one in-process MCP server |
| `bt/llm/streaming.py`, `bt/llm/telemetry.py` | Ollama's streamed completions; per-call metrics and the `text_chat_metrics` log line |
| `bt/llm/codex.py`, `bt/llm/codex_rpc.py` | `CodexProvider` (one Codex thread per conversation) and the one `codex app-server` process (JSON-RPC over stdio) |
| `bt/llm/codex_login.py`, `bt/gateway/providers.py` | Codex device-code sign-in and its `/providers/codex/login` routes |
| `bt/llm/sessions.py` | `SESSIONS`: one live provider session per conversation |
| `bt/llm/handoff.py` | What a provider gets of turns it hasn't seen (per-provider markers, 64 KB budget) and the `bt_conversation_read` tool |
| `bt/llm/status.py` | `STATUS`: provider readiness from the CLI, cached |
| `bt/llm/capabilities.py` | One provider's record on this host (models, controls, usage readings), for the Mac's runtime and `GET /providers/capabilities`; `ProviderCapabilities.swift` decodes it |
| `bt/llm/tool_catalog.py`, `bt/llm/tokens.py` | One conversation's tools for every MCP server; `/mcp` bearer tokens |
| `bt/approvals.py` | `APPROVALS`: saved approval requests, live waits and queued agent calls (one-action pitches) |
| `bt/transcript/pitches.py`, `bt/transcript/actions.py`, `bt/action_runner.py` | Inbox's pitches and actions: tables and feed state; proposing and deciding; running approved actions on Firefly. `Inbox/InboxModel.swift` shows them |
| `bt/transcript/jobs.py`, `bt/transcript/job_table.py`, `bt/job_runner.py` | Jobs the owner delegates to Firefly: states and commands; the table and its feed state; running each in a provider session of its own. `Inbox/InboxJobs.swift` shows them |
| `bt/gateway/mcp.py` | The `/mcp` endpoint (official `mcp` package, stateless) |
| `bt/tools/`, `bt/library.py` | The `@tool` registry and built-in tools; memories kept as Markdown files |
| `bt/skill_library.py`, `bt/skill_drafts.py` | Packaged and imported skills (`BT_SKILLS_DIR`), read again on each use; drafts that wait in Inbox |
| `bt/transcript/memory_edits.py`, `bt/gateway/library.py` | The owner's memory edits, saved with their receipt and then written to the file; `GET /library`, shown by `Library/` in Mac 11's Settings |
| `bt/transcript/`, `bt/backup.py` | SQLite sessions and conversation history; consistent database backups |
| `bt/transcript/direct.py`, `bt/gateway/direct.py` | Turns the Mac app runs itself: one reservation and one receipt each, over `/runtime/v1/ws` (protocol version 2; frames in `tests/fixtures/direct/v2.json`, shared with the Swift tests) |
| `bt/transcript/attachments.py`, `bt/gateway/attachments.py`, `bt/llm/files.py` | Files on messages: records and stored bytes, upload and download, and how they reach a model. `ComposerFiles.swift` and `ChatDrafts.swift` keep the Mac's copies and the unsent draft |
| `bt/transcript/branches.py` | Versions of one conversation: each branch's path, the active branch, and copying a path into a new conversation (`ChatBranches.swift` is the Mac side) |
| `bt/transcript/changes.py`, `bt/transcript/commands.py` | The change feed apps sync from (`ChangeFeed.swift` keeps the Mac's copy); app commands that happen once, with saved receipts |
| `bt/voice/` | Streaming voice pipeline, WebSocket audio, and transcript persistence |
| `bt/stt/`, `bt/tts/` | Direct speech recognition and playback helpers |
| `bt/client/`, `bt/devui/` | Browser client and developer dashboard |
| `bt/personality/` | Personality text in `SOUL.md`; system prompt loading and the voice and text output rules in `system_prompt.py` |

## Before a pull request

Use the change in BT Dev as the owner would, with a test server and real provider turns, before you propose a pull request. Find the feature without being told where it is, follow up in the same thread, restart in the middle, and compare screenshots with `design/mac-11/` and the plan. Passing tests, a review and a clean build don't count as this. List what you tried, and what you didn't, in the test plan.

### UI changes

A pull request is a UI change if it alters anything the owner sees or interacts with: layout, styling, wording, controls, navigation, keyboard behavior, or loading, empty and error states. This covers the Mac app, the browser client, the developer dashboard and the VS Code extension. A server change that alters what a screen shows counts too. If you're unsure, treat it as one.

The agent that implements a UI change does all of this before opening the pull request:

1. Run a build of the branch's latest code and click through the whole flow in the actual app: BT Dev for Mac changes, otherwise the client you changed. Reach the screen through normal navigation. Previews, `ImageRenderer` output, mockups and unit tests don't count.
2. Try every control and state you changed, then open the neighboring screens and any others that use a component you touched.
3. Compare screenshots with the matching mockup in `design/mac-11/` and with those neighboring screens. Check spacing, type, color, components, wording and placement. Fix any drift, or list it in the pull request with the reason. For a client with no mockup, compare with its existing pages.
4. If you change the UI after this, repeat the steps for what changed.
5. Add the `ui` label and a "UI check" section to the pull request: the commit you ran, the flows you clicked through, the screens and mockups you compared, and any drift or untested states.

If you can't run or click through the app, open the pull request as a draft with the `ui` label and say what still needs testing. Don't mark it ready until someone has done it. If you hand a UI change to another agent, include these steps in its brief and check its "UI check" section before you accept the work.

If a pull request has no UI change, write "UI change: no" in its test plan.

## Learned mistakes/behaviors

Keep this section updated with mistakes you've made or behaviors that future agents will find useful when working in this proejct

- Text and voice use separate model paths. Check both when changing routing; editing direct STT/TTS helpers does not change the Pipecat voice pipeline.
- Configuration is cached. Load environment variables before first access and restart after changing settings.
- `ModuleNotFoundError: No module named 'bt'` from `uv run pytest` or `bt-dev`: macOS keeps marking the venv `.pth` files hidden and Python 3.14 skips them. `make server` and `make test SUITE=server|all` clear the flag before running `uv`; outside them, run `chflags nohidden .venv/lib/python*/site-packages/*.pth` from `server/`, and run tests with `uv run python -m pytest -q`.
- `swift test --package-path apple/BTKit` failing in CodeSign with "resource fork, Finder information, or similar detritus not allowed": macOS keeps adding a FinderInfo xattr under `~/Documents`. Build outside it: add `--scratch-path /tmp/btkit-build`.
- BT Dev loses Calendar access after every rebuild that changes its signature, and macOS asks the owner again. Batch edits before relaunching.
- EventKit gives an occurrence a new `calendarItemIdentifier` when it's edited alone (`.thisEvent`) and gives later occurrences a new one after a `.futureEvents` split. Find events again by identifier plus occurrence date after every save; never keep identifiers across edits.
- The companion runtime has no Pipecat or `openai`. Anything `bt/llm/claude.py` or `bt/llm/codex.py` imports must not load them at import time; `python3 -B -m unittest scripts.test_package_companion` checks (`make test` doesn't run it).
- BT Dev embeds whatever `make companion` last staged. Run it again after editing Python the runtime uses, or BT Dev runs the old copy.
- BT Dev has no app sandbox (`BTMacDev.entitlements`, chosen by mode in `scripts/dev.py`); release keeps it until cutover. A sandboxed BT can't run an installed `claude` or `codex`. With the hardened runtime, the companion's libraries load only if everything is signed by one Team ID.
- Temporary chat needs an exact Claude version in `TESTED`. Add one only after `scripts/audit_temporary_chat.py` passes on it. Never send a temporary turn through `DirectTurnCoordinator`, which saves recovery records.
- `claude` reports signed out when `USER` is missing from its environment.
- `BT_DIRECT=1` must keep Codex's shell off: its `untrusted` policy runs read-only commands such as `cat` without asking, and there is no sandbox around it. Turning off a Codex feature doesn't always remove its tools, so after a Codex update check the tool list it sends to the model.
- Python never decides what a Mac turn may do; `LocalToolDispatcher` does, as each tool runs. A new read tool reaches Mac turns only once it's in `safeReads`, and one that only asks the owner once it's in `proposals`. Call `end(turnID:)` when a turn ends, and as soon as you send an interrupt.
- A Mac turn's record (`PendingTurn`) is saved before each step it describes: before begin, before the model starts, before finish. Keep that order. Recovery after a restart never starts a model.
- Anything apps share goes in the change feed: call `changes.record` in the same `store.transaction()` as the write, or no app hears about it until the server restarts. Never call code that waits or opens another transaction inside one.
- A command that also changes a file uses `Command.around` and a saved row, as `memory_edits.py` does. Write the file after the commit, and finish leftovers at startup.
- `Path.glob` finds nothing, without an error, in a folder it can't read. Use `iterdir` where that must not look empty.
- Skills go on the turn note, never in the system prompt. Imported ones are text from outside: look names up in `scan()`, and never run their scripts.
- A pitch's ID is its conversation's session ID. It stays out of the chat list until the owner replies (`pitches.IN_CHAT`).
- Never run an `uncertain` action again. Only a lookup by action ID or a readback settles it. Give a tool that needs approval a `Readback`, or a crash during its call leaves it `uncertain` for good.
- Whatever a job may wait for must end in `JobRunner.kick()`. The change feed does that; a turn that ends without a reply moves nothing in the feed, so it calls `store.wake()`.
- A job's Codex runs in its own locked app-server. Firefly's shared one can run commands, which could read every conversation in the database.
- Revoke a job's `/mcp` token before removing it from `turns.LIVE`: a live token without a live turn gets the ordinary tools.
- In Swift tests, don't call `reconnect()` right after a fake server comes back: it can join an attempt that began while the server was down, and fail. Wait with `eventually`.
- `/runtime/v1/ws` refuses fields it doesn't know, so new optional fields need no version bump, but ship the server before the app that sends them.
- Images and reasoning summaries work only on the models in `CHECKED` (`bt/llm/claude.py`). Add one after a live check, and record it in `docs/research/mac-11/r5-capabilities.md`.
- Count Claude's `/compact` as done only when `compact_boundary` arrives. A completed turn alone doesn't prove it.
- A restored database needs its attachment files too (`docs/DEPLOYMENT.md`).
- A branch's revision is its full path length, inherited turns included. Ask the server for it; `/history` stops at 200 turns.
- Never select from `turns` by `session_id` alone: that mixes branches. Read `path` through `branches.PATH`, or use a `TranscriptStore` method.
- Opening a database with this server changes `provider_refs`' primary key. An older server can still read the database, but it can't save resume references and mixes a conversation's branches, so roll back by restoring a backup.
- A `Task {}` body runs later, so check state inside it, not before it. `await Task.yield()` and `await task.value` leave the main actor, so in tests they don't fix the order of main-actor work.
- Mac 11's variable font has no bold for `Text` to find, so Markdown bold draws as regular. Set the font on those runs, as `ChatBubble.markdown` does.
- `swift build` stamps a binary as linked against SDK 14.0, so SwiftUI keeps its old window behavior (closing Settings doesn't call `onDisappear`). Xcode builds call it and keep the view's `@State`. To check window behavior in a scratch app, link with `-Xlinker -platform_version -Xlinker macos -Xlinker 14.0 -Xlinker <SDK version>`.
- A field that replaces the one in use loses the keyboard to the next field about 50 ms after it appears, and macOS selects all its text. Use `takesKeyboard`, which asks again and puts the caret at the end.
- Never put `accessibilityLabel` on a `Text` with `textSelection`: reading it recursed until BT crashed. Label a container with `.accessibilityElement(children: .contain)`.
- `SMAppService.mainApp.status` is `.notFound`, not `.notRegistered`, until an app is first registered. Registering still works.
- Change chat Markdown in `InlineMarkdown` by asking Foundation's parser where the styles are, not with regexes that guess. In inline mode its source positions are UTF-8 bytes on line 1, counted after CRLF becomes LF, and a link's text comes back as one run with no styles.
- EventKit returns no events, not an error, once Calendar access is off. Check access before saying a day is free. Pass what a source knows as `SourceState`; only `.available` may mean "there is nothing".
- `bt/gateway/mcp.py` also runs in the companion, so it imports `bt.llm.turns` only inside the function that needs it.
- `uv sync` may pick Python 3.15, which `ctranslate2` has no wheels for. Use `uv sync --python 3.14`.
- `AppServer.request` kills the app-server, and any turn on it, when an answer takes too long. For anything optional, such as reading usage, pass `timeout`, which only raises.
- Codex stamps notifications with `emittedAtMs`. Date a usage reading from that, not from when BT reads it, or an old update looks new.
- `answer_turn` stores the reply and moves the provider's marker; callers must not add the `bt` turn again.
- A direct turn stays open after its socket closes and after a restart, and web chat and voice see that conversation as busy until the same `profile_id` finishes or cancels it. Its `native_ref` stays in `direct_turns`, never `provider_refs`, or Firefly would try to resume a session that lives on the Mac.
- `BT_PROVIDER` is only the default for new conversations; the stored `sessions.provider` wins (see README for switching and fallback).
- Claude sessions must keep `setting_sources=[]` and `tools=[]`, or the owner's own Claude Code settings and built-in tools load into BT.
- A running `codex app-server` keeps the account it started with, even after `codex logout`. `codex_status` asks `codex login status` first; never restart the app-server to find out, a turn may be running on it.
- Codex's app-server runs with `CODEX_HOME=<state dir>/codex-home`; sign in there through BT, never with the owner's `~/.codex`. Tests block the real `codex` through `BT_CODEX_BIN` and replay `tests/fixtures/codex/` through `tests/fakes/codex`.
- Tests block the real `claude` binary through `BT_CLAUDE_BIN`; record new fixtures with `scripts/record_claude_fixture.py` and scrub them before committing.
- Checking SwiftUI screens offscreen with `ImageRenderer` leaves `ScrollView`s blank and draws `TextField`s as yellow boxes. Check those in the running app.
- In tests, closing a bare `NSWindow` keeps its SwiftUI view mounted and its `.task`s running. Set `contentView = nil` to act like closing the Settings scene.
- On `firefly-pi`, BT uses `hostNetwork` and binds 127.0.0.1, so its probes need `host: 127.0.0.1`. `ship.sh` tags the image with the build folder's commit: ship from a clean tree. The Pi has no `openssl`; make secrets on the Mac and pipe them over `ssh` on stdin.
- `ship.sh` can exit with an error while the rollout is fine: pulling a changed BT image on the Pi can outlast its two-minute wait. Check the pod's events before rolling back.
- `syncthing cli` in BT's pod needs `env -u STGUIADDRESS`, or it asks for an API key.
- `firefly-pi`'s USB drive can take longer than the kernel waits on a cold boot and attach as 0 bytes. Firefly's `hdd-rescan` unit rescans it; if `/mnt/hdd` is missing, k3s and BT stay down.

Keep this section short. Add concrete mistakes and their fixes as they occur; never include secrets or private transcripts.
