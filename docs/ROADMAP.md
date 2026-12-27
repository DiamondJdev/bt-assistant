<!-- bt-project: bt -->
# Roadmap

Updated 2026-12-25. This is the one list of BT's open work. The [glossary](GLOSSARY.md#planning-documents) explains labels such as R7, T3 and Triage 3. "Mac 11" is the redesign of the Mac app, and "Firefly" is the server BT runs on. Work from top to bottom. The linked docs hold the details, tests and design for each item. Bugs and requests are tracked in [GitHub Issues](https://github.com/DiamondJdev/bt-assistant/issues). This file sets their order and links to them by number.

**Now:** the first open item in [Mac 11 phase 2](#2-mac-11-phase-2-chat-and-durable-work). The quick leftovers are done.

| Order | Section | Finished when |
| --- | --- | --- |
| 1 | [Quick leftovers](#1-quick-leftovers) | Each one is settled |
| 2 | [Mac 11 phase 2: chat and durable work](#2-mac-11-phase-2-chat-and-durable-work) | You can resume a conversation, approve a subset and retry without duplicating work |
| 3 | [Mac 11 phase 3: projects and tasks](#3-mac-11-phase-3-projects-and-tasks) | A project can be followed from vault to app, with verified activity and a read-only roadmap mirror |
| 4 | [Mac 11 phase 4: Calendar, Focus and sources](#4-mac-11-phase-4-calendar-focus-and-sources) | BT prepares a study session, revises a tentative schedule and saves only the approved events |
| 5 | [Mac 11 phase 5: Home and proactive work](#5-mac-11-phase-5-home-and-proactive-work) | Briefings use real data, retries are bounded and a sleeping Mac is handled |
| 6 | [Mac 11 phase 6: cutover and trial](#6-mac-11-phase-6-cutover-and-trial) | Every functional check and all five adoption targets pass with no release blockers |
| 7 | [After Mac 11](#7-after-mac-11) | The iPhone app and Mac voice ship |
| 8 | [Later ideas](#8-later-ideas) | Not scheduled |

Mac 11 rebuilds the installed Mac app and the services behind it. All its phases share one release. The [product specification](superpowers/specs/2026-12-20-mac-11-design.md) sets the scope, and the December 20 documents win wherever an earlier plan differs.

Tick an item only after verifying it, here and in the doc it links to. Items marked "(owner)" need the owner's account, settings, devices or approval. Sample records don't count as proof of a working integration.

## Needs a decision

- **Whether BT may send, archive or label mail.** The [specification](superpowers/specs/2026-12-20-mac-11-design.md) treats those as unavailable until the owner picks actions and approval rules. Settle this before the Gmail work in phase 4.

## 1. Quick leftovers

- [x] Require the three PR checks before merging to `main`, in the GitHub repository settings (owner). [T3 step 1](superpowers/plans/2026-12-24-t3-code-adoption.md#1-pr-checks)
- [x] Measure a chat search on Firefly. Add an index if it takes longer than half a second. [T3 step 2](superpowers/plans/2026-12-24-t3-code-adoption.md#2-search-and-older-chats)
- [x] Try Claude Fable 5.2 with images and thinking summaries, once the account has usage credits (owner). BT already offers it. [T3 step 4](superpowers/plans/2026-12-24-t3-code-adoption.md#4-model-support-as-data)
- [x] Restart the Mac and check that BT Dev starts silently (owner). [Phase 1 evidence](research/mac-11/phase-1-evidence.md#pending)
- [x] Remove the login item in System Settings and record what BT Dev shows (owner). [Phase 1 evidence](research/mac-11/phase-1-evidence.md#pending)
- [x] Turn a tool's access off in System Settings while BT Dev runs. In the last test, a revoked grant reached the app only after a relaunch. [Exit decision](research/mac-11/phase-1-evidence.md#exit-decision)
- [x] Check the extra-usage setting on the Claude and ChatGPT accounts (owner). BT can't read it. [Phase 1 evidence](research/mac-11/phase-1-evidence.md#pending)
- [x] Disable `services.bt-assistant` and `services.bt-deploy` on the NixOS desktop, which is off (owner).

Three other open checks are not in this list. Running beside the production app is in phase 6. An isolated Claude sign-out can't be tested while BT Dev shares the owner's Claude Code sign-in. Syncthing's two skipped checks are in phase 6 with recovery.

## 2. Mac 11 phase 2: chat and durable work

The [phase 2 plan](superpowers/plans/2026-12-22-mac-11-phase-2.md) covers all of this. Branches, attachments, Firefly jobs, memories, skill drafts, search, saved steps and the four permission modes are built.

### Chat fixes from the UI review

- [x] Delete chats, with a right-click action and a trash icon on hover. [Chat 8](issues.md#chat)
- [x] Let models propose deleting a skill. [Chat 14](issues.md#chat)

### Settings and Home from the UI review

- [x] Restyle Settings to match Mac 11, with the new usage cards, a refresh icon, the same detail for Claude and Codex, and the real logos. [Settings 1 to 3 and Chat 1](issues.md#settings)
- [x] Match Home to its mockups. [Home 1](issues.md#home)
- [x] Review Home a second time (owner). [Home 2](issues.md#home)

### Chat behavior from the T3 Code list

- [x] List the steps BT took under the results of Firefly jobs. The owner dropped spoken replies on 2026-12-26: the server's voice runs nowhere, and the iPhone app will send speech as text, whose replies already have steps.
- [x] Hold Claude and Codex to one shared test suite. [T3 step 5](superpowers/plans/2026-12-24-t3-code-adoption.md#5-one-provider-contract-suite)
- [x] Answer several chats at once, with one queued follow-up in each. [T3 step 7](superpowers/plans/2026-12-24-t3-code-adoption.md#7-several-chats-at-once-and-a-queued-follow-up)
- [ ] Name chats from what they're about, and add renaming. The server names them; renaming in the app is left. [T3 step 8](superpowers/plans/2026-12-24-t3-code-adoption.md#8-chat-titles)

### Proactive Inbox

The design, scheduler and conversation screen come first. The Gmail and Calendar checks need their sources, so they are in phases 4 and 5.

- [ ] Write a short design for the proactive Inbox and get it approved (owner). It should feel like an informal text conversation, with BT managing context and threads. [#129](https://github.com/DiamondJdev/bt-assistant/issues/129)
- [ ] Build the scheduler, then run a daily and an hourly schedule on Firefly for a week. This is phase 5 work built early, because Inbox and the briefing both need it. [T3 step 6](superpowers/plans/2026-12-24-t3-code-adoption.md#6-scheduler)
- [ ] Build the approved Inbox design, up to the sources available by then. [#129](https://github.com/DiamondJdev/bt-assistant/issues/129)
- [ ] Check the four grouped-approval boxes against the code, then tick them or list what's missing. Storage, partial approval, receipts and crash recovery are built and their server tests pass, but only skill drafts and single tool calls create pitches so far. [Phase 2, task 3](superpowers/plans/2026-12-22-mac-11-phase-2.md#task-3-inbox-and-grouped-approvals)
- [ ] Let the owner settle an action marked "Outcome unknown". Today it counts as waiting forever. [#130](https://github.com/DiamondJdev/bt-assistant/issues/130)
- [ ] Show permission requests from chat turns that run on the server in Inbox too. [Placeholders](PLACEHOLDERS.md#mac-11-inbox)
- [ ] Add documents, Undo and starting a new topic from Inbox. [Placeholders](PLACEHOLDERS.md#mac-11-inbox)

### Codex, composer and Library

- [ ] Sign Codex in on the Mac (owner), then check its images, file limits, effort, summaries and compaction. [Phase 2, task 2](superpowers/plans/2026-12-22-mac-11-phase-2.md#task-2-attachments-model-controls-and-activity)
- [ ] Finish the temporary chat audit: signed-in Codex, a restored backup and synced folders. [Phase 2, task 5](superpowers/plans/2026-12-22-mac-11-phase-2.md#task-5-temporary-chat), [audit](research/mac-11/temporary-chat-audit.md)
- [ ] Add mentions and pinned references to the composer. Each kind waits for a source, and projects arrive in phase 3. [Phase 2, task 2](superpowers/plans/2026-12-22-mac-11-phase-2.md#task-2-attachments-model-controls-and-activity)
- [ ] Save attachments to a project or the global library. Project records arrive in phase 3. [Phase 2, task 6](superpowers/plans/2026-12-22-mac-11-phase-2.md#task-6-skills-memory-and-attachment-promotion)
- [ ] Prove a sandbox for skill scripts on macOS and Linux ARM (R9), then finish the script checks. Scripts stay off until then. [Phase 2, task 6](superpowers/plans/2026-12-22-mac-11-phase-2.md#task-6-skills-memory-and-attachment-promotion), [research](superpowers/specs/2026-12-20-mac-11-research.md#integration-feasibility)

### Phase 2 acceptance

- [ ] Try every changed screen in BT Dev against the mockups, including empty, offline and error states, the keyboard, VoiceOver, Reduce Motion and a 1000-point window. [Phase 2, task 6A](superpowers/plans/2026-12-22-mac-11-phase-2.md#task-6a-ui-review-pass)
- [ ] Run the four integrated acceptance tests with both subscriptions, including recovery from an interrupted change (R10). [Phase 2, task 7](superpowers/plans/2026-12-22-mac-11-phase-2.md#task-7-integrated-acceptance)

## 3. Mac 11 phase 3: projects and tasks

This brings Triage 3 and 6 from the [triage spec](superpowers/specs/2026-12-07-project-triage-design.md) into Mac 11.

- [ ] Triage 3: build the project index, the `/projects` API and the `project_*` tools for chat and `/mcp`.
- [ ] Triage 3: add the nightly repo check, the copied `## Next` and automatic statuses. Create the read-only `BT_GITHUB_TOKEN` first (owner).
- [ ] Send the workspace path from the VS Code extension, count coding time toward each project and show commit counts. Check overlaps, gaps and clock changes (R11). [Placeholders](PLACEHOLDERS.md#code)
- [ ] Triage 6: build one Projects screen that absorbs Code, and move roadmaps from `SavedPlans` to each repo's `docs/ROADMAP.md`.
- [ ] Group conversations by project, turn on New project, and start a chat with a project attached. [Placeholders](PLACEHOLDERS.md#mac-11-chat)
- [ ] Build native tasks and assignments on the server, which also replaces the sample to-dos on Today. [Specification](superpowers/specs/2026-12-20-mac-11-design.md), [placeholders](PLACEHOLDERS.md#today)
- [ ] Search the vault and saved files by meaning, after measuring memory, disk and speed on Firefly (R8). [Research](superpowers/specs/2026-12-20-mac-11-research.md#integration-feasibility)

## 4. Mac 11 phase 4: Calendar, Focus and sources

- [ ] Build the Mac 11 Calendar: Week first, Day and Month, tentative blocks, and approval of only the chosen ones. [Specification](superpowers/specs/2026-12-20-mac-11-design.md)
- [ ] List the real calendars with a kind for each. Add repeat rules and editing of all-day events. [Placeholders](PLACEHOLDERS.md#calendar)
- [ ] Have BT draft calendar blocks and bookings on the server, replacing the local rules and fixed sentences. [Placeholders](PLACEHOLDERS.md#calendar)
- [ ] Build the Mac 11 Focus: a project and checklist for each session, adjustable lengths and daily goal, and a real break length. [Placeholders](PLACEHOLDERS.md#focus)
- [ ] Add a term start setting, used wherever BT shows the term or week number. [Placeholders](PLACEHOLDERS.md#today)
- [ ] Connect Gmail for reading, change monitoring and finding obligations (R7). [Research](superpowers/specs/2026-12-20-mac-11-research.md#integration-feasibility)
- [ ] Connect GitHub (read-only), Obsidian and weather (R7). [Research](superpowers/specs/2026-12-20-mac-11-research.md#integration-feasibility)
- [ ] Find out which university mail, assignment and deadline sources the owner can authorize (R6). Try Blackboard's calendar feed for due dates. [Research](superpowers/specs/2026-12-20-mac-11-research.md#integration-feasibility), [placeholders](PLACEHOLDERS.md#calendar)

## 5. Mac 11 phase 5: Home and proactive work

This brings Mac 8 and Triage 4 into the new Home and Inbox. The scheduler is already in phase 2.

- [ ] Finish the hourly mail and calendar checks behind the proactive Inbox. Measure delay, duplicates and Pi load on quiet and busy days (R3). [Monitoring report](research/mac-11/r3-monitoring.md)
- [ ] Build the morning briefing on Firefly and keep it in Inbox. Test it with the Mac asleep and the calendar stale or missing (R2). [Availability report](research/mac-11/r2-availability.md)
- [ ] Add quiet hours, notification priority and dismissals that stay dismissed. [Specification](superpowers/specs/2026-12-20-mac-11-design.md)
- [ ] Slow or reroute background work when a subscription runs low (R4). Low usage alone must not skip overnight runs. [Routing report](research/mac-11/r4-routing.md)
- [ ] Mac 8: tag events and start a focus session from one.
- [ ] Triage 4: add the weekly project review with undo, then use it for a week. [Triage spec](superpowers/specs/2026-12-07-project-triage-design.md#review-loop)
- [ ] List every change BT made, with Undo: in-app tool calls first, then server writes. [Placeholders](PLACEHOLDERS.md#bt)
- [ ] Rewrite `SOUL.md` and how BT's personality is filled in, so BT sounds the same with both providers. [TODO](TODO.md)
- [ ] Clear the remaining [placeholders](PLACEHOLDERS.md#still-sample-or-fixed), such as the fixed owner name, the Now Playing sample and the composer commands. Drop any whose screen Mac 11 replaces.

## 6. Mac 11 phase 6: cutover and trial

- [ ] Sign, notarize and publish Mac builds from version tags, with updates the owner approves (R12). Try this path early. [Research](superpowers/specs/2026-12-20-mac-11-research.md#correctness-and-operations)
- [ ] Run BT Dev beside the installed production app. This closes phase 1. [Phase 1 evidence](research/mac-11/phase-1-evidence.md#pending)
- [ ] Confirm Firefly's backup copy on HDD 2 and restore from it (R13). HDD 1 holds both the live data and the nightly copies, and the nightly job skips memories, skills and the vault. [Inventory](research/mac-11/phase-1-inventory.md#independent-storage-and-exclusions)
- [ ] Back up the data that lives only on the Mac: focus sessions, coding time, settings and saved plans. [Inventory](research/mac-11/phase-1-inventory.md#mac-data)
- [ ] Finish Syncthing's two skipped checks: sync after a Mac restart, and probing the Pi's ports from its own Wi-Fi. [Plan](superpowers/plans/2026-12-18-triage-2-syncthing.md)
- [ ] Build a portable export and open it without BT. [Acceptance](superpowers/specs/2026-12-20-mac-11-acceptance.md#recovery-and-sign-off)
- [ ] Pass every functional check. [Acceptance](superpowers/specs/2026-12-20-mac-11-acceptance.md#functional-checks)
- [ ] Preserve the old installation, prove it restores, then start clean once the owner authorizes it (owner). [Acceptance](superpowers/specs/2026-12-20-mac-11-acceptance.md#recovery-and-sign-off)
- [ ] Run the 14-day trial against the five adoption targets. The weekly review's test week can overlap it. [Acceptance](superpowers/specs/2026-12-20-mac-11-acceptance.md#adoption-targets-q114-and-q115)
- [ ] Record the owner's acceptance, the release version and the date here (owner).

## 7. After Mac 11

- [ ] Triage 5: add the Claude Code `Stop` hook that keeps repo roadmaps current. It needs only Triage 1, so it can move earlier. [Triage spec](superpowers/specs/2026-12-07-project-triage-design.md#claude-code-hook)
- [ ] Finish a reply on `/chat/ws` after its client drops. Needed before the iPhone app. [T3 step 9](superpowers/plans/2026-12-24-t3-code-adoption.md#9-replies-that-outlive-a-dropped-connection)
- [ ] Mac 12: refresh the [iPhone design](superpowers/specs/2026-10-26-ios-app-design.md). Its model assumptions predate the subscription providers, and it should reuse Mac 11's task store.
- [ ] Mac 12: run the iPhone spike for the locked-phone trigger, alarms, speech and a round trip on cellular. Stop and rethink if the trigger or alarms fail. [Spike](superpowers/specs/2026-10-26-ios-app-design.md#spike-first)
- [ ] Mac 12: build the iPhone app, with reminders that also reach the Mac. [iPhone design](superpowers/specs/2026-10-26-ios-app-design.md#order-of-work)
- [ ] Mac 12: pair a Syncthing app such as Synctrain or VaultSync with the Pi. Test a throwaway folder before syncing the vault.
- [ ] Mac 9: bring voice to the Mac with the iPhone's on-device speech approach. Check the original transport against the Mac 11 runtime first.
- [ ] Mac 9: play a cached acknowledgement as soon as BT hears a request. [TODO](TODO.md)

## 8. Later ideas

Nothing here is scheduled, so these have no checkboxes.

- Slack, Teams and Google Drive, plus more skills and connectors ([TODO](TODO.md)).
- Automations triggered by custom events.
- Focus share per event, and productivity analysis.
- A custom voice for BT, which is optional and heavy work ([TODO](TODO.md)).
- Reading Claude Code, Hermes, OpenClaw and other open source projects for ideas ([TODO](TODO.md)). The T3 Code review was the first of these.

## Done

- [x] Mac 0 to 7: monorepo, app shell, Pomodoro, Calendar, hotkey, chat, context layer and coding tracker.
- [x] Mac 10: the Sand Grid redesign (PR #18), with the Today, Focus, Calendar, Code and BT screens.
- [x] Providers 1: BT on `firefly-pi` behind Tailscale Serve, with nightly backups on HDD 1. Done 2026-12-11 ([plan](superpowers/plans/2026-12-10-firefly-bringup.md)). BT started fresh there with no data moved.
- [x] Providers 2 to 5: the provider interface with Claude, `/mcp` with saved approvals, Codex on app-server, and switching providers with handoff and fallback (PR #26).
- [x] Providers 6: the docs cleanup (PR #30).
- [x] Triage 1: project notes in the vault have an `id` and the agreed frontmatter, and active and paused projects have a roadmap. Done 2026-12-20.
- [x] Triage 2: Syncthing keeps the Obsidian vault in sync between the Mac and the Pi (PR #40). Done 2026-12-20 ([plan](superpowers/plans/2026-12-18-triage-2-syncthing.md)).
- [x] Mac 11 phase 1, apart from the open checks above: local turns with both providers and safe reconnection, in the installed BT Dev and against an isolated Pi pod ([evidence](research/mac-11/phase-1-evidence.md)).
- [x] Mac 11 phase 2, so far: 19 of the 20 [UI review](issues.md) items, and T3 steps 1 to 5 except the leftovers above.

## Decisions

- **T3 Code (2026-12-24).** BT takes T3 Code's ideas and writes its own code. The [plan](superpowers/plans/2026-12-24-t3-code-adoption.md) lists what comes over.
- **Execution (2026-12-20).** The Mac runs interactive agents. Firefly owns shared state, background schedules and explicitly delegated work. Direct provider changes require consent. Background jobs can switch automatically.
- **Distribution (2026-12-20).** Integrate on `development`, promote tested changes to `main` and publish Mac builds from manual version tags. Install updates after owner approval. There is no `development` branch or branch protection yet, so pull requests merge to `main` for now.
- **Project roadmaps (2026-12-17, clarified 2026-12-20).** A marked repository `docs/ROADMAP.md` owns the plan. BT mirrors its open items into the hub note using read-only GitHub access (`BT_GITHUB_TOKEN`). Otherwise the plan lives in the hub note's `## Next`. Sparks, shipped and killed projects need no plan.
- **Automatic statuses (2026-12-17).** After 21 quiet days, pause exploring or building projects. A later commit or owner edit reactivates a paused project. Honor snoozes and seven-day review protection. The owner controls shipped and killed. Keep commit history in git.
- **Voice gap (2026-12-10).** The desktop stays off. Mac 11 is text-only.

## Where the details live

- Mac 11: [specification](superpowers/specs/2026-12-20-mac-11-design.md), [architecture](superpowers/specs/2026-12-20-mac-11-architecture.md), [research register](superpowers/specs/2026-12-20-mac-11-research.md) (the R numbers above), [acceptance protocol](superpowers/specs/2026-12-20-mac-11-acceptance.md) and [design](../design/mac-11/README.md).
- "Mac" numbers: the [Mac client plan](superpowers/plans/2026-10-19-monorepo-and-mac-client.md).
- "Providers" numbers: the [provider spec](superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md).
- "Triage" numbers: the [triage spec](superpowers/specs/2026-12-07-project-triage-design.md).
- "T3" steps: the [T3 Code plan](superpowers/plans/2026-12-24-t3-code-adoption.md).
