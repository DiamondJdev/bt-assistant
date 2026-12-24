<!-- bt-project: bt -->
# Roadmap

Updated 2026-12-24. Mac 11 is the next milestone. The [product specification](superpowers/specs/2026-12-20-mac-11-design.md) sets its scope. The original phase names below keep earlier plans traceable.

- The Mac client plan: [2026-10-19-monorepo-and-mac-client.md](superpowers/plans/2026-10-19-monorepo-and-mac-client.md), called "Mac" below.
- The provider spec: [2026-12-07-pi-and-subscription-providers-design.md](superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md), called "Providers".
- The triage spec: [2026-12-07-project-triage-design.md](superpowers/specs/2026-12-07-project-triage-design.md), called "Triage".

For Mac 11, use the December 20 documents wherever an earlier plan differs. Tick each milestone only after verifying its completion.

## Done

- Mac 0 to 7: monorepo, app shell, Pomodoro, Calendar, hotkey, chat, context layer, coding tracker.
- Mac 10: the Sand Grid redesign (PR #18). Today, Focus, Calendar, Code and BT screens exist. [PLACEHOLDERS.md](PLACEHOLDERS.md) lists what still runs on sample data.
- Providers 2 to 5: the provider interface with Claude, `/mcp` with saved approvals, Codex on app-server, and switching providers with handoff and fallback (PR #26).
- Providers 6: the docs cleanup (PR #30).
- Providers 1: BT on `firefly-pi` ([plan](superpowers/plans/2026-12-10-firefly-bringup.md)).
- Triage 1: every project note in the vault has an `id` and the agreed frontmatter.
- Triage 2: Syncthing keeps the Obsidian vault in sync between the Mac and the Pi (PR #40).

## Order

- [x] 1. **Providers 6: docs cleanup.** Done in PR #30.
- [x] 2. **Providers 1: Firefly bring-up.** Done 2026-12-11: BT runs on `firefly-pi` behind Tailscale Serve, with nightly backups on HDD 1. The NixOS desktop was offline, so BT started fresh on the Pi with no data moved; the owner still has to disable `services.bt-assistant` and `services.bt-deploy` there.
- [x] 3. **Triage 1: conventions and migration.** Done 2026-12-20: the project notes in the vault have an `id` and the agreed frontmatter. Active and paused projects have a roadmap, in their repo's `docs/ROADMAP.md` with a `bt-project` marker or in the hub note. Sparks, shipped and killed projects don't need one.
- [x] 4. **Triage 2: Syncthing.** Done 2026-12-20 ([plan](superpowers/plans/2026-12-18-triage-2-syncthing.md)): Syncthing runs as a second container in BT's pod and syncs the Obsidian vault with the Mac over Tailscale. Two checks were skipped: sync after a Mac restart, and probing the Pi's ports from its own Wi-Fi. The iPhone joins in Mac 12.

## Next milestone

- [ ] 5. **Mac 11.** Rebuild the installed macOS client and deliver its supporting services. Close after the integrated 14-day trial, recovery test and acceptance review.

Read the [product specification](superpowers/specs/2026-12-20-mac-11-design.md), [architecture](superpowers/specs/2026-12-20-mac-11-architecture.md), [research register](superpowers/specs/2026-12-20-mac-11-research.md) and [acceptance protocol](superpowers/specs/2026-12-20-mac-11-acceptance.md). These are plans for review. The current app and live deployment still follow the earlier architecture.

### Proposed sequence within Mac 11

The phases share one release decision. Start technical validation with R1 to R5. Schedule a separate session for navigation, visual design and mockups before committing to the screen layouts.

| Phase | Work and dependencies | Evidence to move forward |
| --- | --- | --- |
| 1. Runtime and installation | Isolate BT Dev from production. Establish the Mac interactive runtime, Firefly connection, separate provider logins, local tools, permissions and backup inventory. Validate the tag-based release path early. | Launch at login, run a local turn, disconnect and reconnect safely. |
| 2. Chat and durable work | Build on phase 1 for branches, attachments, provider controls, Inbox, approvals, isolated temporary chats, delegated jobs, skills and memory. Add several chats at once, a queued follow-up, search across every chat and the rest of the [T3 Code list](superpowers/plans/2026-12-24-t3-code-adoption.md). | Resume a conversation, approve a subset and retry without duplicating work. |
| 3. Projects and tasks | Bring Triage 3 and 6 into Mac 11. Build the index, `/projects`, `project_*` tools through chat and `/mcp`, nightly repo checks, status rules, consolidated Projects, semantic retrieval and native tasks. Extend the editor heartbeat with workspace identity. | Inspect a project from vault to app, verify activity and check a read-only roadmap mirror. |
| 4. Calendar, Focus and sources | Connect native tasks and projects to EventKit and Pomodoro. Include Obsidian, GitHub, Gmail and weather. Verify university email, assignments and deadlines wherever access permits. | Prepare a study session, revise a tentative schedule and approve only selected events. Record R6 coverage. |
| 5. Home and proactive work | Fold Mac 8 and Triage 4 into the new Home and Inbox. Connect event tagging, event-to-focus, scheduled briefings, significant changes, custom schedules, notification priority, quiet hours and usage-aware routing. Exercise weekly review and undo for a week. The [scheduler](superpowers/plans/2026-12-24-t3-code-adoption.md#6-scheduler) comes first and is built early, because the briefing and Inbox's hourly checks both need it. | Test live as capabilities land. Verify real briefing data, bounded retries and behavior on a sleeping Mac. |
| 6. Cutover and evaluation | Verify updates, portable exports and recovery. Back up before an authorized clean start. Evaluate the integrated candidate with both runtimes. | All functional checks and five adoption targets pass with no release blockers. |

Phase 1 status, December 22, 2026: local turns with both providers and safe reconnection passed in the installed BT Dev and against an isolated Pi pod. Launch at login passed only with a simulated login event. A real restart, login item revocation and running beside the production app are still open. See the [evidence](research/mac-11/phase-1-evidence.md).

The review week can overlap the integrated trial if the full candidate is ready. Research and implementation still need evidence. Do not use sample records as proof of a working integration.

## After Mac 11

- [ ] 6. **Triage 5.** Add the Claude Code `Stop` hook for marked repositories. It only needs Triage 1 and can move earlier independently.
- [ ] 7. **Mac 12.** Refresh the [iPhone design](superpowers/specs/2026-10-26-ios-app-design.md) for the new runtimes and reuse Mac 11's server task store. Pair a Syncthing app with the Pi and test a throwaway folder before syncing the vault. Candidates include Synctrain and VaultSync.
- [ ] 8. **Mac 9.** Bring voice to the Mac using the iPhone's on-device speech approach. Reassess the original transport against the Mac 11 runtime.

Later candidates include Slack, Teams, Google Drive, custom event automations, focus share per event and productivity analysis. The [placeholder inventory](PLACEHOLDERS.md) describes the current app.

## Decisions

- **T3 Code (2026-12-24).** BT takes T3 Code's ideas and writes its own code. The [plan](superpowers/plans/2026-12-24-t3-code-adoption.md) lists what comes over and in what order.
- **Execution (2026-12-20).** The Mac runs interactive agents. Firefly owns shared state, background schedules and explicitly delegated work. Direct provider changes require consent. Background jobs can switch automatically.
- **Distribution (2026-12-20).** Integrate on `development`, promote tested changes to `main` and publish Mac builds from manual version tags. Install updates after owner approval.
- **Project roadmaps (2026-12-17, clarified 2026-12-20).** A marked repository `docs/ROADMAP.md` owns the plan. BT mirrors its open items into the hub note using read-only GitHub access (`BT_GITHUB_TOKEN`). Otherwise the plan lives in the hub note's `## Next`. Sparks, shipped and killed projects need no plan.
- **Automatic statuses (2026-12-17).** After 21 quiet days, pause exploring or building projects. A later commit or owner edit reactivates a paused project. Honor snoozes and seven-day review protection. The owner controls shipped and killed. Keep commit history in git.
- **Voice gap (2026-12-10).** The desktop stays off. Mac 11 is text-only.

## Outstanding dependencies

- Finish a reply on `/chat/ws` after its client drops, before Mac 12 ([plan](superpowers/plans/2026-12-24-t3-code-adoption.md#9-replies-that-outlive-a-dropped-connection)).
- Refresh the iOS spec before Mac 12. Its model and escalation assumptions predate the subscription providers.
- Verify independent Firefly backups before Mac 11 cutover. HDD 1 holds both the volume and nightly copies. Firefly's restic copy to HDD 2 needs separate verification.
