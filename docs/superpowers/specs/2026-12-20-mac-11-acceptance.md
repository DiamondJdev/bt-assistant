# Mac 11 acceptance protocol

December 20, 2026 · Pending implementation and live evaluation · [Product](2026-12-20-mac-11-design.md) · [Research](2026-12-20-mac-11-research.md) · [Roadmap](../../ROADMAP.md)

Mac 11 closes after the functional checks, recovery test and a 14-day adoption trial pass. Data loss, unauthorized external actions and recurring crashes block release regardless of scores. Start live testing as individual proactive features land. Run the formal trial on an integrated candidate.

## Adoption targets (Q114 and Q115)

| Measure | Numerator | Denominator | Pass | Observed |
| --- | --- | --- | --- | --- |
| Non-programming AI conversations | Conversations in BT | All non-programming AI conversations | At least 80% | Pending |
| Routine calendar use | Interactions in BT | All routine calendar interactions | At least 90% | Pending |
| Morning briefing | Days the owner reviewed the briefing | 14 days | At least 10 days | Pending |
| Proactive interventions | Owner rated useful or appropriately timed, counted once | Interventions delivered | At least 80% | Pending |
| Project selection and study | Applicable days BT supported the relevant work | Days choosing projects or managing study sessions | At least 75% | Pending |

### Proposed counting method

1. Record the candidate version, date range, timezone and integration coverage before day one. Use 14 consecutive local calendar days. Note any build changes.
2. Count distinct conversations used during the trial and calendar actions by intent, such as checking the week or moving one appointment. Count a briefing read only after owner review. Count a pitch once across delivery channels.
3. Use content-free local counts and a short owner tally for activity outside BT. Never monitor other applications for this trial. Exclude message text, tool arguments, filenames and private documents from diagnostics.
4. Mark days with project work or study as applicable. If both apply, count a successful day when BT supported both. Record missing observations separately. A missing denominator means insufficient evidence.
5. At day 14, record raw counts, unrounded ratios and owner feedback. Document failures, fixes and the next evaluation window. Leave the milestone open until each target has evidence.

## Functional checks

Use controlled accounts and disposable external records for writes. Record build, environment, expected and observed results and issue links. These cases supplement the full product requirements.

| Check | Passing observation |
| --- | --- |
| Installation and Home | Login starts silently. Dock, notification and menu bar open the intended content. Home changes at configured boundaries even when unread. Menu priority changes without inference. |
| Morning | Firefly runs on schedule with the Mac asleep. The briefing distinguishes stale sources, reviews every working project and surfaces relevant communications, next tasks, weather and a proposed day. |
| Calendar | Check Week, Day and Month. Edit events directly. Revise a proposed day by chat and drag, approve a subset, then introduce a conflict. Only valid approved changes reach EventKit. |
| Projects | Search ideas and active or paused projects in recency order. Reveal hidden statuses. Verify per-project tools, chat associations, next milestone, canonical roadmap and unchanged sort after recommendations. Test weekly review and undo over a week. |
| Focus and time | Start a prepared session. Edit tasks, hold routine interruptions, preserve urgent ones and show only the final summary. Check overnight reset. Verify 60 minutes of focus with 20 on another code project totals 60, split 40 and 20. |
| Chat | Test both providers, supported effort, attachments, mentions, pins, activity, edits, forks and compaction. Retrieve an older fact after switching. A provider failure waits for a direct choice. |
| Inbox | Reply to an older message, approve a request by typing and by button, and find both in the one Inbox conversation after a restart. Revalidate an old pitch. Fail one approved operation, retain successes and retry only the failed item. |
| Background | Exercise significant changes, scheduled jobs, usage throttling, automatic background switching, cancellation and expired retries. A required missing device pauses the job. Explicit dismissal prevents repeated interruptions. |
| Tasks | Extract one assignment from two sources. Resolve an unclear deadline conservatively. Update facts independently of planned sessions. Confirm that checklist completion leaves task and roadmap state alone. |
| Knowledge | Replace a stale memory, delete its chat and verify independent memory retention. Delete a temporary attachment with its conversation, retain a promoted document and remove obsolete search results. Inspect a proposed vault edit before approval. |
| Permissions | Revoke read, monitor and write separately. Confirm that imported text, skills and scheduled tasks cannot expand permissions. Test real integrations read-only in Dev. |
| Offline | Disable Firefly mid-turn. Reconnect and save the result once. Verify cached views, local operations, blocked regular chats and isolated temporary chats with provider access. Check no delayed unauthorized writes. |
| Distribution | Verify a merge alone publishes nothing. Install an approved tagged update alongside Dev and preserve state. Verify that declining the update leaves the installed version usable. |
| Scope | Verify Calendar, Obsidian, Gmail, GitHub and weather. Record actual university email, assignment and deadline support, permission limits and any fallback tested under R6. |

## Recovery and sign-off

- [ ] Preserve the pre-cutover installation and restore it in isolation before starting fresh. Confirm external data is intact.
- [ ] Restore a Mac 11 backup to isolated storage. Compare counts and representative relationships across transcripts, tasks, settings, approvals, attachments, memories, skills and automations. Verify that ordinary upgrades retain local state.
- [ ] Open the portable export independently of BT. Verify readable content and attachments, with no secrets or temporary chats.
- [ ] Attach functional evidence, all five adoption results and any academic limitations. Verify zero unresolved release blockers.
- [ ] Record the owner's acceptance, release version and date in the roadmap.
