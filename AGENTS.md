# BT agent guide

BT is a local-first personal assistant. The Python/FastAPI hub handles text chat through the owner's Claude subscription (the Claude Agent SDK driving the official `claude` CLI) or ChatGPT plan (`codex app-server`), chosen per conversation with `BT_PROVIDER` as the default for new ones and fallback to the other before any output; Ollama with `BT_LOCAL=1`, which voice requires; SQLite transcripts; and streaming voice. No API keys are used, and startup refuses `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `OPENAI_API_KEY`.

See `README.md` for setup, `docs/DESIGN.md` for how a message travels and why, `docs/GLOSSARY.md` for names, `docs/SERVER.md` for settings and endpoints, `docs/MAC-RUNTIME.md` for turns on the Mac and `docs/DEPLOYMENT.md` for the live server on `firefly-pi`. `docs/README.md` lists every document.

Debug and profile builds are BT Dev, a separate app with its own data and the Mac 11 window; release is the installed BT. `make run`, `make build MODE=debug|profile|release`, `make companion`, `make test [SUITE=swift|server|all] [FILTER=...]`, `make server`, `make logs` and `make clean-artifacts` wrap the build, test, log and cleanup commands; see `docs/DEVELOPMENT.md`. Debug and profile builds compile in `BT_DIAGNOSTICS` (Developer → Diagnostics… in the Mac app); release does not. Keep diagnostics content-free: timings and counts, never message text or tool arguments.

This is a monorepo. The Python backend lives in `server/`; run `uv` and test commands from there. `apple/BTKit/` holds the shared Swift package (screens, tool modules and chat client); `apple/BTMac/` is the thin macOS app target in `apple/BT.xcodeproj`. Run package tests with `make test SUITE=swift` from the repository root. `editors/vscode/` is the VS Code heartbeat extension for the Coding module (plain JavaScript, no dependencies); test it with `node --test editors/vscode/*.test.mjs` (a bare folder makes Node load `extension.js`). The Mac UI follows the "Sand Grid" design. Its spec and mockups are no longer in the tree; read them with `git show 0051080^:design/HANDOFF.md` (mockups in `design/screens/` at the same commit). The Mac 11 redesign, still in progress, replaces it: its spec, design system (`design/mac-11/system/`), mockups and developer handoff are in `design/mac-11/` (start with `design/mac-11/README.md`). Until the redesign lands, the shipped app still uses Sand Grid, whose tokens and shared components live in `apple/BTKit/Sources/BTKit/Design/`, the shared `AppStore` in `Store/`, and one folder per screen in `Screens/`. The BT screen talks to the server through `AppStore.chat` (`ChatModel`) once a server address is set in Settings (in BT Dev, `ChatModel` runs turns on the Mac instead), and shows sample threads until then. `docs/PLACEHOLDERS.md` lists what still runs on sample data. `docs/ROADMAP.md` orders the remaining work across the Mac plan and the provider and triage specs.

## Module overview

Paths below are relative to `server/`.

