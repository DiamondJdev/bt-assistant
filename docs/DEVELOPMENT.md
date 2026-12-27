# Development

How to build, run, test and debug BT. If you haven't run it yet, start with [Try it](../README.md#try-it).

Run every command here from the repository root unless it says otherwise.

## What you need

| For | Install |
| --- | --- |
| Everything | `make` and `python3` |
| The server | [uv](https://docs.astral.sh/uv/), then once: `cd server && uv sync --python 3.14` |
| Server and extension tests | Node.js |
| The Mac app | macOS on Apple silicon and the full Xcode. `xcode-select -p` must point at it |
| `make companion` | Python 3.12 or later, `uv` and `git`. macOS's own `python3` is too old, so name another with `PYTHON=/path/to/python3` |

## Everyday commands

| Command | What it does |
| --- | --- |
| `make run` | Builds the diagnostic Debug app, then launches that exact `BT Dev.app`. `make` alone does the same. |
| `make build MODE=profile` | Builds without launching. Modes are `debug` (default), `profile` and `release`. |
| `make companion` | Packages the Mac app's text-only Python runtime into this checkout's artifact folder. See [The Mac app's runtime](MAC-RUNTIME.md). |
| `make test` | Runs the BTKit Swift tests. `SUITE=server` runs Python and server Node tests; `SUITE=all` adds the VS Code extension. |
| `make bench` | Measures the Mac 11 window's main-thread time in an optimized build, with a fake server and model. Prints the median, lowest and highest of 5 rounds (`ROUNDS=9` for more). Run it alone, because other work changes the numbers. |
| `make server` | Runs the development server that BT Dev talks to, on port 8081, until you press Control-C. |
| `make logs CATEGORY=chat` | Streams BT's unified logs. Leave out `CATEGORY` to see every category. |
| `make clean-artifacts` | Shows what this checkout's builds take up, and deletes it with `APPLY=1`. See [Cleaning up](#cleaning-up). |
| `make help` | Lists the commands and this checkout's artifact folder. |

A usual session has `make server` in one terminal and `make run` in another. After you change Python code, restart `make server`. If the Mac app's runtime uses that code too, run `make companion` before the next `make run`.

The commands never install packages into the project, write `.env` files or change the app's server address. `make companion` downloads into its own folder.

## Test

`make test` runs the Swift tests. These run part of a suite, or all of them:

```sh
make test FILTER=ChatModelTests
make test SUITE=server FILTER=telemetry
make test SUITE=all
```

`FILTER` goes to Swift's `--filter`, pytest's `-k` and Node's `--test-name-pattern`. When a suite uses several of them, the filter has to match in only one. If it matches nowhere, the command fails. The first failure stops the suite.

The wrappers have their own tests. They run no real build, and the cleanup tests use throwaway folders:

```sh
python3 -B -m unittest scripts/test_dev.py scripts/test_clean_artifacts.py
```

`make test` leaves out one slow check, for the Mac app's [packaged runtime](MAC-RUNTIME.md#test-the-packaging). The checks that use the real `claude` and `codex` are in [Provider checks](PROVIDER-CHECKS.md).

### On GitHub

GitHub runs the server, Swift and packaging tests on `main` and on pull requests (`.github/workflows/checks.yml`). A pull request runs only the suites its files can affect, as `scripts/ci_changes.py` decides. Update that script when a test starts to read a file from another part of the repository.

GitHub can't sign in to a provider and doesn't open BT Dev. The checks by hand in [AGENTS.md](../AGENTS.md#before-a-pull-request) still apply.

## Build modes

| Mode | App | Xcode configuration | Diagnostics | Use it for |
| --- | --- | --- | --- | --- |
| `debug` | BT Dev | Debug | Yes | Everyday work. `make run` uses it. |
| `profile` | BT Dev | Release, plus `-DBT_DIAGNOSTICS` | Yes | Instruments and timing numbers you can trust. |
| `release` | BT | Release | No | Checking what users get. |

Each mode builds into its own derived-data folder, so switching modes never overwrites another mode's app. Every build stamps the current commit SHA and mode into the app's Info.plist (`BTBuildSHA`, `BTBuildMode`), and the Diagnostics window shows them. Uncommitted edits are built but don't change the SHA.

Running from Xcode's Run button uses Debug, so it opens BT Dev with diagnostics. Xcode's Profile action uses plain Release; for Instruments, build with `make build MODE=profile` and choose that app as the target.

## BT Dev

Debug and profile builds are a separate app, BT Dev (`com.diamondjdev.bt.dev`), which can run beside the installed BT:

- It has no app sandbox, so its runtime can run the `claude` and `codex` you installed. BT Dev and those CLIs can reach any file your account can. The installed BT keeps its sandbox.
- Its data store and coding inbox are in `~/Library/Application Support/BT Dev`, so it starts empty and never opens the installed BT's store.
- It talks to `http://127.0.0.1:8081` and refuses any server that isn't on this Mac until you turn on "Allow a server that isn't on this Mac" in Settings.
- It reads your real calendars but can't change them.
- It leaves ⌃⌥Space to the installed BT and never controls Music.
- It shows the Mac 11 window. Release builds keep the older Sand Grid design until Mac 11 replaces it.
- Home changes at 5 AM, noon and 5 PM. To see it at another time, quit BT Dev and reopen it with `-BTNow` and an ISO 8601 time: `open "BT Dev.app" --args -BTNow 2026-12-22T20:00:00-06:00`. The focus timer keeps real time.

The app stops at launch if its bundle ID and build mode disagree.

`make server` starts a server with its own state in `~/.bt-dev` (database, memory, and Claude and Codex working folders). It reads `server/.env.dev` and never `server/.env`; copy over the settings you want, but not `BT_DB_PATH`, which would move the database out of `~/.bt-dev`. The Claude CLI still uses your normal sign-in and home folder.

BT Dev doesn't ask for Calendar access at launch. Choose **Allow access…** under **Settings › Services**. A rebuild that changes the app also changes its signature, so macOS forgets the answer and you do it again. Until then BT Dev says the calendar isn't connected.

### Verification copies

`.agents/skills/verify-bt/scripts/bt-verify up` runs a copy of this checkout's BT Dev beside your own, for agents to test with. The copy is called BT Verify. Its bundle ID is `com.diamondjdev.bt.dev.verify-<checkout>`, which gives it its own preferences and data folder (`RuntimeProfile.swift`), and it uses its own server on a free port. `bt-verify down` stops both and deletes their data. The [skill](../.agents/skills/verify-bt/SKILL.md) has the commands.

## Relaunching

A failed build stops before anything launches. If that app is already running, `make run` asks before requesting a graceful quit. Without a terminal it refuses unless you pass `RELAUNCH=1`. It never force-kills: if it is still running 10 seconds after the quit request (an open save prompt, for example), the new build doesn't launch.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| `No module named 'bt'` | macOS hid some files in the Python environment, and Python 3.14 skips hidden ones. `make server` and `make test` fix it. For `uv run bt`, run `chflags nohidden .venv/lib/python*/site-packages/*.pth` from `server/` |
| `swift test` stops with "detritus not allowed" | macOS adds file attributes under `~/Documents` that break code signing. Use `make test`, which builds elsewhere |
| BT Dev says its runtime is missing | Run `make companion`, then `make run` |
| BT Dev says the calendar isn't connected | Open **Settings › Services** in BT Dev and choose **Allow access…**. You do this again after a rebuild |
| `uv sync` fails to find a wheel for `ctranslate2` | uv picked a Python that is too new. Use `uv sync --python 3.14` |
| BT refuses to start and names an API key | Run `unset` on that variable. BT uses subscriptions only |

## Artifacts and logs

Each checkout builds into its own folder, `/private/tmp/bt-dev-<uid>-<hash>/`. It is outside `~/Documents`, where macOS adds file attributes that break code signing. It holds `swift/` (test scratch), `bench/` (the benchmark's build), `derived-data-<mode>/`, `companion/`, `downloads/` and `logs/`. Builds are incremental and nothing is cleaned automatically.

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

`make logs CATEGORY=<name>` shows one category. Chat uses `chat`, `transport`, `tools`, `context` and `performance`. The rest of the app uses `Runtime`, `Coding`, `Pomodoro`, `SavedPlans`, `Music` and `Hotkey`. Capitals matter. Server-side, each finished turn logs one `text_chat_metrics` line under `bt.telemetry`.

## Login item

**Launch BT at login** in BT's Settings adds BT to macOS's login items. macOS owns that list. If you turn the item off in System Settings, BT shows it the next time its Settings opens or comes to the front. **Remove Login Item** takes it off the list and **Open Login Items** opens the list itself.

When macOS starts BT at login, the window stays closed and the menu bar item is there. The Dock icon and **Open BT** open the window. The runtime starts only when it's needed. The installed BT asks for Calendar and Music access when the window first opens.

To try this with a throwaway build of BT Dev, launch it with `-BTLoginTrial YES` and turn on **Launch BT at login** under **Settings › General**. Remove the login item in System Settings before you delete that build.

## Check a release build

`scripts/check_mac_release.py` checks a built `BT.app` against a version tag, such as `v0.1.0`. It confirms the tag is on `main`, reads the app's version, mode and bundle ID, and verifies its signatures without opening it. The [release check](research/mac-11/phase-1-inventory.md#local-release-check) lists the arguments. Build from a clean checkout of the tagged commit.

No build passes yet, because a release build has no runtime inside. Release builds also have only a local, ad hoc signature. Signing for distribution is on the [roadmap](ROADMAP.md#6-mac-11-phase-6-cutover-and-trial).
