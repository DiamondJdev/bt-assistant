<!-- bt-project: bt -->
# Roadmap

Updated 2026-12-20. This file sets the order of the remaining work. It merges three sources that each number their own phases:

- The Mac client plan: [2026-10-19-monorepo-and-mac-client.md](superpowers/plans/2026-10-19-monorepo-and-mac-client.md), called "Mac" below.
- The provider spec: [2026-12-07-pi-and-subscription-providers-design.md](superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md), called "Providers".
- The triage spec: [2026-12-07-project-triage-design.md](superpowers/specs/2026-12-07-project-triage-design.md), called "Triage".

Each spec keeps the detail for its phases. When a phase finishes, tick it here and record the details in its own plan.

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
- [x] 4. **Triage 2: Syncthing.** Done 2026-12-20 ([plan](superpowers/plans/2026-12-18-triage-2-syncthing.md)): Syncthing runs as a second container in BT's pod and syncs the Obsidian vault with the Mac over Tailscale. Two checks were skipped: sync after a Mac restart, and probing the Pi's ports from its own Wi-Fi. The iPhone joins in step 11.
- [ ] 5. **Mac 11: macOS client redesign.** Overhaul the app's navigation and everyday workflows. Start with opening BT, resuming a conversation, and handling approvals. Then redesign Today, Calendar, Focus, and Code around the data and actions available in the app. Build the proactive Today interactions, weekly review, and Projects screen into the redesigned app as those phases land.
- [ ] 6. **Triage 3: index, API, tools and repo check** (`bt/projects/`, `/projects`, `project_*` tools over chat and `/mcp`). Includes the nightly GitHub check that copies repo roadmaps into hub notes and updates `last_touched`, and the automatic statuses. Needs a read-only `BT_GITHUB_TOKEN`.
- [ ] 7. **Mac 8: Today events.** The Today screen exists; what is missing is BT starting turns itself: proactive event turns with a per-hour cap and quiet hours, starting focus from an event, and auto-tagging. It comes before Triage 4 because the weekly review thread is a BT-started turn.
- [ ] 8. **Triage 4: review loop.** The review card on Today and the weekly thread, with undo for BT's automatic status changes. Use it for a week before going further.
- [ ] 9. **Triage 5: Claude Code hook.** A global `Stop` hook that asks Claude to update `docs/ROADMAP.md` in repos with a `bt-project` marker and does nothing elsewhere. It needs only step 3's markers, so it can move earlier.
- [ ] 10. **Triage 6: Projects screen and coding time.** The Projects screen on the Mac; the Code screen reads repo roadmaps instead of `SavedPlans`; coding time updates `last_touched`. Coding time needs the VS Code extension to send the workspace path, which PLACEHOLDERS.md also asks for (commit counts on the Code screen).
- [ ] 11. **Mac 12: iPhone app**, from [the iOS design](superpowers/specs/2026-10-26-ios-app-design.md). Refresh the spec first (see below). The server to-do store it needs also replaces the sample to-dos on Today. This step also brings the Obsidian vault to the iPhone: pair a Syncthing app with the Pi, and try it on a throwaway folder first. Synctrain and VaultSync are the candidates.
- [ ] 12. **Mac 9: voice on the Mac.** Reuse the iPhone's on-device speech and send text over `/chat/ws`, instead of the `/voice/ws` wire format the Mac plan named (see below).

The Mac plan's later goals (focus share of a calendar event, "when am I most productive?", morning briefings) fit into Mac 8 (Today events) or after Triage 4 (the review loop). The placeholder items in PLACEHOLDERS.md can be picked up between steps when a screen is being touched anyway.

## Decisions

- **Project roadmaps (2026-12-17).** Each project's roadmap has one copy. A project with a repo keeps it in the repo's `docs/ROADMAP.md`, the hub note shows a read-only copy BT writes, and agents never read outside their repo for it. A project without a repo keeps it in the hub note's `## Next`. The Code screen's roadmaps move from `SavedPlans` to the repo file. This settles the question about the Projects and Code screens.
- **Which projects need a roadmap (2026-12-20).** Sparks, shipped and killed projects don't. A project with a repo can keep its roadmap in the hub note by leaving `docs/ROADMAP.md` out of the repo. This relaxes the 2026-12-17 decision above.
- **Automatic statuses (2026-12-17).** BT pauses a project after 21 quiet days and sets it back to `building` when commits arrive, without asking. `shipped` and `killed` stay the owner's call in the weekly review. Commits don't get log lines; git keeps that history.
- **Voice gap (2026-12-10).** The owner accepts losing server voice when the desktop stops, until on-device speech arrives in step 12. The desktop does not keep running for voice.

## Open questions for the owner

- **iOS spec refresh.** It assumes OpenAI models and the escalation rules, which the subscription providers replaced. It needs a pass for Claude and Codex, switching, the Pi host, and vault sync on the iPhone before step 11.
- **Firefly backups.** HDD 1 is mounted and holds BT's volume. BT's nightly copies sit on that same drive until Firefly's restic job copies volumes to HDD 2. That job is Firefly work.
