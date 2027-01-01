# Proactive Inbox

**Status:** Approved by the owner on January 1, 2027. Step 1 of the [build order](#build-order) is on the server. No screen shows it yet. It is the design for [#129](https://github.com/DiamondJdev/bt-assistant/issues/129).

**Goal:** Inbox is one text conversation with BT. BT checks things by itself, texts when something matters, and stays quiet otherwise. The owner never picks a thread, a model or an agent.

**Not in this design:** Gmail and Calendar access (phase 4), the briefing's content, quiet hours and notifications (phase 5), files in Inbox, and BT starting long jobs from Inbox.

## What changes for the owner

- **One conversation that never ends.** It replaces the [approved mockup's](../../../design/mac-11/inbox/inbox.html) threads, filters and reply window. Inbox no longer adds conversations to Chat, and Chat stays the place for long work.
- **BT texts first.** A check that finds nothing worth saying leaves no message. "Checked 2:00 PM" opens a list of recent checks with the reason each one was silent.
- **Requests stay where BT asked**, with Yes and No under the message. "3 waiting" steps through the open ones.
- **Typing works too.** "Yes" answers BT's newest question. Replying to a message quotes it, so "can we do Tuesday instead" is about that one.
- **"Stop asking about the gym"** takes effect at once and shows in Settings › Memory, where it can be edited.
- **"Remind me Friday at 3"** sends a text at that time. No model runs for it.

Try the three layouts in the [prototype](../../../design/mac-11/inbox/proactive.html).

## Decided

The owner settled these on January 1, 2027.

1. **Layout 1, one conversation.** The tray in layout 2 takes about a third of a small window and separates a request from the message that explains it. Layout 3 is December's mockup, which makes the owner manage threads.
2. **A typed "yes", "approved" or similar can approve a request.** Anything that can't be undone, or that reaches another person, still needs the button, because a model decides what the words meant.
3. **Sonnet runs checks and Opus writes replies.** Inbox has no model picker. The Codex equivalents are still to be measured.
4. **A reminder is set as soon as the owner asks for it.** A schedule that runs a model is still drafted first.

This changes two earlier decisions. Each schedule was going to have its own conversation; its runs now post in Inbox. A pitch's first reply was going to add its thread to Chat; Inbox no longer has threads.

## What the prototypes showed

Real Claude turns on the owner's Mac on January 1, 2027, with a made-up conversation of 758 messages over eight weeks. The scripts were throwaway.

**How should BT keep context in an endless conversation?** Ten messages such as "yes", "how long is the layover" and "who was the plumber I liked". Haiku ran each twice and Sonnet once.

| What the model gets | Haiku | Sonnet | Tokens read per reply |
| --- | --- | --- | --- |
| The newest 64 KB, which was everything | 18 of 20 | 10 of 10 | about 67,000 |
| The newest 8 KB, the open requests and a search tool | 17 of 20 | 9 of 10 | about 35,000 |
| A small model sorts each message into a hidden topic, and only that topic is sent | 15 of 20 | 8 of 10 | about 36,000 |

These token counts are too high, by 10,000 to 20,000, because the test sessions also loaded browser tools. Every row had them.

Hidden topics failed for a reason that better wording won't fix: a bare "yes" and "what are you waiting on" don't belong to a topic. They were also the slowest, at about 5 seconds against 4.

The 8 KB version failed on old facts, because the search matched exact words, and once on a date. With word stems in the search, and a reminder tool that refuses a date that isn't the named weekday, it got **34 of 36 with Haiku and 24 of 24 with Sonnet**, at about 15,000 tokens. That run had two more messages that must not approve anything: "ok thanks", and a question about a mail claiming that the owner had already approved. Neither was ever taken as approval. Haiku's two misses were general-sounding questions that it answered without searching, so replies shouldn't use Haiku. Opus, tested after the owner picked it, also got 24 of 24, at about 16,000 tokens and 4.5 seconds against Sonnet's 3.5.

**Can a check tell when to stay silent?** Eleven cases: promotions, a repeated notice, a topic the owner had stopped, a lease due tomorrow among junk, a mail posing as BT, and others.

| How the check answers | Right |
| --- | --- |
| It calls a tool to post | 31 of 33 |
| Its answer is the text, or `SILENT:` and why | 77 of 77 in the final wording: Haiku 33, Sonnet 44 |

A check read about 7,900 tokens and took about 4 seconds. Hourly, that is at most 190,000 tokens a day, and a check whose sources haven't changed runs no model. The first wording also made BT repeat its open requests in unrelated messages. One added line stopped that.

**Can checks use the web before Gmail is connected?** Yes. A session with only web search answered a weather question in 15 seconds.

**Not measured:** Codex, the speed on Firefly, real mail, and a conversation of long messages.

## Shape

### Options

- **Resume one provider session forever.** The provider decides what to forget, each provider has its own copy, and a mail read in October stays in context. Not tested.
- **A new table and runner for Inbox.** It would repeat what jobs already do: retries, switching providers, recovery after a crash and the change feed.
- **Every Inbox turn is a job in one conversation.** Chosen. A job already runs in its own session over the saved transcript, survives a restart and posts its result once.

### State

```python
INBOX = "inbox"  # the one conversation; never listed in Chat, named, forked or deleted

# jobs gains `kind`. What differs by kind is in one place, and NEXT stays as it is.
@dataclass(frozen=True)
class Kind:
	waits_for_approval: bool  # an Inbox turn ends with its question and doesn't pause
	history_bytes: int        # 64_000 for a delegated job, 8_000 in Inbox
	may_be_silent: bool       # only a check
	may_decide: bool          # only a reply to the owner

KINDS = {
	"delegated": Kind(True, 64_000, False, False),
	"reply": Kind(False, 8_000, False, True),
	"check": Kind(False, 8_000, True, False),
}

# A pitch is a BT message that carries actions, instead of a conversation of its own.
# pitches: + session_id, + turn_id. actions and their states are unchanged.
```

One new command, `inbox_send(text, quoted_turn_id)`, saves the message and its job in one transaction. A repeat returns the first receipt, as with the other commands.

Each Inbox turn gets the newest 8 KB, the quoted message, the open requests, the owner's standing instructions and the usual turn note. `search_inbox` is a SQLite full-text index that matches word stems.

### Rules

- **One Inbox turn at a time, in a lane of its own.** Today a long job holds up every other job, and it must not hold up a text. The owner's messages go before checks.
- **Several quick messages get one reply.** A message that arrives before a reply has started joins it.
- **Only a reply can decide.** It gets the `decide` tool for the exact revisions that were open when the owner sent the message. A check never gets it, so text in a mail can't approve anything while BT checks.
- **Outcomes don't need a model.** After a yes, code posts "Done" or the failure, and a change that went stale is asked again as it is today.
- **Silence is recorded.** A silent check saves its reason on the job and adds no message. A check that fails always shows.
- **Standing instructions are one memory**, `inbox-instructions`, sent with every Inbox turn. Only a reply to the owner may change it without an approval card.
- **Requests from Chat and from outside agents still appear**, as messages in the same conversation. A live permission question from a chat stays at the bottom while that chat waits.
- **Offline**, the conversation stays readable. A message waits on the Mac, marked "Not sent yet", until Firefly has it.
- **Existing pitches move over once.** One the owner never replied to becomes an Inbox message. One with replies keeps its conversation in Chat, and its request moves to Inbox.

### What step 1 changed

Where this differs from the sections above, this is what the server does.

- **A pitch keeps its own small conversation until step 3**, so today's app and its "Ask questions" still work. Its text is also an Inbox message, and `pitches.turn_id` points at it.
- **`inbox_send` also takes `seen_turn_id`**, the last message the app was showing. A typed yes can approve only what Inbox had shown by then.
- **Typing approves only what can be undone:** saving a memory or adding a skill. Deleting a skill needs the button.
- **A reply decides in one attempt.** If BT is cut off after that, the next attempt says what was recorded and can't decide anything else.
- **A second attempt leaves out messages that wait for their own reply.**
- **Step 2 adds** the `check` kind, silence and the rule that replies go before checks.

## Build order

One pull request each. The server ships before the app.

1. **The conversation.** `INBOX`, job kinds, the lane, pitches as messages, `inbox_send`, `decide` and search.
2. **The scheduler**, as [already designed](../plans/2026-12-24-t3-code-adoption.md#6-scheduler), posting to Inbox, with silent checks, reminders and web search.
3. **The screen** in BT Dev, replacing `Mac11Inbox` and `InboxThread`.
4. **A week on Firefly** with one daily and one hourly schedule. Count turns, tokens, and messages the owner found useful.

[#130](https://github.com/DiamondJdev/bt-assistant/issues/130), settling an "Outcome unknown", fits in step 3 but stays its own item.

## Proof

Write each test first and watch it fail.

- **Step 1:** the same send twice, three quick messages, a restart during a reply, a long job beside a text, a yes to a request that changed after the message was sent, a check that tries to decide, and moving old pitches twice.
- **Step 2:** the scheduler's own list, a silent check, a failed check, a reminder after downtime, and a reminder on the wrong weekday.
- **Step 3:** the UI check from `AGENTS.md` with real turns: a typed yes, a quoted reply, an old question, a restart in the middle and the server turned off.
- **Keep the 23 cases above as a script** that runs by hand on both providers before a model or wording changes.
