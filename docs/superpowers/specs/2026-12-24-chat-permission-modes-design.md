# Chat permission modes

Date: 2026-12-24. Status: approved 2026-12-24. Covers Chat 7 in [issues.md](../../issues.md).

The owner wants the permission modes that Claude Code and Codex have, in the row under Chat's message box. Today no Mac turn can read a file or run a command, so a mode would have nothing to control. This design gives Chat that access, working from a folder the owner picks.

## Decisions by the owner

- The modes are Read-only, Auto-accept edits, Auto and Bypass permissions.
- They control files and commands, using the tools built into each CLI.
- Each mode keeps the CLI's own settings. BT adds no sandbox, network or file rules. This replaces an earlier draft that kept Bypass permissions inside the folder and blocked the internet.
- T3 Code is the design inspiration.
- Calendar changes always need approval, temporary chats stay isolated, and skills and automations can't add permissions. Mac 11 already fixes these rules.

## Approaches

| Approach | For | Against |
| --- | --- | --- |
| A. The CLIs' own tools and sandboxes (chosen) | Closest to the CLIs, includes Auto, least to build | The two CLIs enforce the modes differently |
| B. BT's own file and command tools | One set of rules | Much more to build, and no Auto |

## What the owner sees

The layout follows T3 Code's composer. A permission button sits in the tray after the model and effort button. It shows an icon and the current mode, and opens a menu with a short description under each choice.

```text
┌──────────────────────────────────────────────────────┐
│ Message BT                                       (↑) │
└──────────────────────────────────────────────────────┘
  ✳ Opus 5.6 · High ⌄   🔒 Read-only · bt-assistant ⌄    ◔

  ┌──────────────────────────────────────────────┐
  │ ✓ Read-only                                  │
  │   Reads files. Asks before anything else.    │
  │   Auto-accept edits                          │
  │   Edits files. Asks before commands.         │
  │   Auto                                       │
  │   The provider's review approves routine     │
  │   commands and asks about the rest.          │
  │   Bypass permissions                         │
  │   Never asks. Can reach your whole Mac.      │
  │ ──────────────────────────────────────────── │
  │   Folder: bt-assistant                     › │
  └──────────────────────────────────────────────┘
```

- With no folder, the button says "No folder" and the menu offers "Choose a folder…". The modes are listed but disabled.
- New chats have no folder and start in Read-only. The mode and folder are saved per chat, on this Mac. A fork starts in Read-only with no folder.
- Changing either applies from the next message. The menu says so while a turn is running. Stop ends the running turn and its commands.
- ⇧⌘A opens the menu, as in T3 Code.
- A mode the provider can't run stays in the list, disabled, with the reason. If a switch of model makes the current mode unavailable, the chat drops to Read-only and says so.
- Bypass permissions uses the amber warning color in the tray for as long as it is on. The first time it's chosen in a folder, BT asks once to confirm.

### Approvals

A waiting command shows as a card in the conversation and in Inbox, using the wording in the Inbox mockup: "Allow this command?", the full command and its folder, then Deny, "Always allow in this project" and Allow once. The notification has Allow once and Deny. Typing a reply while a command waits denies it and sends the reply as the reason, as T3 Code does.

"Always allow" saves the rule the CLI proposes for that command, for that one folder. The card shows the rule first, because it can cover more than the one command. Saved rules are listed under Settings › Permissions with Remove. That page also gets the mockup's folder list and its "Ask every time" setting, which ignores the saved rules.

A request ends when its turn ends or BT quits. BT never runs it later.

## What each mode allows

These are the settings T3 Code passes to each CLI, except that Bypass permissions uses Codex's plain `never`.

| Mode | Edits | Commands | Claude Code | Codex |
| --- | --- | --- | --- | --- |
| Read-only | Ask | Ask | `default` | `read-only` sandbox, `untrusted` |
| Auto-accept edits | Yes | Claude asks. Codex runs them in its sandbox and asks to go beyond it | `acceptEdits` | `workspace-write` sandbox, `on-request` |
| Auto | Yes | The provider's review decides | `auto`; what it leaves open is asked | `workspace-write` sandbox, `on-request`, `auto_review`, which answers for the owner |
| Bypass permissions | Yes | Never ask | `bypassPermissions` | `danger-full-access`, `never` |