| Module | Purpose |
| --- | --- |
| `bt/main.py`, `bt/dev_entry.py`, `bt/config.py` | Startup and environment configuration |
| `bt/gateway/` | HTTP API and route mounting |
| `bt/companion/`, `companion/` | Entry point, pipe protocol (`wire.py`), child environment (`profiles.py`), direct turns and sign-in (`direct.py`), carrying tool calls to the app (`tools.py`) and locked packages of the Mac app's bundled text-only runtime; `scripts/package_companion.py` builds it, BTKit's `Runtime/CompanionProcess.swift` runs it and `CompanionService.swift` asks it questions, `LocalToolDispatcher.swift` decides which tools a Mac turn may run, and `DirectTurnCoordinator.swift` takes each Chat turn in BT Dev from the server's ticket to its receipt, with `ChatReplies.swift` showing each in its own chat |
| `bt/companion/temporary.py` | Temporary chat: which CLI versions may run one, and each turn's throwaway folder. The app keeps the chat in memory (`TemporaryChat.swift`) |
| `bt/llm/provider.py` | Provider, session and event types |
| `bt/llm/turns.py` | One chat turn: `prepare_turn`, `run_turn`, `answer_turn` |
| `bt/llm/claude.py`, `bt/llm/ollama.py` | `ClaudeProvider` (Agent SDK) and `OllamaProvider` |
| `bt/llm/claude_tools.py` | BT's tools and the client's tools, served to Claude as one in-process MCP server |
| `bt/llm/file_access.py` | Chats that work in a folder on the Mac: each permission mode's settings for both CLIs, and what the owner is asked. `FileAccess.swift` and `ChatPermissions.swift` keep the folder and mode; `PermissionControls.swift` shows them. `CommandRules.swift` keeps what is always allowed in a folder, `PermissionNotifier.swift` sends the notifications and `GitCheck.swift` warns about folders git can't restore |
| `bt/llm/streaming.py`, `bt/llm/telemetry.py` | Ollama's streamed completions; per-call metrics and the `text_chat_metrics` log line |
| `bt/llm/codex.py`, `bt/llm/codex_rpc.py` | `CodexProvider` (one Codex thread per conversation) and the one `codex app-server` process (JSON-RPC over stdio) |
| `bt/llm/codex_login.py`, `bt/gateway/providers.py` | Codex device-code sign-in and its `/providers/codex/login` routes |
| `bt/llm/sessions.py` | `SESSIONS`: one live provider session per conversation |
| `bt/llm/handoff.py` | What a provider gets of turns it hasn't seen (per-provider markers, 64 KB budget) and the `bt_conversation_read` tool |
| `bt/llm/status.py` | `STATUS`: provider readiness from the CLI, cached |
| `bt/llm/capabilities.py` | One provider's record on this host (models, controls, usage readings), for the Mac's runtime and `GET /providers/capabilities`; `ProviderCapabilities.swift` decodes it |
| `bt/llm/claude_models.json`, `bt/llm/claude_models.py` | Which Claude models take images and send reasoning summaries. The server sends its list to the Mac's runtime |
| `bt/llm/tool_catalog.py`, `bt/llm/tokens.py` | One conversation's tools for every MCP server; `/mcp` bearer tokens |
| `bt/approvals.py` | `APPROVALS`: saved approval requests, live waits and queued agent calls (one-action pitches) |
| `bt/transcript/pitches.py`, `bt/transcript/actions.py`, `bt/action_runner.py` | Inbox's pitches and actions: tables and feed state; proposing and deciding; running approved actions on Firefly. `Inbox/InboxModel.swift` shows them |
| `bt/scheduler.py`, `bt/transcript/schedules.py`, `bt/transcript/schedule_timing.py`, `bt/transcript/schedule_table.py`, `bt/schedule_drafts.py`, `bt/tools/schedules.py` | What BT does by itself: the loop that starts due schedules as jobs; accepting, changing and pausing them; when each runs next; the table and its feed state; drafts that wait in Inbox; the three tools. `Runtime/ScheduleTools.swift` offers the same ones on the Mac |
| `bt/checks.py` | A scheduled check's rules, model and way of staying silent |
| `bt/transcript/inbox.py`, `bt/inbox_reply.py` | The one Inbox conversation: `post`, the only writer of its messages, its search, and the requests it carries; what a reply there gets and may decide. No screen shows it yet |
| `bt/transcript/jobs.py`, `bt/transcript/job_table.py`, `bt/job_runner.py` | Jobs the owner delegates to Firefly, scheduled checks, and replies in Inbox (`KINDS`): states and commands; the table and its feed state; running each in a provider session of its own. `Inbox/InboxJobs.swift` shows them |
| `bt/gateway/mcp.py` | The `/mcp` endpoint (official `mcp` package, stateless) |
| `bt/tools/`, `bt/library.py` | The `@tool` registry and built-in tools; memories kept as Markdown files |
| `bt/skill_library.py`, `bt/skill_drafts.py` | Packaged and imported skills (`BT_SKILLS_DIR`), read again on each use; drafts and deletions that wait in Inbox |
| `bt/transcript/memory_edits.py`, `bt/gateway/library.py` | The owner's memory edits, saved with their receipt and then written to the file; `GET /library`, shown by `Library/` in Mac 11's Settings |
| `bt/transcript/`, `bt/backup.py` | SQLite sessions and conversation history; consistent database backups |
| `bt/transcript/direct.py`, `bt/gateway/direct.py` | Turns the Mac app runs itself: one reservation and one receipt each, over `/runtime/v1/ws` (protocol version 2; frames in `tests/fixtures/direct/v2.json`, shared with the Swift tests). A reply's steps are saved without arguments, contents or thinking (`SavedStep.swift`; `_step` in `turns.py` for server turns) |
| `bt/transcript/attachments.py`, `bt/gateway/attachments.py`, `bt/llm/files.py` | Files on messages: records and stored bytes, upload and download, and how they reach a model. `ComposerFiles.swift` and `ChatDrafts.swift` keep the Mac's copies and the unsent draft, and `FollowUps.swift` each chat's queued message |
| `bt/transcript/branches.py` | Versions of one conversation: each branch's path, the active branch, and copying a path into a new conversation (`ChatBranches.swift` is the Mac side) |
| `bt/titler.py`, `bt/transcript/titles.py` | Chat titles: one run of a small model for each new chat after its first reply, never for one the owner named; saving a title and its `chat` feed entry |
| `bt/transcript/deletions.py`, `bt/gateway/stopping.py` | Deleting a conversation with everything only it uses, after stopping its reply and job. `ChatDeletions.swift` hides it on the Mac and keeps the request until Firefly has done it |
| `bt/transcript/search.py` | The chat list, and finding chats by title or message on the active branch (`ChatSearch.swift` is the Mac side) |
| `bt/transcript/changes.py`, `bt/transcript/commands.py` | The change feed apps sync from (`ChangeFeed.swift` keeps the Mac's copy); app commands that happen once, with saved receipts |
| `bt/voice/` | Streaming voice pipeline, WebSocket audio, and transcript persistence |
| `bt/stt/`, `bt/tts/` | Direct speech recognition and playback helpers |
| `bt/client/`, `bt/devui/` | Browser client and developer dashboard |
| `bt/personality/` | Personality text in `SOUL.md`; system prompt loading and the voice and text output rules in `system_prompt.py` |

## Known issues

Bugs and requests live in GitHub Issues. `docs/ROADMAP.md` only sets their order.

- Search the open issues before filing. File a problem you find and don't fix, labeled `bug` or `enhancement` plus `mac`, `server`, `web` or `vscode`. Say whether you reproduced it.
- A pull request that fixes an issue says `Fixes #n`, so merging closes it.
- The repo is public. Never put a security gap or personal data in an issue; tell the owner directly.

## Before a pull request

The `verify-bt` skill (`.agents/skills/verify-bt/SKILL.md`) runs an isolated copy of BT Dev and its server that an agent can click through, screenshot, debug and profile. Use it for the checks below. When you change a screen's wording or flow, update its page in the skill's `features/` too.

Use the change in BT Dev as the owner would, with a test server and real provider turns, before you propose a pull request. Find the feature without being told where it is, follow up in the same thread, restart in the middle, and compare screenshots with `design/mac-11/` and the plan. Passing tests, a review and a clean build don't count as this. List what you tried, and what you didn't, in the test plan.

### UI changes

A pull request is a UI change if it alters anything the owner sees or interacts with: layout, styling, wording, controls, navigation, keyboard behavior, or loading, empty and error states. This covers the Mac app, the browser client, the developer dashboard and the VS Code extension. A server change that alters what a screen shows counts too. If you're unsure, treat it as one.

The agent that implements a UI change does all of this before opening the pull request:

1. Run a build of the branch's latest code and click through the whole flow in the actual app: BT Dev for Mac changes, otherwise the affected client/app. Reach the screen through normal navigation. Previews, `ImageRenderer` output, mockups and unit tests don't count.
2. Try every control and state you changed, then open the neighboring screens and any others that use a component you touched.
3. Compare screenshots with the matching mockup in `design/mac-11/` and with those neighboring screens. Check spacing, type, color, components, wording and placement. Fix any drift, or list it in the pull request with the reason. For a client with no mockup, compare with its existing pages.
4. If you change the UI after this, repeat the steps for what changed.
5. Add the `ui` label and a "UI check" section to the pull request: the commit you ran, the flows you clicked through, the screens and mockups you compared, and any drift or untested states.

If you can't run or click through the app, open the pull request as a draft with the `ui` label and say what still needs testing. Don't mark it ready until someone has done it. If you hand a UI change to another agent, include these steps in its brief and check its "UI check" section before you accept the work.

If a pull request has no UI change, write "UI change: no" in its test plan.

## At handoff

Each worktree's builds and Python environment take several gigabytes, so finish by checking what yours left behind:

1. Save outputs worth keeping, such as screenshots, traces and measurements, in the workspace. Don't leave them only in `/private/tmp` or your scratchpad.
2. Stop what you started: `bt-verify down`, `make server` and any builds.
3. Run `make clean-artifacts VENV=1` in the finished checkout. It only previews. Put the total in your handoff.

Run it only for your own checkout, and never delete another worktree's builds by hand. Leave whatever it skips. `docs/DEVELOPMENT.md` has [what it covers](docs/DEVELOPMENT.md#cleaning-up).

## Learned mistakes/behaviors

Mistakes that are easy to repeat because nothing near the code, in the tests or in `docs/` warns about them, or because repeating them is costly. Before adding an entry, try a code comment, a test or `docs/` first. Keep each one to a line or two, and remove it once it's covered elsewhere. Never include secrets or private transcripts.

Building and testing:

- Text and voice use separate model paths. Check both when changing routing; editing the direct STT/TTS helpers doesn't change the Pipecat voice pipeline.
- `No module named 'bt'`: macOS hid the venv's `.pth` files. Use the `make` commands, or run `chflags nohidden .venv/lib/python*/site-packages/*.pth` from `server/`, then `uv run python -m pytest -q`.
- `swift test` failing in CodeSign with "detritus not allowed": use `make test SUITE=swift`, which builds outside `~/Documents` in this checkout's own folder. Never pass a fixed `--scratch-path` or `-derivedDataPath` such as `/tmp/btkit-build`: parallel worktrees would share it, and cleanup can't tell whose it is.
- After editing Python that the Mac runtime uses, run `make companion`, or BT Dev runs the old copy. That runtime has no Pipecat or `openai`, so nothing it loads may import them at import time; `python3 -B -m unittest scripts.test_package_companion` checks, and `make test` doesn't run it.
- Tests block the real `claude` and `codex`. Record fixtures with the scripts in `server/scripts/` and scrub them before committing.
- In Swift tests, wait with `eventually`. `reconnect()` right after a fake server returns can join an older failed attempt, and `Task.yield()` doesn't fix the order of main-actor work.
- In tests, closing a bare `NSWindow` leaves its SwiftUI tasks running. Set `contentView = nil`.

Mac app:

- `ImageRenderer` leaves `ScrollView`s blank and draws `TextField`s as yellow boxes, and `swift build` binaries get SwiftUI's older window behavior. Check both in BT Dev.
- Never put `accessibilityLabel` on a `Text` with `textSelection`; reading it crashed BT. Label a container with `.accessibilityElement(children: .contain)`.
- Mac 11's variable font has no bold for `Text` to find. Set the font on bold runs, as `ChatBubble.markdown` does.
- EventKit returns no events, not an error, without Calendar access. Only `SourceState.available` may mean "there is nothing".
- EventKit changes an event's identifier when one or later occurrences are edited. Find it again by identifier and occurrence date after every save.

Providers and tools:

- Keep `setting_sources=[]` on Claude sessions, or the owner's own settings load into BT. Keep `tools=[]` too, except in a chat with a folder, which gets `CLAUDE_TOOLS` from `file_access.py`.
- Keep the shell off on Codex's `APP_SERVER` under `BT_DIRECT=1`. Only chats with a folder use `FILES_SERVER`, which has it on. After a Codex update, check the tool list it sends to the model.
- Never use the owner's `~/.codex`, and never restart a running `codex app-server` to check sign-in; a turn may be on it. `AppServer.request` kills it when an answer is late, so pass `timeout` for anything optional.
- Keep the system prompt stable. Per-turn facts, recalled memories and skills go on the turn note.
- `LocalToolDispatcher` alone decides which of BT's tools a Mac turn may use. The CLIs' file and command tools follow the chat's permission mode instead. A new tool must be on its lists. Call `end(turnID:)` when a turn ends and as soon as you send an interrupt.
- Never run a temporary turn through `DirectTurnCoordinator`, which saves recovery records. Add a CLI version to `TESTED` only after `scripts/audit_temporary_chat.py` passes on it.

Stored state:

- Call `changes.record` in the same `store.transaction()` as any write that apps share, or they don't hear about it until a restart. Never wait or open another transaction inside one.
- Never select from `turns` by `session_id` alone, which mixes branches. Use `branches.PATH` or a `TranscriptStore` method. Ask the server for a branch's revision; `/history` stops at 200 turns.
- `answer_turn` already stores the reply. Don't add the `bt` turn again.
- Save a `PendingTurn` before each step it describes. Recovery never starts a model.
- Never run an `uncertain` action again; only a lookup or a readback settles it. Give each tool that needs approval a `Readback`.
- A direct turn stays open, and its conversation busy, until the same `profile_id` finishes or cancels it, even after a restart.
- `/runtime/v1/ws` refuses fields it doesn't know. Ship the server before the app that sends them.
- `Path.glob` finds nothing, without an error, in a folder it can't read. Use `iterdir` where that matters.
