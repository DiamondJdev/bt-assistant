# Adopting T3 Code's ideas

**Status:** The owner approved the list on December 24, 2026. Steps 1 to 5 are built, apart from their unticked checks; steps 6 to 9 aren't started. The owner settled the scheduler's [open questions](#6-scheduler) the same day.

**Goal:** Bring over the parts of [T3 Code](https://github.com/pingdotgg/t3code) that BT lacks. This plan comes from a review of T3 Code at `0401315` and BT at `7b112e0`.

T3 Code is TypeScript and BT is Python and Swift, so BT takes the ideas and writes its own code. If a file is ever copied, keep T3's MIT notice with it. BT leaves out T3's event-sourced store, cloud relay and git checkpoints, which solve problems a single-user assistant doesn't have.

**References:** [Roadmap](../../ROADMAP.md), [Phase 2 plan](2026-12-22-mac-11-phase-2.md), [architecture](../specs/2026-12-20-mac-11-architecture.md) and [R3 monitoring](../../research/mac-11/r3-monitoring.md)

## Order

Each row is at least one pull request.

| Step | Phase | Waits for |
| --- | --- | --- |
| 1. PR checks | Any | Nothing |
| 2. Search and older chats | 2 | Nothing |
| 3. Saved steps | 2 | The server ships before the app |
| 4. Model support as data | 2 | Nothing |
| 5. One provider contract suite | 2 | Nothing |
| 6. Scheduler | 5, built early | Nothing |
| 7. Several chats at once, and a queued follow-up | 2 | Auto-accept edits, which changes the same Swift files |
| 8. Chat titles | 2 | Step 4 |
| 9. Replies that outlive a dropped connection | Mac 12 | Needed before the iPhone app |

Steps 2, 3, 7 and 8 change screens, so they need the UI check in `AGENTS.md`.

## 1. PR checks

A GitHub Actions workflow runs the existing commands on every pull request and on `main`: the server suite on Linux, and the Swift and companion packaging suites on macOS 27. No job uses a secret or signs in to a provider.

- [x] Write the workflow. Run the Linux commands in a container and the Mac commands on this Mac.
- [x] See all three jobs pass on GitHub.
- [ ] Require them before merging to `main`. This is a repository setting, so the owner turns it on.

## 2. Search and older chats

Before this step, the server listed the newest 50 chats and returned the newest 200 messages of one. Search in Chat looked only at the titles of the chats it had loaded, so anything older couldn't be found.

T3 Code keeps a full-text index. BT can scan instead: searching 50,000 messages in 1,000 chats took at most 78 ms on the Mac. That needs no migration, and nothing can get out of step with the messages.

Older chats and messages load by asking for a longer list, up to a `limit`, instead of a next page. A chat that moves up the list between two loads then can't be missed or shown twice, and edits and forks always see an unbroken end of the conversation.

- [x] Let `/sessions` take a search text and a `limit`. Match titles and message text on the active branch, and return the matching line with each chat.
- [x] Let `/history` take a `limit`. Keep edits and forks right when only part of a conversation is loaded.
- [x] In Chat, search the server as the owner types, open a result at the matching message, load older chats on scroll and older messages with a button. Offline, search what's loaded and say so.
- [x] Test `%` and `_` in a search, letters in either case in any alphabet, a match on another branch, Inbox threads that aren't in Chat, and lists that grow.
- [ ] Measure a search on Firefly. Add an index if it takes longer than half a second.

## 3. Saved steps

Before this step, the list of what BT did under a reply lasted only until the app restarted, because the server didn't store it.

The owner decided that a saved thinking step says only that BT thought, without the summary's text, because a summary can quote a file or command. The text shows until the app restarts.

Steps describe a reply and don't decide whether it's saved. A repeated `finish` with different steps gets the same receipt, and the first steps stay. The server keeps a kind it doesn't know, and the app leaves it out of the list. Only completed replies have steps, and the results of Firefly jobs, also failed and cancelled ones.

- [x] Add steps to the `finish` frame and store them with the reply. Keep each step's kind, tool name and result, and leave out arguments, file contents and command text.
- [x] Store the same for replies that run on the server. BT's tools now tell the provider when they fail; before, a failure looked like any other answer.
- [x] Return them with `/history` and show them under old replies the way new ones look.
- [x] Test an app that sends no steps, a repeated `finish`, a failed step and an unknown kind.

## 4. Model support as data

Before this step, a constant in `server/bt/llm/claude.py` listed the Claude models that get images and reasoning summaries. Adding a model meant editing code and rebuilding the Mac's runtime.

The list is now `server/bt/llm/claude_models.json`. The server sends it when the Mac connects, and the Mac keeps the last one it got, so it still counts while the server is away. A new model needs an edit to that file and a [server update](../../DEPLOYMENT.md#updates-and-rollback), which someone runs by hand. It shows up once the `claude` CLI on that machine lists it.

- [x] Move the list to a JSON file beside the code, with a schema that rejects bad data.
- [x] Have the server return its copy. The Mac passes it to the runtime, which uses its built-in copy until a server has sent one.
- [x] Add Claude Fable 5.2. The owner decided to offer it like any other model without trying it, because it needs usage credits the account doesn't have. The entry goes by Anthropic's documentation.
- [ ] Once the account has usage credits, try Fable 5.2 with each kind of image and with summaries, and record the result in the [R5 report](../../research/mac-11/r5-capabilities.md).

## 5. One provider contract suite

Claude and Codex have separate tests, and only the companion's run the same cases over both.

- [x] Write one set of cases that both providers must pass: text, a tool call, a declined approval, an interrupt, a crash in the middle, a resume and a usage limit.
- [x] Record the Claude fixtures that are missing: a declined approval, an interrupt, a crash and a resume. Scrub them before committing.
- [x] Remove the older tests that the shared cases replace.

## 6. Scheduler

Phase 5 already plans scheduled briefings and custom schedules, and [R3](../../research/mac-11/r3-monitoring.md) settles that they run inside the Firefly service with their state in SQLite. Two later features need the same clock: the briefing and the hourly checks in the owner's Inbox review. Building it now unblocks both.

### Design

A schedule is one row: a name, an instruction, a provider, a timing, whether it's on, and when it runs next. Timing is either a time of day on chosen weekdays in a time zone, or an interval of at least 15 minutes.

One loop on Firefly wakes every 30 seconds. For each schedule that is due, a single transaction creates a job with `jobs.delegate` and moves the next run forward. A crash can't lose a run or start it twice. `JobRunner` does the rest: retries, switching providers, approvals, cancellation and results in Inbox.

- A schedule doesn't start again while its last job is open.
- After downtime, an interval runs once. A daily run still starts if it's less than three hours late, and is skipped after that.
- A time that the clock change repeats runs once. A time it skips runs at the next valid minute.
- Every schedule posts in Inbox's one conversation, so a run can see what the last ones told the owner. The [Inbox design](../specs/2027-01-01-proactive-inbox-design.md) replaced a conversation for each schedule on January 1, 2027.
- A scheduled job has the permissions of any other job when it runs. Changes still wait for approval in Inbox.

T3 Code's [scheduler](https://github.com/pingdotgg/t3code/tree/main/apps/server/src/scheduledTasks) is the reference for time zones and missed runs.

### Decisions

The owner settled these on December 24, 2026.

1. Checks run around the clock, with no overnight pause. An overnight run starts the next usage window early or uses up what's left of the current one. When Phase 5 adds throttling, it must not skip overnight runs just because little usage is left.
2. Each run decides whether to post in Inbox. The schedule's instruction says what is worth telling, so a briefing can always post and a mail check can stay silent when nothing matters. Silent runs are still recorded. A run that fails or needs approval always shows.
3. Except for a reminder the owner asks for, which runs no model and is set at once (January 1, 2027), BT drafts every schedule first, both when the owner asks for one and when BT suggests it. The draft shows the name, the instruction, the timing with its next run, and when it will post. Nothing is scheduled until the owner accepts it. Changing the instruction or timing makes a new draft, and the old version runs until that is accepted.

### Tasks

- [x] Write the timing function first, with tests for both clock changes, weekdays, a time zone change and a late start.
- [x] Add the table, the loop and the change feed records. Test a crash on each side of the transaction, an open job, a schedule that's off, and a long downtime.
- [x] Add a tool that drafts a schedule or a change to one, the way `draft_skill` drafts a skill, and tools to list, pause and delete schedules. Offer them to turns on the server and on the Mac. Test that a draft never runs, that accepting it twice makes one schedule, and that a stale change is refused.
- [x] Let a scheduled job finish without posting. Test a silent run, a run that posts, and a failure.
- [ ] Run a daily and an hourly schedule on Firefly for a week. Count the turns they use.

Source checks for mail and calendar, the briefing's content, quiet hours and notifications stay in Phase 5.

## 7. Several chats at once, and a queued follow-up

The [design](../specs/2026-12-27-several-chats-design.md) changes two things below, as the owner decided on December 27, 2026: the follow-up looks and works like T3 Code's, at the end of the conversation, and one that can't go out stays there. There is no limit on running chats.

Before this step BT Dev answered one chat at a time. The limit was on the Mac: `DirectTurnCoordinator` had one turn and one recovery file. The server already allows one open turn per conversation, and the companion can run several.

- [x] Give each turn its own state and its own recovery file, named by its request ID. Read the old `pending-turn.json` once, so an update doesn't lose a reply.
- [x] Settle leftover turns separately. A reply that can't be saved blocks its own conversation only.
- [x] Change the recovery in `begin`. It cancels an open turn it doesn't recognize, on the assumption that this Mac is running nothing else. It must first check the turns that are running.
- [x] Route text, steps, approvals, Stop and Compact by conversation. Show in the list which chats are answering or waiting for the owner.
- [x] Let the owner queue one follow-up while BT answers. Show it above the box, where it can be edited or removed. Send it once the reply is saved. If the turn fails, is stopped or loses its connection, or if BT restarts, put it back in the box instead.
- [x] Test two turns that finish out of order, a restart with two unsaved replies, a refusal in one chat while another runs, and stopping one of two turns.
- [ ] Run two chats in BT Dev with each provider and record the memory they use. Add a limit if it hurts.

A conversation still has one open turn at a time, as the owner decided for Phase 2.

## 8. Chat titles

The [chat titles plan](2026-12-27-chat-titles.md) has the approved design. Both parts are built. A title run on Firefly itself hasn't been timed yet.

- [x] After the first saved reply, ask the chat's own provider for a short title with its lightest model and no tools, on Firefly. Allow 45 seconds and one attempt. If it fails, keep the first words.
- [x] Never replace a title the owner typed. Add renaming if it isn't there by then.
- [x] Skip temporary chats, which never reach the server.

## 9. Replies that outlive a dropped connection

On `/chat/ws`, a client that disconnects cancels its reply. A phone that locks its screen would lose the answer. The Mac's own turns don't use this path.

- [ ] Let the turn finish and save after the client drops. Stop still cancels it.
- [ ] On reconnect, send the text so far and then the rest.
- [ ] End a turn that waits for a tool or an approval only the missing client can answer, after the limits it has today.
- [ ] Test a drop before the first text, in the middle and during a tool call, and two clients on one conversation.
