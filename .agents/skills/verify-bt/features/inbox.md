# Inbox

Inbox holds what needs the owner's decision: approvals for tools an outside agent asked to run, pitches, and questions from chats and jobs.

## Sub-features

- `inbox-count`: the number on the tab and on Home.
- `inbox-allow`: running an approved action once.
- `inbox-deny`: turning one down.
- `inbox-schedule`: accepting a schedule that BT drafted, and the checks it starts.
- `inbox-filter`: All, Pitches, Approvals, Resolved and search.

## How to get to it (user POV)

- Click the Inbox tab or press ⌘2.
- Click Review on Home's suggested step, or the Waiting in Inbox box.

## Driving it with bt-verify

Preconditions: `$B seed pitch "Prefers window seats"` printed "Queued for the owner's approval".

- **See it arrive.** `$B ui tree "waiting"` shows "Inbox, 1 waiting" without a reload.
- **Open it.** `$B ui press "Inbox,"`. The card names the tool and its arguments, with Deny, Ask questions and Allow once.
- **Allow it.** `$B ui press "Allow once"`. The card reads "Done. Saved as verify-pitch.", and `verify-pitch.md` is in the `memory` folder beside the database.
- **Deny one.** Run `$B seed pitch "Prefers aisle seats"` and press Deny. The file still says window seats.
- **Filter.** `$B ui press Resolved` and `$B ui press Approvals` both show the two requests. `$B ui press Pitches` shows neither.
- **Accept a schedule.** In a chat, send "Every hour, check this server's free disk space and text me only if it's under 10 GB." Inbox shows "New schedule" with the timing, what BT does and when it posts. `$B ui press "Accept 1 change"`. The card reads "Done. It next runs" with a time.
- **Run it now.** `sqlite3 "$($B info db)" "update schedules set next_run = 0"`, then wait up to a minute. `select state, silent, outcome from jobs` shows the check. Inbox and Home don't, because no screen shows Inbox's conversation yet.
- **Set it.** In the same chat, ask for the list of schedules, then to pause one and delete one. Neither waits in Inbox.
- **Proof.** Take `$B ui shot` before and after the decision. Compare with `design/mac-11/inbox/inbox.html`.

## Gotchas

- A schedule that is on uses real turns until you pause it or run `$B down`.
- On a Mac, `environment_report` has no memory reading, so use disk space in test schedules.
- Every seeded pitch writes the memory `verify-pitch`, so allowing a second one replaces the first.
- A restart must not run an approved action again. After `$B restart both`, the file's modification time stays the same.
