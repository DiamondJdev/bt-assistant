# Several chats at once, and a queued follow-up

**Status:** Approved by the owner on December 27, 2026. This is the design for [step 7](../plans/2026-12-24-t3-code-adoption.md#7-several-chats-at-once-and-a-queued-follow-up) of the T3 Code plan, which tracks what is built.

**Goal:** BT Dev answers in several chats at the same time. Each chat can hold one follow-up that goes out when its reply is saved. A problem in one chat never holds up another.

**Not in this step:** more than one reply in the same conversation, more than one queued message, the installed BT (whose turns run on the server), and sending a message into a reply that's still running.

## Decided

1. **A follow-up that can't go out stays with its chat.** The plan said to put it back in the box, but Chat has one box for all conversations, so it could be sent to the wrong one. T3 Code keeps it in the thread too.
2. **Two chats may work in the same folder, with no warning.** Collisions are the owner's responsibility.
3. **The look follows T3 Code**, described below.
4. **No limit on how many chats run.**

## The look

Taken from T3 Code's source at `e4e601e6` (December 27, 2026) and pictures of its own components. Try it in the [prototype](../../../design/mac-11/chat/several-chats.html).

**The queued message** is the last thing in the conversation: a dashed, unfilled bubble on the right, with its buttons under it.

- **Send now** appears once no reply is running. ⇧⌘↵ does the same while the box is empty. With words in the box, that shortcut still sends them to Firefly. T3 also hides it when the provider can't take a message in the middle of a reply, which BT can't do.
- **The pencil** (⌥↑) opens the message in the box. The bubble turns blue and says "Editing in the box", with Cancel. The draft that was in the box comes back afterwards. The edit belongs to its chat, so another chat still shows the draft.
- **The X** removes it.

**When it pauses.** Stop, a failed reply and a restart pause it. The box's send button becomes Resume while the box is empty. A new message goes first, and the queued one follows it.

**The send button** shows what it will do: send, queue, update or resume. Stop stays beside it.

**The chat list** shows an icon and a word where the time normally is: Working, Approval, Failed or Done. Failed and Done are for replies that ended while another chat was open. They clear when the chat is opened, and aren't kept after a restart.

**Where BT differs from T3**

- One queued message instead of many, as the plan says. Trying to queue a second is refused.
- If the reply ends while the owner is editing the queued message, BT waits for the edit. T3 sends the original.
- Working isn't blue and Failed isn't red. Mac 11 keeps blue for things that can be pressed and red for deleting.
- Stop stays visible while the owner types. T3 replaces it with the queue button.
- The line under the last reply says why it ended. T3's bubble doesn't give a reason, and neither does BT's.

## What the prototypes showed

Measured on December 27, 2026, on the owner's Mac (24 GB) with Claude Code 2.1.358 and Codex 0.175.0. The scripts were throwaway.

| Question | Result |
| --- | --- |
| Can the runtime run several turns? | Yes, unchanged. Six real Haiku turns ran at once and all completed. Stopping one of two left the other to finish, and no process was left over. |
| How much memory? | About 80 MB for the runtime, plus 52 to 62 MB for each Claude turn: 137 MB for one, 193 MB for two, 315 MB for four, 413 MB for six. |
| And Codex? | One process holds every thread: 24 MB with one open, 30 MB with six. It was signed out, so no turn ran. |
| Do two chats in one folder lose work? | Not in one trial. Two chats each made six edits to the same file at once, and all 12 lines were there. Claude refused edits to a file that had changed since it read it, and read it again. A shell command has no such check. |
| Does the server need a change? | No. It already keeps one open turn per conversation and accepts finishes in any order. |
| Is today's recovery safe with several turns? | No. When a conversation is busy, `begin` cancels this Mac's open turn there. Run against the server's code, that cancelled a turn whose model was still answering, and the server then refused its reply. |
| Does the new recovery work? | In a model of it over the server's own code: finishing out of order, a restart with two unsaved replies and one cut off, a refusal in one chat while another went on, and a lost record all ended correctly. |

## Shape

### Options

- **A coordinator for each conversation.** Its code would hardly change, but each one would own a connection, a change feed and a list of deletions, which must stay single. A new conversation has no ID to file it under yet.
- **One coordinator with a dictionary for each field.** `record`, `active`, `runningID`, `cancelRequested`, `ownsRecord` and `isDelivering` would each be looked up by turn, and could disagree.
- **An object for each turn, and one coordinator for what is shared.** Chosen. Each piece of state has one owner, and `DirectTurnCoordinator.swift` (833 lines) gets smaller.

### Types

```swift
/// One message, from Send to the server's receipt. Owns its record on disk and what it shows.
@MainActor final class DirectTurn {
    enum Phase { case sending, running(turnID: String), unsaved, blocked(String) }
    let requestID: String
    private(set) var phase: Phase
    private(set) var record: PendingTurn
    private(set) var active: Active?      // text, steps and asks, as today
}

/// The connection, the change feed, commands, and every turn that isn't settled.
@MainActor final class DirectTurnCoordinator {
    private(set) var turns: [String: DirectTurn]              // by request ID
    func turn(in sessionID: String) -> DirectTurn?
    func send(_ message: OutgoingMessage) async throws -> Outcome
    func cancel(_ requestID: String) async
    func discard(_ requestID: String) async
}

/// Everything a turn needs, taken when it's sent, so nothing is read from the chat on screen.
struct OutgoingMessage {
    let requestID: String, sessionID: String?, branchID: String?
    let text: String, files: [ChatFile], choice: ModelChoice, access: FileAccess?, fork: DirectFork?
}

/// The one message that waits in a conversation.
struct FollowUp: Codable {
    let id: String                        // becomes the turn's request ID
    let sessionID: String
    let server: URL?                      // only this server's chats show or send it
    var branchID: String                  // the version with the last reply
    var text: String, files: [ChatFile]
    let provider: String, choice: ModelChoice?
    var isHeld: Bool                      // paused by Stop, a failure or a restart
    var edit: ChatDraft?                  // the owner's changes so far, which a restart keeps
}
```

`Phase` replaces `isSending`, `ownsRecord`, `isDelivering` and `runningID`. `ChatModel` keeps one observable `Reply` for each running turn, and what's on screen is looked up from it by conversation and branch. Opening a chat then has nothing to copy, and text arriving in one chat doesn't redraw another. The turn code moves out of `ChatModel.swift` (839 lines) into its own file.

### Rules

**Records.** Each turn is saved in `direct/turns/<request ID>.json`. At launch, an old `pending-turn.json` is moved there once.

**Settling.** On each connection, BT settles every leftover turn, one after another, because the connection carries one request at a time. A refusal marks that turn `blocked` and goes on to the next. A lost connection ends the pass, and the next connection starts it again.

**Blocking.** A blocked reply stops new messages in its own conversation only, and that chat shows Try again and Discard reply. The app has to check this itself: the server may consider the turn finished and accept a new one. A record that can't be read, or that belongs to another server, blocks nothing. It shows as a problem in Chat until it's discarded.

**A busy conversation.** `begin` cancels an open turn only when no entry in `turns` has it. Otherwise it answers "BT is still answering."

**Sending the follow-up.** It goes out only after a completed reply has its receipt. BT asks the server for the branch's length first, since a job's result may have arrived. It keeps the model picked when it was queued, uses the folder and mode the chat has when it goes out, and reads fresh calendar and focus context. In every other case it's held: a failure, Stop, an unsaved reply, a refusal or a restart. Send now, Resume or a new message releases it. While it's open for editing, it waits.

**No duplicates.** Follow-ups are saved in `direct/follow-ups.json`. When one goes out, its turn record is written before it's removed from there. If BT quits in between, both have the same ID at launch and the follow-up is dropped. `ComposerFiles.keepOnly` also has to keep the files of every record and follow-up.

**While BT asks permission.** Words in the box still mean no, and what to do instead, so nothing can be queued then.

**A new chat** can take a follow-up once the server has given it an ID, usually a moment after Send.

**Everything that asks "is BT busy?"** Only the conversation concerned counts, for Compact, editing, Ask again, Send to Firefly, Inbox replies and deleting a chat. Home can always start a new chat. Waiting questions become a list across chats, for Inbox, Home, the menu bar and notifications.

## Build order

One pull request each. The server and the runtime's Python stay as they are.

1. **Turns and recovery.** `DirectTurn`, a record for each turn, settling and the `begin` fix. Chat still sends one at a time, so nothing looks different.
2. **Several chats.** Replies by conversation in `ChatModel`, the list's statuses, Stop and Compact for each chat, and questions from several chats.
3. **The follow-up.** The queue, its file, the dashed bubble, editing in the box, and Resume.

## Proof

Write each test first and watch it fail.

- **Step 1:** two turns finishing out of order, a restart with two unsaved replies, a refusal in one chat while another runs, a live turn that a second `begin` leaves alone, moving the old file, and an unreadable record.
- **Step 2:** stopping one of two, questions waiting in two chats, deleting a chat while another answers, and opening a chat in the middle of its reply.
- **Step 3:** each way a follow-up is held and released, a reply that ends during an edit, changing chats during an edit, a quit between the two writes, its files after a restart, and a job's result arriving first.
- **In BT Dev, with real Claude turns:** three chats at once, a restart in the middle, and the UI check from `AGENTS.md`. Record the app's own memory, which the prototypes didn't measure.
- **Codex:** two real turns at once, after the owner signs it in on the Mac. Until then this stays unproven.
