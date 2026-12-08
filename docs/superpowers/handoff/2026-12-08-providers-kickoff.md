# Kickoff: BT on the Pi cluster with subscription providers

Date: 2026-12-08. For: a Claude Code agent starting this work.

## Read first, in this order

1. `AGENTS.md`, especially "Learned mistakes/behaviors". Those rules still apply.
2. `docs/superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md` is the spec you are implementing. Read all of it, especially "Policy constraints".
3. `docs/superpowers/specs/2026-12-07-project-triage-design.md` is the next spec. Don't build it yet; read it so the tool layer you build fits it.
4. `docs/superpowers/plans/2026-10-21-auto-deploy-server.md` shows how this repo writes plans and how the NixOS side is organised.

The design was checked against T3 Code (MIT), which solves the same problem. Its References section lists the files to read. To browse them, clone `https://github.com/pingdotgg/t3code` outside this repo. Don't vendor it, and don't use its name or branding.

## Two tracks

The work splits by repo and by what it depends on.

**Track B: provider layer in `bt-assistant`. Start here.**

This track needs no cluster node. It covers spec phases 2–5: the provider interface, `ClaudeProvider` and status checks, `/mcp` with the client-tool relay and the approvals table, `CodexProvider` on `codex app-server`, and switching providers. Develop and test it on the Mac, where `claude` and `codex` are installed and signed in. Work on the branch `feat/subscription-providers`, cut from `main`.

**Track A: cluster node bring-up in the NixOS flake repo, `~/nixos` (`github.com/DiamondJdev/nixos`). Blocked.**

This is spec phase 1: the NixOS modules on the chosen node, aarch64, the pinned `claude` and `codex` CLIs, Tailscale Serve, `bt-deploy`, and NAS backups. It's blocked until the owner names the node. The current `bt-assistant` module lives on the `feat/bt` branch of that repo, not `main`, so check before branching.

## Your first deliverable

1. Ask the owner the questions below before writing any code.
2. Write an implementation plan for **Track B, phase 2 only** (provider interface, `FakeProvider`, `ClaudeProvider`, provider status checks, removing the OpenAI/Ollama tool loop from `respond`). Put it at `docs/superpowers/plans/2026-12-08-provider-interface-and-claude.md`, in the same format as the existing plans: checkbox steps and one task per commit.
3. Stop and wait for the owner to review it.

Later phases each get their own plan, after the previous one has merged.

## Questions to ask the owner first

- Which cluster node runs BT, and how much RAM and what disk does it have? This only blocks Track A, so you can carry on with Track B either way.
- Has he already signed in to `claude` and `codex` on that node and run one prompt through each? If not, that's the first step of Track A.
- Should the OpenAI and Ollama code paths be deleted in phase 2, or kept behind `BT_LLM_PROVIDER` until the Pi deployment is proven? The spec allows either.

## Hard rules

- **No API keys anywhere.** Don't add `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` to code, config, tests or `.env.example`. Never suggest buying one as a workaround.
- **Never read, copy or parse** `~/.claude/` or `~/.codex/auth.json`. Use the official CLIs, the Claude Agent SDK and `codex app-server` only. Sign-in and status go through their own commands.
- **Tests must not call real models.** Use fake CLIs, replay fixtures and `FakeProvider`. Real-model checks belong only in the smoke script, which isn't run in CI.
- **Don't touch the Obsidian vault.** It's outside this phase.
- **Don't commit** `docs/superpowers/plans/2026-10-27-pr-preview-pipeline.md`. It's untracked and unrelated.
- Keep diagnostics content-free: timings and counts only, never message text or tool arguments.
- Run server tests with `uv run python -m pytest -q` from `server/`, and Swift tests with `--scratch-path /tmp/btkit-build`, as `AGENTS.md` says.

## Done for phase 2 means

- Typed chat in the Mac app works end to end through `ClaudeProvider`, with streaming text and the memory and skill tools.
- `/ready` and the `hello` frame report provider status.
- All server tests pass, and the new ones use fakes or replays only.
- `README.md` and `AGENTS.md` are updated for the parts phase 2 changes.
