# BT verification map

One file per part of BT Dev that the owner uses. Read this page, then the file for what you're checking. `$B` is `.agents/skills/verify-bt/scripts/bt-verify`.

## Starting point

- `$B up` has passed, so `doctor` is all `ok`. A new run has no chats, pitches, projects or memories.
- The app is on Home, and Claude is signed in through the owner's normal sign-in. Codex is signed out.
- Calendar isn't connected. See [Not covered](#not-covered).
- `$B seed pitch "Prefers window seats"` puts one approval in Inbox. `$B seed coding my-project` adds an hour of coding. Both arrive the way an outside agent and the VS Code extension send them.

## Conventions

- Commands are literal. Names in quotes are accessibility names, which change with the wording in the app. If one is missing, run `$B ui tree` and correct this map.
- Go to a screen with its tab: Home, Inbox, Chat, Calendar, Focus or Projects. The Inbox tab's name includes its count, so use `"Inbox"` on an empty Inbox and `"Inbox,"` otherwise.
- After each change, check the screen and then a second place: the database, a file, or another screen.
- Report a step you couldn't do with the command you tried and what was missing. Don't replace it with an easier one.

## Features

- [Home](home.md): the greeting, suggested step, glance boxes and message box, at each time of day.
- [Chat](chat.md): sending, follow-ups, models, files, folder permissions, temporary chat, and recovery after a restart.
- [Inbox](inbox.md): approvals and pitches from outside agents.
- [Settings and memory](settings.md): every section, saved memories and provider status.
- [Projects](projects.md): coding activity from the editor.

## Not covered

- Calendar with events. macOS asks for access again for each new copy, and only the owner can answer. Ask them to click Allow when a change needs it. Without it you can check only the "Calendar isn't connected" states.
- Turns through Codex, voice, jobs sent to Firefly, the menu bar glance and notifications have no steps here yet.
- Focus still uses its old Sand Grid design. It has no steps here yet.
