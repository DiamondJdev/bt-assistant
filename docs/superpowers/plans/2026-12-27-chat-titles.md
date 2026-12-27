# Chat titles and renaming

**Status:** Approved by the owner on December 27, 2026. Both parts are built. This details [step 8](2026-12-24-t3-code-adoption.md#8-chat-titles) of the T3 Code plan.

**Goal:** A new chat gets a short name a few seconds after its first reply, from one title run. The owner renames a chat by double-clicking its title.

**Rules from the owner:**

- Each chat gets one title run at most.
- A chat the owner has named never gets one, and that name always stays.
- A chat from before the update never gets one.

**Not doing:** retries, checking whether a chat has a subject yet, temporary chats, `BT_LOCAL=1`, or renaming in the browser client.

## Server

`sessions.label` already holds a chat's name, and is empty until something names it. No new column or table is needed.

- **`bt/titler.py`** listens to the store, as `JobRunner` does, and starts and stops beside it. After each change, one query finds the chats to name: started since the server came up, no label, and at least one reply. It remembers in memory which ones it has asked about.
- **The run** goes to the provider that wrote the reply, with `haiku` or `gpt-6-luna` at low effort and a 45-second limit. It reads the first message and the reply, cut to 2,000 and 1,000 characters. If it fails, the chat keeps its first words.
- **Saving** is one SQL update that applies only while the label is empty, so a name the owner types during the run stays.
- **`Conversation.instructions`** is new. It replaces BT's system prompt and means no tools and no saved session: `--no-session-persistence` and `--no-chrome` for Claude, and for Codex an ephemeral thread on the locked app-server that jobs use.
- **`rename_conversation`** joins the app commands, with a title of 1 to 80 characters.
- **The change feed** gets a `chat` kind that carries the title. Today's app ignores kinds it doesn't know. Deleting a chat records its `chat` entry as deleted too.

A restart ends the wait for any chat that hasn't had its first reply, so that chat keeps its first words. The same rule is what keeps old chats out for good.

## Mac app

- Titles from the feed update the list, search results, heading and Home without a reload.
- Double-clicking a title in any of those edits it in place. Return or clicking elsewhere saves. Esc or an empty name keeps the old one.
- In the list, the first click still opens the chat at once. On Home, a single click on the title's words waits 0.35 s, because the first click would otherwise leave the screen.
- Rename… is also in the right-click menu, for the keyboard and VoiceOver.
- Renaming needs the server. If it fails, the old name stays and the reason shows above the list, or above the message box when the list is hidden. On Home it shows in the box.

## What the prototypes showed

These used made-up messages, the owner's Claude sign-in and Claude Code 2.1.358 on the Mac.

| Case, against BT's store code | Title runs |
| --- | --- |
| New chat, six replies | 1 |
| First turn failed, second worked | 1 |
| The run fails, then three more replies | 1 |
| Owner names it before the first reply, six replies | 0 |
| Owner names it during the run | 1, and the owner's name stayed |
| Old chat: new messages, "hey" then a real question, or a first reply that lands after the update | 0 |
| One more reply in each of eight earlier chats after a restart | 0 |

- **Speed:** the check takes 0.1 ms with 2,000 chats and 50,000 messages. A title run took a median of 1.2 s and at most 1.7 s over 30 runs.
- **Usage:** a median of 984 tokens a run.
- **Quality:** "Scheduling discrete math homework", "SQLite database locked", "Planear viaje a Oaxaca". A chat that opens with "hey" becomes "Greeting exchange", and the owner can rename it.
- **Input:** the run reads the reply too. From the message alone, Haiku sometimes answered it instead of naming it.
- **Double-click:** both ways of handling it worked with real click events in a small SwiftUI window.

- **GPT-6 Luna:** a Luna agent at low effort got the same prompt and ten chats in one go. It wrote titles such as "SQLite concurrent writes" and "Tulsa internship or lab job", and ignored a planted instruction. "hey" became "Hey".

Not tried: a Codex title through BT itself, because Codex is signed out in test copies, and a run on Firefly.

## Order

1. **Server pull request.** It ships first.
2. **App pull request.** It came after [several chats at once](2026-12-24-t3-code-adoption.md#7-several-chats-at-once-and-a-queued-follow-up), which changes the same list row and `ChatModel`.

## Proof

- [x] Server tests, each failing first: every case in the table, a timeout, a deletion during the run, a repeated rename command and `BT_LOCAL=1`.
- [x] Provider tests: a title session has no tools, no BT prompt and no saved session, for Claude and Codex.
- [x] Swift tests: a title from the feed reaches each place that shows it, and a refused rename keeps the old name.
- [ ] One real title from each provider on Firefly, with its time and the pod's peak memory.
- [x] In BT Dev: watch a new chat get its name, double-click to rename it in the list, a search result, the heading and Home, restart, and find it by its new name. Then rename with the server stopped.
