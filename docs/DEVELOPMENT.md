# Developer commands

Run these from the repository root. The wrappers in `scripts/dev.py` use only Python's standard library. Apart from `make companion`, which downloads into its own folder, they never install dependencies. They never write `.env` files, change the app's server address, or start the server when launching the app.

| Command | What it does |
| --- | --- |
| `make run` | Builds the diagnostic Debug app, then launches that exact `BT Dev.app`. `make` alone does the same. |
| `make build MODE=profile` | Builds without launching. Modes are `debug` (default), `profile` and `release`. |
| `make companion` | Packages the Mac app's text-only Python runtime into this checkout's artifact folder. See [Companion runtime](#companion-runtime). |
| `make test` | Runs the BTKit Swift tests. `SUITE=server` runs Python and server Node tests; `SUITE=all` adds the VS Code extension. |
| `make bench` | Measures the Mac 11 window's main-thread time in an optimized build, over fakes. Prints the median, lowest and highest of 5 rounds (`ROUNDS=9` for more). Run it alone, because other work changes the numbers. |
| `make server` | Runs `bt-dev`, BT Dev's test hub, in the foreground on port 8081. |
| `make logs CATEGORY=chat` | Streams BT's unified logs. Leave out `CATEGORY` to see every category. |
| `make clean-artifacts` | Shows what this checkout's builds take up, and deletes it with `APPLY=1`. See [Cleaning up](#cleaning-up). |
| `make help` | Lists the commands and this checkout's artifact folder. |

Unknown modes and suites fail before anything builds or runs.

GitHub runs the server, Swift and companion packaging suites on `main` and on pull requests (`.github/workflows/checks.yml`). A pull request runs only the suites its files can affect, chosen by `scripts/ci_changes.py`, so update that script when a test starts reading a file from another part of the repository. GitHub has no provider sign-in and doesn't open BT Dev, so the checks by hand in `AGENTS.md` still apply.

## Prerequisites

- `make` and `python3` on `PATH`. `make companion` needs Python 3.12 or later, `uv` and `git`; macOS's own `python3` is too old, so pass another with `PYTHON=/path/to/python3`.
- For app commands: macOS and full Xcode, with `xcode-select -p` pointing at it.
- For server commands: `uv` and an existing `server/.venv`. Create it yourself with `cd server && uv sync --python 3.14`. On macOS the server commands also clear the hidden flag that macOS keeps putting on the venv's `.pth` files, because Python 3.14 skips hidden `.pth` files and then can't import `bt`. You don't need `PYTHONPATH=.` for them.
- For server and all-suite tests: Node.js with `node --test`.

## Build modes

| Mode | App | Xcode configuration | Diagnostics | Use it for |
| --- | --- | --- | --- | --- |
| `debug` | BT Dev | Debug | Yes | Everyday work. `make run` uses it. |
| `profile` | BT Dev | Release, plus `-DBT_DIAGNOSTICS` | Yes | Instruments and timing numbers you can trust. |
| `release` | BT | Release | No | Checking what users get. |

Each mode builds into its own derived-data folder, so switching modes never overwrites another mode's app. Every build stamps the current commit SHA and mode into the app's Info.plist (`BTBuildSHA`, `BTBuildMode`), and the Diagnostics window shows them. Uncommitted edits are built but don't change the SHA.

Running from Xcode's Run button uses Debug, so it opens BT Dev with diagnostics. Xcode's Profile action uses plain Release; for Instruments, build with `make build MODE=profile` and choose that app as the target.

### Release eligibility

Run `scripts/check_mac_release.py` with a local `vMAJOR.MINOR.PATCH` tag on trusted production main history. The [release check](research/mac-11/phase-1-inventory.md#local-release-check) lists the arguments. It reads the built app and verifies signatures without launching it.

The Task 8 dry run used an isolated `v0.1.0` tag at `d2c154c` and local builds stamped with that SHA. Debug contained Diagnostics symbols and used the BT Dev bundle ID. Release used the production bundle ID and sandbox entitlement and omitted Diagnostics. Both bundles passed strict signature verification with ad hoc signatures. The tagged Release check exited 1 because `Contents/Resources/companion` was missing. The branch check rejected the ref, and the tagged Debug check rejected its bundle ID and mode.

Release uses an ad hoc hardened signature with no Team ID. A strict signature check can pass on that local build. R12 still needs distribution signing, a release companion with matching Team IDs on its native code, and an installed runtime check under the production sandbox. Use a clean build of the tagged commit for release eligibility.

## BT Dev

Debug and profile builds are a separate app, BT Dev (`com.diamondjdev.bt.dev`), which can run beside the installed BT:

- It has no app sandbox, so its runtime can run the `claude` and `codex` you installed. BT Dev and those CLIs can reach any file your account can. The installed BT keeps its sandbox.
- Its data store and coding inbox are in `~/Library/Application Support/BT Dev`, so it starts empty and never opens the installed BT's store.
- It talks to `http://127.0.0.1:8081` and refuses any server that isn't on this Mac until you turn on "Allow a server that isn't on this Mac" in Settings.
- It reads your real calendars but can't change them.
- It leaves ⌃⌥Space to the installed BT and never controls Music.
- It shows the Mac 11 window. Release builds keep Sand Grid until cutover.
- Home changes at 5 AM, noon and 5 PM. To see it at another time, quit BT Dev and reopen it with `-BTNow` and an ISO 8601 time: `open "BT Dev.app" --args -BTNow 2026-12-22T20:00:00-06:00`. The focus timer keeps real time.

The app stops at launch if its bundle ID and build mode disagree.

`make server` starts a hub with its own state in `~/.bt-dev` (database, memory, and Claude and Codex working folders). It reads `server/.env.dev` and never `server/.env`; copy over the settings you want, but not `BT_DB_PATH`, which would move the database out of `~/.bt-dev`. The Claude CLI still uses your normal sign-in and home folder.

macOS asks for Calendar access again after each rebuild that changes the app, because the build's signature changes. Until you answer, BT Dev says the calendar isn't connected.

### Launch at login

Enable **Launch BT at login** in BT's Settings. macOS owns the login item. If you revoke approval in System Settings, BT shows the approval state the next time Settings opens or becomes active. Use **Remove Login Item** to unregister it or **Open Login Items** to manage approval.

For a disposable BT Dev login trial, launch the test bundle with `-BTLoginTrial YES` and enable **Launch BT at login** under Settings → General. Remove the login item in System Settings before discarding that bundle. At login, BT leaves its window closed and keeps the menu bar available. The Dock and **Open BT** open the main window. The companion stays idle at startup. The Calendar permission request and Music Automation probe run when the main window opens. The Task 8 tests drive a synthetic login event and fake Service Management status. The signed installation passed under Task 9; a real restart or logout is still pending ([evidence](research/mac-11/phase-1-evidence.md)).

The BT Dev menu bar shows a local glance and links to Inbox, Calendar and Settings. Open Settings with ⌘, and change Home's time boundaries under **Home schedule**. Chat's **Manage usage** opens the **Providers** section.

Settings can use `LoginLaunch().start(register: false)` to read the current state, `start(register: true)` on explicit enable and `stop()` on disable. The app's Dock and menu entry points share `LoginWindowLaunch.openMainWindow()`.

### Verification copies

`.agents/skills/verify-bt/scripts/bt-verify up` runs a copy of this checkout's BT Dev beside your own, for agents to test with. The copy is called BT Verify. Its bundle ID is `com.diamondjdev.bt.dev.verify-<checkout>`, which gives it its own preferences and data folder (`RuntimeProfile.swift`), and it uses its own server on a free port. `bt-verify down` stops both and deletes their data. The [skill](../.agents/skills/verify-bt/SKILL.md) has the commands.

## Companion runtime

BT Dev runs Claude and Codex turns through its own copy of BT's Python code, without this repository or an installed Python. `make companion` builds that copy: a pinned arm64 CPython 3.14, the packages locked in `server/companion/uv.lock`, and `server/bt`. It leaves out the voice and local-model packages.

Debug and profile builds copy the last `make companion` result into BT Dev and sign it there. Without one, BT Dev still builds, but it has no runtime. Release builds never include it. After you edit Python code that the runtime uses, run `make companion` again before `make run`, or BT Dev keeps the old copy.

`CompanionProcess` in BTKit starts the runtime and always stops it, along with any process it started. The two exchange one JSON object per line; `server/tests/fixtures/companion/v1.json` has examples, and both test suites read it.

The runtime runs the CLIs installed on this Mac. It finds them on your login shell's `PATH`, then in the usual install folders. Nothing else from your shell or from BT's environment reaches it, API keys included.

- Claude uses your existing sign-in. If it's signed out, run `claude auth login` in Terminal. Its session files go in `~/.claude/projects`. BT doesn't load your Claude Code settings, skills or MCP servers.
- Codex has its own home in BT Dev's data folder, so your `~/.codex` instructions and MCP servers stay out. Sign in under Settings → Providers, on the Codex row under "On this Mac". The row under "On BT's server" signs in the BT server instead.

These turns use tools only through the app. `LocalToolDispatcher` in BTKit has three lists. `safeReads` covers your calendar, focus status and stats, coding stats and sessions, a project's roadmap, earlier messages, and Firefly's memories and skills. `proposals` has drafting a skill and asking to delete one, and `saves` has saving a memory. None of BT's other tools run. It checks the turn, the grant and the arguments again each time a tool runs, and the calendar tool checks macOS's Calendar permission. A CLI that skips its own prompt still can't get past those checks.

The runtime itself holds no permissions. It sends each call to the app as a `tool_request` and waits up to 30 seconds for the `tool_result`. Claude calls the tools inside the runtime's process. Codex needs HTTP, so each Codex turn with tools gets a listener on `127.0.0.1` with its own port and token, and both stop working when the turn ends.

A chat with no folder has no shell and no ChatGPT apps, and every approval request is declined. The `BT_DIRECT` setting turns this mode on; only the runtime sets it.

Picking a folder under the message box gives the chat Claude Code's or Codex's own file and command tools, in that folder. The modes are Read-only, Auto-accept edits, Auto and Bypass permissions. The CLI decides what needs your approval, and the runtime sends each question to the app as a `permission_request`, with no time limit. The question shows as a card in the chat and in Inbox, and as a notification while you're in another app. Stopping the turn or quitting BT denies it. These chats use a second `codex app-server` with the shell on, so the first one can keep it off. `bt/llm/file_access.py` has each mode's settings.

"Always allow in this project" saves the rule on the card for that provider and folder. The app keeps the rules in its preferences (`CommandRules.swift`) and sends them with each message, so removing one in Settings › Permissions applies from the next message. Claude gets them through its `settings` option. For Codex, the runtime compares the command with the rules itself, because a rule saved in Codex would count in every folder.

In Auto the provider's own reviewer answers for you. Claude's model list says which models have it (`supportsAutoMode`); picking one that doesn't puts the chat back in Read-only. Codex can choose its reviewer when none is named, so BT names you in every other mode. The app asks you to confirm Bypass permissions once in each folder.

The CLIs load your shell's startup files before they run a command. If the chat's folder or anything on your `PATH` is in Documents, Desktop or Downloads, macOS asks whether BT Dev may use that folder, and the first command waits until you answer. A new build can ask again.

### Chat turns on this Mac

BT Dev's Chat runs every turn this way; the installed BT still sends messages to `/chat/ws`. The server has to be up to start a turn, because it stores the conversation. `DirectTurnCoordinator` keeps one connection open to `/runtime/v1/ws`, reserves the turn there, runs it with the model and reasoning level picked under the message box, then sends the reply back to be saved. A new conversation starts on the last model you picked, or Claude's default if you never picked one. A model the CLI no longer offers is refused before the server stores anything. If the provider you picked fails, BT says so and doesn't try the other one. After a usage limit, Chat offers to ask the other provider; clicking that sends the same text again as a new turn, so the conversation shows it twice.

### What each provider can do

`bt/llm/capabilities.py` makes one record per host, profile, provider and CLI version: the models and what they take, whether compaction and reasoning summaries are supported, and how much of each usage limit is spent. Anything the CLI doesn't report is `null` or `"unknown"`. The Mac's runtime sends its record with the provider's status, and the model picker and Settings read it. The server returns records for its own subscriptions at `GET /providers/capabilities`, with `null` in place of a record while a provider is signed out. BT never merges the two hosts' records.

The Claude CLI doesn't say which models take images or send reasoning summaries, so `bt/llm/claude_models.json` does. A model that isn't in it gets text only. To add one, edit that file and update the server; the app doesn't need a new build. The server sends the list each time BT Dev connects, and BT Dev saves it as `companion/claude-models.json` in its data folder. The runtime uses that copy even when its built-in one is newer, so update the server first. Without a valid saved copy it uses the built-in one. To see an edit without a server, delete the saved copy and run `make companion`.

A usage reading is current for 5 minutes, or until its window resets, and stale after that. BT asks each CLI for usage when something needs the record, at most every 5 minutes (30 seconds after a failed read) unless you press **Refresh provider status**, and updates it from your own turns. Sending a message doesn't wait for a read when BT already has a reading. It never starts a turn to find out. For Claude it starts the CLI and sends `get_usage` through a private call in the Python SDK, which has no public one, so check that usage still shows after updating the SDK.

### The pending turn

The turn being worked on is kept in `~/Library/Application Support/BT Dev/direct/pending-turn.json`, which only you can read and which holds the text of the message and the reply. BT deletes it once the server confirms the reply. After a lost connection or a crash, BT reads that file and asks the server what it has:

- A finished reply is sent again until the server confirms it.
- A turn that hadn't finished when BT quit is closed without a reply. BT never runs it again.
- A message that never arrived goes back in the composer.

You can't send anything new until that's settled. If the server refuses the reply, Chat shows why, with **Try again** and **Discard reply**.

`profile-id` in the same folder is this install's name on the server. Leave it alone: if it's deleted while a turn is open, that conversation stays locked.

Messages sent from BT Dev can't change your roadmap or calendar yet. BT can save and look up memories there and open skills. Firefly keeps them, so they are the same ones every other chat uses. You can correct or delete a saved memory in Settings. BT can also draft a skill, or ask to delete one. Neither happens until you accept it in Inbox. Temporary chats get none of this.

To check the runtime in the app, open Developer → Diagnostics… in BT Dev and press **Test runtime**. It shows which CLIs it found and whether they're signed in. To run the Swift tests against the packaged copy too, run:

```sh
BT_COMPANION_DIR="$(make help | sed -n 's/^Artifacts: //p')/companion" make test FILTER=CompanionProcessTests
```

The first run downloads Python (24 MB) and any packages uv hasn't cached. Python's checksum is checked on every run. `manifest.json` in the result records where Python came from, the lock's hash and the installed size.

To check the packaging, run:

```sh
python3 -B -m unittest scripts.test_package_companion
```

It builds a runtime, moves it to a path with spaces and starts it with an empty home folder. It needs `uv`, and network access until the downloads are cached. `make test` doesn't include it.

When you change a provider package in `server/pyproject.toml`, change it in `server/companion/pyproject.toml` too and run `uv lock` in both folders. The packaging tests fail if the two locks disagree. The runtime has no `claude` or `codex` CLI inside.

## Relaunching

A failed build stops before anything launches. If that app is already running, `make run` asks before requesting a graceful quit. Without a terminal it refuses unless you pass `RELAUNCH=1`. It never force-kills: if it is still running 10 seconds after the quit request (an open save prompt, for example), the new build doesn't launch.

## Claude provider checks

Both commands run the real `claude` CLI on your plan, so run them by hand and never in CI. From `server/`:

```sh
uv run python scripts/smoke_provider.py claude   # or: ollama
BT_CLAUDE_MODEL=haiku PYTHONPATH=. uv run python scripts/record_claude_fixture.py --out tests/fixtures/claude/text.ndjson --scenario text
```

The smoke script uses a temporary database, sends one short prompt, and prints the provider status, reply, elapsed time and tools used. It exits 0 after a completed turn. The recorder's scenarios are `text`, `tool`, `approval_declined`, `interrupt`, `crash_mid_turn` and `resume`. It removes paths and account details; read the output, and run the check under [Codex provider checks](#codex-provider-checks) on `tests/fixtures/claude/`, before committing it. `usage_limit` is written by hand.

`tests/test_provider_contract.py` plays the same scenarios for Claude and Codex and expects the same behavior from both. A new provider has to pass it too.

Temporary chat runs only on Claude versions that passed `scripts/audit_temporary_chat.py`. After a Claude update, [run the audit](research/mac-11/temporary-chat-audit.md#allowing-a-new-claude-version) before allowing the new version.

## Codex provider checks

`BT_PROVIDER` (`claude` or `codex`, default `claude`) only picks the provider for new conversations. Each conversation stores its own, which the composer's switch or an "ask Codex …" / "ask Claude …" message changes.

BT drives the Codex CLI pinned at 0.175.0 through `codex app-server`. Install it with `npm install -g @openai/codex@0.175.0` and check `codex --version`. BT runs the app-server with `CODEX_HOME=<state dir>/codex-home`, beside the database, so the owner's `~/.codex` never loads into BT. The normal way to sign in is BT's settings window in the Mac app (Codex section). For recording before that works, sign in from a terminal in `server/`:

```sh
mkdir -m 700 -p codex-home && CODEX_HOME="$PWD/codex-home" codex login --device-auth
```

Both commands below run the real CLI on your ChatGPT plan, so run them by hand and never in CI. From `server/` (`PYTHONPATH=.` works around the hidden `.pth` files described in AGENTS.md):

```sh
BT_PROVIDER=codex PYTHONPATH=. uv run python scripts/smoke_provider.py codex
PYTHONPATH=. uv run python scripts/record_codex_fixture.py --out tests/fixtures/codex/text.ndjson --scenario text
```

Both serve BT in-process on a free loopback port so Codex can reach `/mcp`. The smoke script asks a question that needs `memory_search` and prints the tools used. The recorder's scenarios are `text`, `tool`, `approval_declined`, `resume` and `interrupt`. After a pin change, re-record all five, then check the scrub; this must print nothing:

```sh
grep -rEiho '[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}|https?://[^"]+|/Users/[^"]*|/home/[^"]*|Bearer [^"]+|\.local\b|"(userCode|verificationUrl|email|userId|accountId)": "[^<]' tests/fixtures/codex/ | sort -u
```

`usage_limit`, `crash_mid_turn` and `retry_then_complete` are written by hand from the schema (`codex app-server generate-json-schema`).

`codex_rpc.default_argv()` starts the app-server with plugins, browser use, computer use and image generation turned off. ChatGPT apps stay on: Codex runs them as a second MCP server, `codex_apps`, next to `bt`, and BT has no mail or calendar tools of its own. Codex lists its feature flags with `codex features list`.

## Focused tests

```sh
make test FILTER=ChatModelTests
make test SUITE=server FILTER=telemetry
make test SUITE=all
```

`FILTER` goes to Swift's `--filter`, pytest's `-k` and Node's `--test-name-pattern`. A filtered runner may select no tests if another runner in the requested suite has a match. The command fails when none of the runners select tests. Test failures and runner errors still stop the suite immediately.

The wrappers have their own tests. They run no real build, and the cleanup tests use throwaway folders:

```sh
python3 -B -m unittest scripts/test_dev.py scripts/test_clean_artifacts.py
```

## Artifacts and logs

Each checkout gets a stable folder at `/private/tmp/bt-dev-<uid>-<hash>/`, outside `~/Documents` to avoid the code-signing xattr problem. It holds `swift/` (test scratch), `bench/` (the benchmark's build), `derived-data-<mode>/`, `companion/`, `downloads/` and `logs/`. Builds are incremental and nothing is cleaned automatically.

Every command prints the path of its full log. Output also streams to the terminal unchanged. Logs are kept until you delete them and can contain app output.

## Cleaning up

```sh
make clean-artifacts                  # preview: paths and sizes, deletes nothing
make clean-artifacts APPLY=1          # delete them
make clean-artifacts VENV=1 APPLY=1   # delete server/.venv too
```

After deleting `server/.venv`, run `cd server && uv sync --python 3.14` before the next server command. `APPLY` and `VENV` count only on the command line, not as shell variables. The command needs macOS.

It covers this checkout only:

- `swift/`, `bench/`, `derived-data-<mode>/`, `companion/` and unfinished companion builds in the checkout's `/private/tmp` folder. Everything else there stays, including logs and the Python download.
- `apple/BTKit/.build`.
- Folders in `~/Library/Developer/Xcode/DerivedData` that Xcode recorded as built from this checkout. A custom Xcode location isn't searched.

It never touches app data, `bt-verify` runs (use `bt-verify down`), Claude scratchpads, or shared folders such as `/tmp/btkit-build`.

A path is skipped, with the reason, when it is a link, holds tracked files, was built for another checkout, or is in use. `make run`, `build`, `companion`, `test` and `server` hold a lock while they run, and so does `bt-verify` while it starts the app. Cleanup deletes nothing while one of them runs, and a command started during cleanup waits. For work started any other way, it checks which programs have files open in a path or name it in their arguments or environment. If it can't check, it deletes nothing.

If a deletion stops halfway, run it again. Clean a worktree before you remove it, because the command only knows the checkout it runs in.

## Diagnostics

Debug and profile builds add a Developer menu with **Diagnostics…** (⌥⌘I, the same key as Safari's Web Inspector). It records each chat turn without storing message text, tool arguments or tool results:

- Client timings: total turn time, time to first visible text, and how many text updates arrived.
- Module context sent with the message, in characters against the 2,000-character budget, and how many module snapshots didn't fit.
- Per model call, from the server: provider and model, input and output tokens, observed tokens per second, time to first output and first visible text, and context use against the configured limit.
- Time spent in BT's own code (frame decoding, delta handling, Markdown parsing, message building, scrolling, history loads, tool runs, approval waits), shown as latest, p95 and max over the last 128 samples.
- A timeline of the last 500 events and a list of the last 50 turns.

**Export JSONL…** writes the build info, turns, events and timing samples to a file. The **Instruments signposts** switch adds intervals for the timed operations to the os_signpost stream, so they line up with the SwiftUI, Hangs and Time Profiler instruments. Timings measure BT's work, not the time to draw a frame; use Instruments for drawing, hitches, CPU and memory.

Observed tokens per second is output tokens divided by the whole call's duration, which includes prompt processing and network time. It reads lower than the engine's generation speed.

### Context window

The server reports context use only when it knows the real limit. Set all three in `server/.env` (`server/.env.dev` for `make server`) to the values Ollama actually runs with (its `num_ctx`, not the model's advertised maximum):

```sh
BT_CONTEXT_LIMIT_PROVIDER=ollama
BT_CONTEXT_LIMIT_MODEL=qwen3:8b
BT_CONTEXT_LIMIT=8192
```

Calls to any other provider or model show the limit as unavailable.

### Wire format

The app opts in per message with `"diagnostics": true` and a UUID `turn_id`. The server then sends `metrics` frames during the turn and adds `turn_id` and `metrics` to `done` and `error`. Servers without diagnostics ignore the extra fields, and older apps never ask for them. When diagnostics are on, server error logs carry the turn ID and error type but not the exception message.

### Log categories

`make logs CATEGORY=<name>` filters on one of `chat`, `transport`, `tools`, `context` or `performance`. Server-side, each finished turn logs one `text_chat_metrics` line under `bt.telemetry`.
