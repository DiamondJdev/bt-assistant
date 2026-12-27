---
name: verify-bt
description: Run, drive, debug and profile BT Dev, the BT Mac app, and its test server in an isolated copy. Use to prove a change works in the real app, check UI against the mockups, reproduce a bug, take screenshots, read logs, record Instruments traces, or look for leaks and hangs. Required before a BT pull request.
---

# Verify BT

`scripts/bt-verify` starts a renamed copy of this checkout's BT Dev and its own test server, then clicks, types and takes screenshots through macOS Accessibility. The copy has its own bundle ID, data, preferences, database and port. It never touches the installed BT, the owner's BT Dev or `~/.bt-dev`, and two checkouts can each have one running.

Run commands from the repository root. The examples use:

```sh
B=.agents/skills/verify-bt/scripts/bt-verify
```

## Launch

```sh
(cd server && uv sync --python 3.14)   # once per worktree
$B up --build                          # runtime, build, server, app; about a minute the first time
```

`up` returns once the window has drawn and `doctor` has passed. The app opens behind the owner's windows.

| Option | Use |
| --- | --- |
| `--mode profile` | Optimized build. Use it for any number you report. |
| `--now 2026-12-22T09:00:00-06:00` | Home at another time of day. |
| `--signed-out` | An app where neither provider is signed in. The server keeps its Claude sign-in. |
| `--front` | Opens in front, for hitch traces and keyboard work. |

After an edit, run `make build` (add `MODE=profile` for a profile run, and run `make companion` first if you changed `server/bt`), then `$B restart app`, `server` or `both`. The data stays, so `restart` in the middle of a turn also tests recovery.

Turns are real and use the owner's Claude plan. Pick Haiku unless the model matters, and keep prompts short. Codex is signed out in the copy, and only the owner can sign it in, so say so when a change needs a Codex turn.

## Doctor

`$B doctor` changes nothing. It checks that the app runs and answers Accessibility, the build matches `HEAD` and includes your edits, this run's server holds the port, and the server is ready. Run it first when anything looks off. If it reports missing Accessibility or Screen Recording access, ask the owner to allow the app that runs you.

## Drive

```sh
$B ui tree [TEXT]                 # elements of the focused window, or only lines containing TEXT
$B ui press "New chat"            # by accessibility name: exact, then prefix, then containing
$B ui set "Message BT" "Hello"
$B ui press Send --role Button
$B ui wait '"Stop"' gone --timeout 60
$B ui menu "BT Verify" "Settings…"
$B ui shot "$($B info evidence)/chat.png"
```

- A name that matches several elements fails and lists them. Add `--role Button` or `--index 1`. Never guess.
- `--window "BT Diagnostics"` picks a window by its exact title. The titles are `BT`, `BT Verify Settings` and `BT Diagnostics`. Without it, commands use the focused window.
- `wait TEXT` and `tree TEXT` search whole lines, so `'="4417"'` matches a value and `'"Stop"'` a label. Waiting for words you just typed matches your own message.
- `shot` includes an open popover, but only while BT's Space is showing. If it fails, run `ui front` first.
- `press NAME --action AXShowMenu` runs another accessibility action. A failure lists the ones the element has.
- `resize 1000 700` checks the narrow layout. `windows` lists windows.
- Prefer `menu` to `key`. Keys need BT in front, which interrupts the owner: `ui front`, then `ui key cmd+n`. Keep it short.

Look at every screenshot you take. The tree can't show spacing, color or clipping.

To choose a file or folder in a panel:

```sh
$B ui front; $B ui key cmd+shift+g; $B ui wait "Go to:"
$B ui set "" /path/to/file --role TextField --index 0
$B ui key return; $B ui press Open --role Button   # Choose, for a folder
```

[features/README.md](features/README.md) has the steps for each screen. For logs, the database, traces, memory and the debugger, read [references/debugging.md](references/debugging.md).

## Browser client and developer dashboard

The run's server has the browser client at `$($B info url)/` and the dashboard at `/dev`. Use your own browser tools on them. Voice isn't set up here: it needs `BT_LOCAL=1`, Ollama and the speech models.

## Evidence

Save it in `$($B info evidence)`. `down` keeps that folder, but macOS clears `/private/tmp` on restart, so attach what the pull request needs before then.

- Use the path the owner would, starting from Home. The database and server routes confirm a result; they don't replace the click.
- Capture the action and what it changed. Check the stored side too: `sqlite3 -readonly "$($B info db)"`, or the file that was written.
- Compare each screenshot with its mockup in `design/mac-11/` and with the neighboring screens.
- List what you didn't try. `AGENTS.md` has the full list for UI changes.

## Clean up

```sh
$B down          # stops this run, deletes its data and keeps the evidence
$B down --keep   # keeps the data, for a later `up`
```

Always finish with `down`, after a failure too. Never quit BT by name: the owner may have their own open. If `down` says something is still running, look at that process before you stop it.

`down` leaves the builds. `make clean-artifacts` previews those, and skips them while a run is up.