Claude runs commands that only read without asking in every mode. Codex 0.175.0 asks about every command under `untrusted`, even `cat`, so Read-only asks more often with Codex. Codex may also pick its own reviewer when none is named, so BT names the owner in every mode but Auto.

The two CLIs differ in ways the owner will notice:

- Claude Code has no command sandbox by default. An approved command can reach the internet and any file the owner can.
- Codex's sandbox blocks writes outside the folder and the internet, but lets commands read the whole home folder. Approving a request to go beyond the sandbox runs that command without it.
- In Bypass permissions, neither CLI has a sandbox. Commands can change any file the owner can, and use the internet.

## Rules that stay

1. **Calendar changes through BT's tools need approval in every mode.** A command in Bypass permissions doesn't use BT's tools, so BT can't stop one that changes Calendar another way. macOS may still ask.
2. **Temporary chats and Firefly jobs get no file or command access.** Send to Firefly never sends the folder.
3. **Skills and automations can't change the mode, the folder or the saved rules.** Neither can text in a file. BT declines a skill's script before Claude runs it, in every mode. With Codex, BT can only decline when Codex asks. From Auto-accept edits on it doesn't ask about commands that stay in its sandbox, so R9 has to be settled before skills are synced to the Mac.
4. **The owner's own CLI setup stays out of BT.** BT uses the CLIs' standard settings, not the hooks, rules and servers in `~/.claude`, `~/.codex` or the folder.

If the folder isn't a git repository, or has uncommitted changes, the menu says so before the owner turns on a mode that edits.

## How it works

The app stays in charge of access. `LocalToolDispatcher` keeps its lists for BT's own tools. A new `FileAccess` type holds the folder, mode and saved rules, and sends them with each turn. A turn without `FileAccess` runs as it does today, with no file or command tools.

- **Claude:** `setting_sources=[]` stays. The working folder is the chat's folder, `tools` gains the file and command tools, and `permission_mode` follows the table.
- **Codex:** the shell stays off in the process that serves ordinary chats. A chat with a folder uses a second `app-server` with the shell on, and each turn sends the sandbox and approval settings in the table.
- **Approvals:** the runtime sends a new `permission_request` frame to the app and waits. The 30-second limit on BT's tool calls doesn't apply. No answer, a lost connection or an unreadable answer counts as Deny.
- **Records:** a receipt keeps the kind of step and whether it was allowed, as other steps do. The folder path, command text and output stay on the Mac and out of the logs.

BT Dev gets this first. The installed BT runs in Apple's App Sandbox, which stops it starting the owner's CLIs, so it needs separate work.

## What has been tested

Claude Code 2.1.358 and Codex 0.175.0 ran against throwaway folders on December 24, 2026. Codex's `workspace-write` blocked writes outside the folder, changes to `.git/hooks` and the internet, and allowed reads outside it. Those runs used `codex sandbox` without a model. The Claude runs used a stricter sandbox than this design, so they don't cover it.

To check before the matching mode is turned on:

- Each mode asks when the table says it should, in real turns with both providers.
- `auto` and `auto_review` work with these accounts and each model offered. Where one doesn't, Auto is disabled with the reason.
- Deny, Stop, a lost connection and quitting BT all leave the command unrun or stopped.
- Commands left running are stopped when the turn ends.
- A chat without a folder, a temporary chat and a Firefly job still have no file or command tools.

## Build order

1. `FileAccess`, the folder picker, and Read-only with approvals in Chat.
2. Auto-accept edits, approvals in Inbox and notifications, and the Permissions page.
3. Auto and Bypass permissions.

Each step is its own pull request and needs a click-through in BT Dev with both providers.

## Not included

More than one folder per chat, file access on Firefly, scripts inside skills, and the installed BT. Linking a chat to a project's folder waits for Projects in Phase 3.
