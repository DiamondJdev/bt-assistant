# Chat permission modes plan

**Goal:** Give a chat file and command access from a folder the owner picks, starting with Read-only.

**Spec:** [Chat permission modes](../specs/2026-12-24-chat-permission-modes-design.md), approved 2026-12-24.

**How it's built:** in one session, test first, one pull request per part. This file covers part 1. Parts 2 and 3 get their steps when part 1 has merged, because they depend on what its live checks show.

## Rules for every task

- A turn without `files` in its start frame has no file or command tools.
- `setting_sources=[]` stays. Codex runs with BT's own `CODEX_HOME` and doesn't read `AGENTS.md` or `.codex` in the folder.
- No answer, a lost connection or an unreadable answer is Deny.
- Commands, paths and file text never reach the logs, Firefly or a receipt.
- Temporary chats and Firefly jobs never get `files`.

## Names used throughout

- Start and compact frames: `"files": {"folder": "/absolute/path", "mode": "read-only"}`
- To the app: `permission_request`, with its own id and `{turn, kind, title, text}`. `kind` is `command`, `edit`, `read` or `other`.
- To the runtime: `permission_result`, with that id and `{allow, reason?}`
- Activity: `{"step": "file", "kind": "command", "worked": true}`
- Python: `FileAccess(folder, mode)`, `Ask(kind, title, text)`, `Reply(allow, reason)`, `TurnIO.ask`, `Conversation.files`, `FileStep(kind, worked)`
- Swift: `PermissionMode`, `FileAccess`, `FileAccessStore`, `PermissionAsk`, `DirectRuntime.answerPermission(id:allow:reason:)`

## Part 1: Read-only

### Task 1: The runtime

Files: `server/bt/llm/provider.py`, `claude.py`, `codex.py`, `codex_rpc.py`, `server/bt/companion/direct.py`, `tools.py`, `wire.py`. Tests: `server/tests/test_companion_files.py`.

- [x] A frame with a missing, relative or non-folder path, an unknown mode, or `files` on a temporary chat is refused as `invalid`.
- [x] Claude gets `Read`, `Glob`, `Grep`, `Edit`, `Write` and `Bash`, the folder as its working folder and `default` mode. Without `files` it gets no built-in tools, as now.
- [x] Codex starts the thread on the second `app-server`, with the folder, `read-only` and `untrusted`. The first `app-server` keeps its shell off.
- [x] A question reaches the app and waits longer than a tool call may. Allow runs it. Deny passes the reason on. The end of the turn denies it.
- [x] A command that reaches the skills folder is declined without asking.
- [x] Compaction uses the chat's folder, because Claude keeps sessions by folder.

### Task 2: The app's side of a turn

Files: `Runtime/FileAccess.swift` (new), `RuntimeFrame.swift`, `CompanionService.swift`, `DirectTurnCoordinator.swift`, `TurnActivity.swift`, `Chat/ChatModel.swift`, `Chat/ChatPermissions.swift` (new). Tests: `ChatPermissionTests.swift`.

- [x] The folder and mode are kept per chat on this Mac. A new chat keeps its pick once it gets an id. Another chat, a new chat and a fork start with none.
- [x] A folder that is gone is refused before Firefly stores the message.
- [x] A question shows on its own chat. Allow and Deny answer it once. Stop denies it.
- [x] A message sent while a question waits denies it with that text as the reason.

### Task 3: What the owner sees

Files: `Screens/Chat/PermissionControls.swift` (new), `ConversationComposer.swift`, `Mac11Chat.swift`, `ChatActivityView.swift`.

- [x] The tray button, its menu and ⇧⌘A.
- [x] The card: the question, the whole command or change, the folder, then Deny and Allow once.
- [x] Modes that aren't built yet don't appear.

### Task 4: Live checks in BT Dev

- [x] With both providers: read a file, allow and deny a command and an edit, reply instead of answering, Stop while a question waits, quit BT while one waits, and restart.
- [x] A chat with no folder and a temporary chat can't read a file.
- [x] A command still running is gone after Stop.
- [x] Compare with T3 Code's composer, the Inbox approval card in `design/mac-11/inbox/inbox.html` and the neighboring screens.

## Part 2: Auto-accept edits

Probed on 2026-12-24 with Claude Code 2.1.358 and Codex 0.175.0:

- Claude suggests a Bash rule such as `git add *`. A rule passed in `settings` is honored with `setting_sources=[]`, and doesn't cover the rest of a chained command.
- Codex proposes a command prefix. Its own "always" saves the prefix for every folder, so BT keeps the rule and answers for that folder itself.
- With one runtime and one Codex thread, going back to Read-only makes the next edit ask again.

### Names added

- Mode: `accept-edits`. Start and compact frames may add `"rules": ["git add *"]` to `files`, only for the provider that runs the turn.
- `permission_request` adds `rule`: what "Always allow" would save, or an empty string when it isn't offered.
- Python: `FileAccess.rules`, `Ask.rule`, `claude_rule(suggestions)`, `codex_rule(params)`, `codex_allows(params, rules)`
- Swift: `PermissionMode.acceptEdits`, `CommandRule(provider, folder, rule)`, `CommandRules`

### Task 5: The runtime

- [x] Both providers get the mode's settings from the spec's table, and the folder note says what is asked.
- [x] A rule is offered only when every suggestion is one Bash rule with content. A Codex command with shell operators or a network request offers none.
- [x] Claude gets saved rules through `settings`. A Codex command that matches one runs without asking.
- [x] A skill's script is declined whatever the saved rules say: a hook for Claude, and before the rules are compared for Codex.

### Task 6: The app's side

- [x] Rules are kept per provider and folder on this Mac, and sent only when Settings says "Ask unless always allowed".
- [x] "Always allow" saves the rule on the card and allows the command once. Remove takes effect on the next message.
- [x] A waiting question shows in Inbox under All and Approvals, and counts as waiting.
- [x] A notification when BT isn't in front. It offers "Allow once" only when it shows the whole command.

### Task 7: What the owner sees

- [x] The mode in the menu, with a line when the folder isn't a git repository or has uncommitted changes.
- [x] The card names the rule, then Deny, "Always allow in this project" and Allow once.
- [x] Settings › Permissions: the locked rules, "Ask every time", the saved rules and the folders, as in `settings.html`.

### Task 8: Live checks in BT Dev

- [x] With both providers: an edit without a card, a command that asks, "Always allow", the same command again without a card, Remove, and the card back. (With Codex, the card after Remove was checked through the bundled runtime.)
- [x] Back to Read-only: the next edit asks. (Codex through the bundled runtime.)
- [x] Inbox and Settings › Permissions against their mockups.
- [x] The notification. The owner tried it on 2026-12-24. Its Deny button is covered by tests only.

## Part 3: Auto and Bypass permissions

Tried on 2026-12-24 with Claude Code 2.1.358 and Codex 0.175.0, through the bundled runtime:

- Claude lists `supportsAutoMode` for each model and leaves it out for Haiku 4.5, which then asks as in Read-only. Codex says nothing per model.
- In Auto, neither provider asked about an edit, `git add`, `curl` or a force push the message asked for. No reviewer refused anything, so how a refusal looks has only been tested with made-up events.
- In Bypass permissions both wrote outside the folder without asking. Claude's skill script was declined; Codex ran it.
- Going back to Read-only made the next command ask with both.

### Task 9: The runtime

- [x] Modes `auto` and `bypass`, with the spec's settings for each CLI and the owner named as Codex's reviewer in the other modes.
- [x] The capability record says whether a model has Auto.
- [x] A command Codex's reviewer refuses shows as a step that didn't work.

### Task 10: The app

- [x] Both modes in the menu. Auto is disabled with the reason, and a chat in Auto drops to Read-only with a notice when its model can't run it.
- [x] Bypass permissions asks once in each folder and turns the chip amber. Removing the folder in Settings forgets the answer.

### Task 11: Live checks in BT Dev

- [x] With both providers: Auto runs a command without a card, and Bypass permissions writes outside the folder without one.
- [x] The confirmation appears once, Cancel changes nothing, and the chip is amber until the mode changes.
- [x] Switching to Haiku 4.5 in Auto drops to Read-only and says so.

## Most likely to go wrong

- The app quits or the pipe breaks while a question waits. The command must not run.
- Two questions arrive together. Each needs its own answer.
- The folder is renamed or on a disk that isn't connected.
- A chat's folder changes, so Claude can't resume its session. The history is sent instead.
- A command is very long or has many lines. The card shows all of it before Allow.
