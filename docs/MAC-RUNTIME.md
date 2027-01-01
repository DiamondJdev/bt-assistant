# The Mac app's runtime

BT Dev answers chats on the Mac instead of on the server. To do that it carries its own copy of BT's Python code, called the runtime or the companion. This page explains what the runtime is, what the models may do through it, and what happens when a connection drops. The installed BT doesn't use it yet.

For the reasons behind it, see [How BT works](DESIGN.md#on-the-mac).

## What it is

`make companion` builds the runtime: Python 3.14 for Apple silicon, the packages locked in `server/companion/uv.lock`, and `server/bt`. It leaves out the voice and local-model packages. The app therefore needs neither this repository nor an installed Python.

- Debug and profile builds copy the last `make companion` result into BT Dev and sign it there.
- Without one, BT Dev still builds, but it can't answer chats.
- Release builds never include it.
- After you edit Python code that the runtime uses, run `make companion` again before `make run`. Otherwise BT Dev keeps the old copy.

`CompanionProcess` in BTKit starts the runtime and always stops it, along with any process it started. The app and the runtime exchange one JSON object per line. `server/tests/fixtures/companion/v1.json` has examples, and both test suites read it.

## Sign-ins

The runtime runs the `claude` and `codex` installed on this Mac. It finds them on your login shell's `PATH`, then in the usual install folders. Nothing else from your shell or from BT's settings reaches it, API keys included.

- **Claude** uses your existing sign-in. If it's signed out, run `claude auth login` in Terminal. Its session files go in `~/.claude/projects`. BT doesn't load your Claude Code settings, skills or MCP servers.
- **Codex** has its own home in BT Dev's data folder, so your `~/.codex` stays out of BT. Sign in under **Settings › Providers**, on the Codex row under "On this Mac". The row under "On BT's server" signs in the server instead.

## What a chat may do

A chat with no folder has no shell, no file access and no ChatGPT apps. It can use only the tools that the app allows. `LocalToolDispatcher` in BTKit sorts them into three lists:

| List in the code | What a chat may do |
| --- | --- |
| `safeReads` | Read your calendar, focus status and stats, coding stats and sessions, a project's roadmap, earlier messages, and the server's memories, skills and schedules (`list_schedules`) |
| `proposals` | Draft a skill (`draft_skill`), ask to delete one (`propose_skill_deletion`), or draft a schedule or a change to one (`draft_schedule`). None of them happens until you accept it in Inbox |
| `saves` | Save a memory (`memory_write`), which you can correct or delete in Settings. Turn a schedule on, pause it or delete it (`set_schedule`) |

None of BT's other tools run there, so a chat in BT Dev can't change your roadmap or calendar yet. Temporary chats get no tools at all.

The app checks the turn, the permission and the arguments again each time a tool runs. The calendar tool also checks macOS's Calendar permission. A `claude` or `codex` that skips its own question still can't get past those checks.

The runtime itself holds no permissions. It sends each call to the app as a `tool_request` and waits up to 30 seconds for the `tool_result`. Claude calls the tools inside the runtime's process. Codex needs HTTP, so each Codex turn with tools gets a listener on `127.0.0.1` with its own port and token. Both stop working when the turn ends.

The runtime sets `BT_DIRECT`, which turns this mode on. Nothing else should.

## Chats that work in a folder

Picking a folder under the message box gives the chat Claude Code's or Codex's own file and command tools, in that folder. You choose how much it may do without asking:

| Mode | What it means |
| --- | --- |
| Read-only | It can look, and asks before anything changes |
| Auto-accept edits | It changes files in the folder without asking, and asks about some commands |
| Auto | It changes files in the folder without asking, and the provider's own reviewer checks its commands for you |
| Bypass permissions | It changes files and runs commands without asking, outside the folder too. The app makes you confirm this once for each folder |

`bt/llm/file_access.py` has the exact settings for each mode. `claude` or `codex` decides what needs an answer, and the runtime passes the question to the app as a `permission_request` with no time limit. You see it as a card in the chat and in Inbox, and as a notification while you're in another app. Stopping the turn or quitting BT answers no.

These chats use a second `codex app-server` process with the shell on, so the first one can keep it off.

**Always allow.** "Always allow in this project" saves the rule on the card for that provider and folder. The app keeps the rules in its preferences (`CommandRules.swift`) and sends them with each message. A rule you remove under **Settings › Permissions** stops counting from the next message. Claude gets the rules through its `settings` option. For Codex, the runtime compares the command with the rules itself, because a rule saved in Codex would count in every folder.

**Auto.** Claude's model list says which models have a reviewer (`supportsAutoMode`). Picking one that doesn't puts the chat back in Read-only. Codex can choose its own reviewer when none is named, so BT names you in every other mode.

**Extra questions from macOS.** `claude` and `codex` load your shell's startup files before they run a command. If the chat's folder or anything on your `PATH` is in Documents, Desktop or Downloads, macOS asks whether BT Dev may use that folder. The first command waits until you answer. A new build can ask again.

## Chat turns on this Mac

The server has to be up to start a turn, because it stores the conversation. `DirectTurnCoordinator` keeps one connection open to the server at `/runtime/v1/ws`. For each message it does three things:

1. It reserves the turn on the server.
2. It runs the turn with the model and reasoning level picked under the message box.
3. It sends the reply back to be saved.

A new conversation starts on the last model you picked, or on Claude's default. A model that the provider no longer offers is refused before the server stores anything.

If the provider you picked fails, BT says so and doesn't try the other one. After a usage limit, Chat offers to ask the other provider. Clicking that sends the same text again as a new turn, so the conversation shows it twice.

## After a crash or a lost connection

The app keeps each turn it is working on in its own file, `~/Library/Application Support/BT Dev/direct/turns/<request ID>.json`. The file holds the message and the reply, and only your macOS account can read it. BT deletes it once the server confirms the reply. After a lost connection or a crash, BT reads those files and asks the server about each one:

- A finished reply is sent again until the server confirms it.
- A turn that hadn't finished when BT quit is closed without a reply. BT never runs it again.
- A message that never arrived goes back in the composer.

You can't send anything new in that conversation until its turn is settled. If the server refuses the reply, that chat shows why, with **Try again** and **Discard reply**. Other chats go on.

A file that can't be read, or that belongs to another server or another copy of BT, stops no conversation. Every chat shows it until you discard it. BT from before December 27, 2026 kept one turn in `direct/pending-turn.json`. The app moves that file to `turns/` when it starts.

A chat's queued message waits in `direct/follow-ups.json`. It goes out only after a reply that was completed and saved. Stop, a failure or a restart pauses it until you send it, press Resume or send another message. When it goes out, its turn's file is written before it leaves this one. If BT quits in between, both have the same request ID, and BT keeps only the turn.

`profile-id` in the same folder is this install's name on the server. Leave it alone: if it's deleted while a turn is open, that conversation stays locked.

## What each provider can do

`bt/llm/capabilities.py` makes one record per host, profile, provider and CLI version: the models and what they take, whether compaction and reasoning summaries are supported, and how much of each usage limit is spent. Anything the CLI doesn't report is `null` or `"unknown"`. The Mac's runtime sends its record with the provider's status, and the model picker and Settings read it. The server returns records for its own subscriptions at `GET /providers/capabilities`, with `null` in place of a record while a provider is signed out. BT never merges the two hosts' records.

The Claude CLI doesn't say which models take images or send reasoning summaries, so `bt/llm/claude_models.json` does. A model that isn't in it gets text only. To add one, edit that file and update the server; the app doesn't need a new build. The server sends the list each time BT Dev connects, and BT Dev saves it as `companion/claude-models.json` in its data folder. The runtime uses that copy even when its built-in one is newer, so update the server first. Without a valid saved copy it uses the built-in one. To see an edit without a server, delete the saved copy and run `make companion`.

A usage reading is current for 5 minutes, or until its window resets, and stale after that. BT asks each CLI for usage when something needs the record, at most every 5 minutes (30 seconds after a failed read) unless you press **Refresh provider status**, and updates it from your own turns. Sending a message doesn't wait for a read when BT already has a reading. It never starts a turn to find out. For Claude it starts the CLI and sends `get_usage` through a private call in the Python SDK, which has no public one, so check that usage still shows after updating the SDK.

## Test the runtime

To check the runtime in the app, open Developer → Diagnostics… in BT Dev and press **Test runtime**. It shows which CLIs it found and whether they're signed in. To run the Swift tests against the packaged copy too, run:

```sh
BT_COMPANION_DIR="$(make help | sed -n 's/^Artifacts: //p')/companion" make test FILTER=CompanionProcessTests
```

The first run downloads Python (24 MB) and any packages uv hasn't cached. Python's checksum is checked on every run. `manifest.json` in the result records where Python came from, the lock's hash and the installed size.

### Test the packaging

From the repository root:

```sh
python3 -B -m unittest scripts.test_package_companion
```

It builds a runtime, moves it to a path with spaces and starts it with an empty home folder. It needs `uv`, and network access until the downloads are cached. `make test` doesn't include it.

### Change a provider package

When you change a provider package in `server/pyproject.toml`, change it in `server/companion/pyproject.toml` too and run `uv lock` in both folders. The packaging tests fail if the two locks disagree. The runtime has no `claude` or `codex` CLI inside.
