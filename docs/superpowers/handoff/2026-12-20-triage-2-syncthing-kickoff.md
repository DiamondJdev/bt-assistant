# Kickoff: Triage 2, Syncthing beside BT

Date: 2026-12-20. For: a Claude Code agent executing the Triage 2 plan.

Execute [2026-12-18-triage-2-syncthing.md](../plans/2026-12-18-triage-2-syncthing.md), Tasks 1 to 5. When you finish, the Obsidian vault syncs between the Mac and BT's volume on `firefly-pi`, and the PR is open for the owner.

The plan is reviewed and merged (PR #38). Nothing in it has been executed. There is no Syncthing on the Mac or the Pi yet.

## Read first, in this order

1. `AGENTS.md`, especially "Learned mistakes/behaviors".
2. The plan, all of it, before running anything. "Global Constraints" and "Stop conditions" apply to every task.
3. The "Sync" section of [the triage spec](../specs/2026-12-07-project-triage-design.md).
4. [docs/DEPLOYMENT.md](../../DEPLOYMENT.md), which you update in Task 5.
5. In the Firefly repo (`~/Documents/firefly`): `AGENTS.md`, `docs/hosting-an-app.md` and `deploy/ship.sh`. Change nothing there.

## Skills to use

Invoke each with the Skill tool at the point given.

| When | Skill | Why |
| --- | --- | --- |
| Before Task 1 | `superpowers:using-git-worktrees` | Work on a new branch, `feat/triage-2-syncthing`, cut from `origin/main`. |
| Tasks 1 to 5 | `superpowers:executing-plans` | Run the plan inline. The plan's header recommends `subagent-driven-development`, but almost every step needs the owner's approval or hands, which a subagent can't get. |
| Task 1, and any change to the plan | `ponytail:ponytail` | Add the one container and nothing else. The init container, dry run and digest script were cut on purpose. |
| Any failure | `superpowers:systematic-debugging` | Find the cause before changing anything. Check the stop conditions first. |
| Task 4, Step 3 | `anthropic-skills:built-in-browser` | Only if the owner wants you to work in the Pi's web UI at `http://localhost:8385`. |
| Before calling a task done | `superpowers:verification-before-completion` | Compare the real output with the plan's "Expected" line. |
| Task 5, Step 4, and the PR text | `humanizer:humanizer` | Required before editing anything under `docs/` or writing the PR. |
| At the end | `handoff` | Runs `code-review` and `ponytail:ponytail-review`, then drafts the PR. Use it instead of `superpowers:finishing-a-development-branch`. |

`superpowers:test-driven-development` doesn't apply, because the plan changes a manifest and docs and no code. The checks in each task take its place.

## Who does what

- **You, without asking:** Task 1, and the local read-only checks.
- **You, after a yes for that one run:** the eight numbered approvals. Show the exact command each time. Approval for one run never covers the next, even in auto mode.
- **The owner:** quitting Obsidian, installing Syncthing, the macOS permission prompt, accepting device IDs, and restarting the Mac.

## Before you start

- Docker Desktop must be running for `ship.sh`. It was off on 2026-12-20.
- In a new worktree, run `uv sync --python 3.14` from `server/` before `make test SUITE=server`.
- Ship from your feature branch in Task 3. The PR comes at the end, after the checks on real devices.

## Things the plan doesn't spell out

- **Obsidian stays closed from Task 2 until Task 4, Step 7 passes.** Any edit in between makes the file lists differ, which is a stop condition. To shorten that, you can do Task 3 before Task 2: the Pi's Syncthing can't reach the Mac until they are paired. Task 2 must still finish before Task 4.
- **Keep `before.sha` in `~/vault-backups/`, not the scratchpad.** Task 4 needs it, and a new session gets a new scratchpad.
- **Run the SSH tunnel in the background** and close it when Task 4 is done. Task 4, Step 9 and the Versions button on the Pi both need it open.
- **Change both folders to Send & Receive only after Step 7 prints `same`.** Before that, the one-way folder types are what protect the Mac's notes.
- **The repo is public.** Keep device IDs, the tailnet address, note names and details about the owner's accounts or backups out of commits, the PR and logs.

## Checked, and not checked

Checked on 2026-12-20:

- The image digest matches Syncthing 2.2.0 and includes arm64.
- The container block fits `deploy/firefly.yaml` and passes the check in Task 1, Step 2.
- The hash commands work on the Mac's vault and covered 280 files.

Not checked, so watch for surprises:

- Syncthing running on the Pi.
- The exact names of settings in the Mac app and the web UI, including "Start at login".
- Pairing over the tailnet address.

## Out of scope

- The iPhone. It moved to step 11 in [ROADMAP.md](../../ROADMAP.md).
- `BT_VAULT_DIR`, the project index and any BT code that reads the vault. That is Triage 3.
- Triage 1's changes to the notes themselves.
- `docs/superpowers/plans/2026-10-27-pr-preview-pipeline.md`. It is untracked and unrelated, so don't commit it.

## Done means

- The vault is identical on the Mac and the Pi, and an edit on either one reaches the other within a minute.
- A deleted note was restored from the Pi, and an overwritten one was visible in the Mac's versions.
- A conflicting edit kept both versions.
- Sync came back by itself after the pod restarted and after the Mac restarted.
- Ports 8384 and 22000 are closed from the LAN, and 8384 is closed from the tailnet.
- `docs/DEPLOYMENT.md` is updated, roadmap step 4 is ticked, and the owner has approved the PR. Don't merge it unless the owner asks.

## First action

Create the worktree and do Task 1. Then show the owner the diff and ask for approval 1.
