# Roadmap

Updated 2026-12-10. This file sets the order of the remaining work. It merges three sources that each number their own phases:

- The Mac client plan: [2026-10-19-monorepo-and-mac-client.md](superpowers/plans/2026-10-19-monorepo-and-mac-client.md), called "Mac" below.
- The provider spec: [2026-12-07-pi-and-subscription-providers-design.md](superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md), called "Providers".
- The triage spec: [2026-12-07-project-triage-design.md](superpowers/specs/2026-12-07-project-triage-design.md), called "Triage".

Each spec keeps the detail for its phases. When a phase finishes, tick it here and record the details in its own plan.

## Done

- Mac 0 to 7: monorepo, app shell, Pomodoro, Calendar, hotkey, chat, context layer, coding tracker.
- Mac 10: the Sand Grid redesign (PR #18). Today, Focus, Calendar, Code and BT screens exist. [PLACEHOLDERS.md](PLACEHOLDERS.md) lists what still runs on sample data.
- Providers 2 to 5: the provider interface with Claude, `/mcp` with saved approvals, Codex on app-server, and switching providers with handoff and fallback (PR #26).
- Providers 6: the docs cleanup (PR #30).

## Order

1. ~~Providers 6: docs cleanup.~~ Done in PR #30.
2. **Providers 1: Firefly bring-up.** BT as one container on `firefly-pi` in the owner's Firefly k3s cluster, with its state on HDD 1, reachable only through Tailscale Serve, both CLIs pinned and signed in, nightly SQLite backups, and the move off the NixOS desktop. The provider spec's Deployment section and phase 1 have the details (rewritten 2026-12-10). Needs HDD 1 mounted on `firefly-pi` first. Triage sync and the iPhone app both need a server that is always on.
3. **Triage 1: conventions and migration.** Mostly the owner's own work in the vault: hand-convert 3 to 5 projects, then approve agent-drafted frontmatter for the rest. It needs no code, so the owner can start it any time, alongside steps 1 and 2.
4. **Triage 2: Syncthing**, as a second container in BT's pod, paired with the Mac and the iPhone. Needs step 2.
5. **Triage 3: index, API and tools** (`bt/projects/`, `/projects`, `project_*` tools over chat and `/mcp`).
6. **Mac 8: Today events.** The Today screen exists; what is missing is BT starting turns itself: proactive event turns with a per-hour cap and quiet hours, starting focus from an event, and auto-tagging. It comes before Triage 4 because the weekly review thread is a BT-started turn.
7. **Triage 4: review loop.** The review card on Today and the weekly thread. Use it for a week before going further.
8. **Triage 5: Projects screen** on the Mac. Settle the open question about the Code screen below first.
9. **Triage 6: automatic signals.** Commits and coding time update `last_touched`. Needs the VS Code extension to send the workspace path, which PLACEHOLDERS.md also asks for (commit counts on the Code screen).
10. **Triage 7: portfolio export** of public projects.
11. **Mac 11: iPhone app**, from [the iOS design](superpowers/specs/2026-10-26-ios-app-design.md). Refresh the spec first (see below). The server to-do store it needs also replaces the sample to-dos on Today.
12. **Mac 9: voice on the Mac.** Reuse the iPhone's on-device speech and send text over `/chat/ws`, instead of the `/voice/ws` wire format the Mac plan named (see below).

The Mac plan's later goals (focus share of a calendar event, "when am I most productive?", morning briefings) fit into step 6 or after step 7. The placeholder items in PLACEHOLDERS.md can be picked up between steps when a screen is being touched anyway.

## Open questions for the owner

- **Projects screen and Code screen.** The Code screen already tracks projects with roadmaps, saved in `SavedPlans` on the Mac. Triage makes the vault the source of truth for projects. Decide before step 8 whether the Code screen's projects move to the vault index, link to it, or stay separate.
- **Voice.** Server voice runs only with `BT_LOCAL=1` on Ollama, and the Pi will not run Ollama. The rewritten Deployment section makes the Pi the only BT server, so server voice ends when the desktop service stops in step 2, until on-device speech arrives in steps 11 and 12. Confirm that gap is acceptable, or keep the desktop running for voice with its own separate transcripts.
- **iOS spec refresh.** It assumes OpenAI models and the escalation rules, which the subscription providers replaced. It needs a pass for Claude and Codex, switching, and the Pi host before step 11.
- **Triage spec status.** It is still marked draft. Approve it, or change it, before step 4.
- **Firefly storage.** Step 2 needs HDD 1 mounted on `firefly-pi` with local-path volumes on it, and later the restic backups to HDD 2. Both are Firefly work.
