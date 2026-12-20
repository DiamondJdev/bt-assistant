# Project triage: design

Date: 2026-12-07. Status: approved 2026-12-18. Revised 2026-12-17: a project with a repo keeps its roadmap in the repo, statuses change without the owner, and git history replaces per-commit log lines. Revised 2026-12-20: the vault syncs between the Mac and the Pi only; the iPhone waits for the iPhone app step in the [roadmap](../../ROADMAP.md). Sparks, shipped and killed projects don't need a roadmap, and a project with a repo can keep its roadmap in the hub note.

Depends on [BT on a Raspberry Pi with subscription providers](2026-12-07-pi-and-subscription-providers-design.md) for the MCP endpoint, the `needs_approval` tool flag and the saved approval requests.

## Why

The owner keeps every idea, startup idea and project in his Obsidian vault under `Personal Projects/`, but doesn't keep those notes up to date, so they aren't useful. He wants one place to see what exists, what state it's in and what's next, and agents that can read and update it.

The underlying problem is maintenance, not display. A project page nobody opens is the same as a vault nobody updates. So BT has to **start the review** and **record progress itself**, and the owner's job shrinks to the decisions BT can't make from activity alone.

Keeping two copies of a plan in step is the other half of the problem. Each project's roadmap therefore has exactly one copy: in its repo when that repo has a marked `docs/ROADMAP.md`, otherwise in its hub note. Agents working in a repo with that file never need to read outside it.

## Success for version 1

1. Every project in `Personal Projects/` shows up in BT with a status and a last-touched date.
2. Statuses follow activity without the owner: a quiet project becomes `paused`, and a paused project with new commits becomes `building`.
3. Once a week, BT shows what it changed and the calls it can't make (stale sparks, `shipped`, `killed`), and the owner answers each in a few seconds.
4. "BT, idea: …" creates a spark note in the vault that shows up in Obsidian on his Mac.
5. An agent working in a repo with a marked `docs/ROADMAP.md` keeps that file current. For any other project, agents read and update the hub note through MCP.

## Non-goals

- Replacing Obsidian. The vault stays fully editable by hand and is the source of truth for everything except roadmaps kept in a repo.
- Task management for school or work. That's the to-do list from the iOS design.
- Due dates or a schedule for projects. The vault notes say due-date tracking isn't built yet; keep the format extensible but don't add a schema for it.
- Push notifications. The iOS design rules them out. Reviews show up in BT.
- A log line for every commit. Git already keeps that history.

## Anti-goals

- BT rewriting sentences the owner wrote, or padding notes. Same rule as the vault's agent rules.
- BT deleting anything from the vault. "Kill" is a status, not a delete.
- Bringing up stale projects while answering an unrelated question.
- A review that grows into a chore. If it takes more than about a minute a week, it has failed.
- Agents in a repo reading vault files or other repos for a project's plan. When the plan is in the hub note, they use the `project_*` tools.

## Vault conventions

### What counts as a project

A note anywhere under `Personal Projects/` is a project if its frontmatter has an `id`. BT ignores notes without one, such as a project's own documents and `Project Idea dump.md`.

- **A small project** is a single note, `X.md`. New sparks start here.
- **A bigger project** is a folder, `X/`, with a hub note `X/X.md`. Other notes in the folder are its documents.
- **A group folder** holds several projects and has no hub note of its own. `Aerospace/` holds `Rocket.md` and `AI Drone/AI Drone.md`.
- **Reference notes** have `type: reference` and no `status`. BT leaves them out of project lists, automatic statuses and reviews.

### Frontmatter (flat)

BT's existing parser (`bt/library.py::parse_frontmatter`) handles flat `key: value` pairs, so project frontmatter stays flat:

```yaml
---
id: car-wash-pos            # stable slug, survives renames
status: exploring           # spark | exploring | building | paused | shipped | killed
type: startup               # startup | project | hobby | tool | reference
created: 2026-10-14
last_touched: 2026-11-30
repo: https://github.com/diamondjdev/...
---
```

### Body sections

- `## Brief`: what it is, the goal and constraints. Written by the owner or drafted by an agent with his approval. This is what agents read first.
- `## Next`: depends on where the project keeps its roadmap (see Roadmaps below).
  - **In the hub note:** this checklist (`- [ ] …`) is the project's roadmap. The owner ticks items in Obsidian; BT and agents tick or add items without asking.
  - **In the repo:** BT writes this section as a read-only copy of the repo roadmap's open items, under the line `_Copied from docs/ROADMAP.md. Edit it there._` BT overwrites the section on each refresh, so edits made here are lost.
- `## Log`: append-only. It records what git doesn't: status changes, review answers, and progress on projects without a repo. Lines look like `- 2026-12-07 (bt): paused after 21 quiet days` or `- 2026-12-07 (claude-code): drafted the market brief`.

Everything else in the note belongs to the owner and BT never edits it.

## Roadmaps

Sparks, shipped and killed projects don't need a roadmap. Any other project has one, in its repo or in its hub note.

A roadmap in a repo lives at `docs/ROADMAP.md`. The file opts in to BT with an HTML comment on its first line, which GitHub doesn't render:

```markdown
<!-- bt-project: car-wash-pos -->
# Roadmap

- [x] Pick the first controller and payment setup
- [ ] Build the investor prototype
```

- The `bt-project` id must match the hub note's `id`.
- Open items are `- [ ]` lines and done items are `- [x]` lines. BT reads only those. The rest of the file (headings, notes, links to plans) is free-form.
- Agents working in the repo tick and add items as part of their normal work and commit the file with the code. They don't need BT, MCP or the vault to do it.
- Without the marker, BT and the hook leave the repo's files alone. Work and school repos never get one.

Without a marked file in a repo, the roadmap is the hub note's `## Next`, and agents reach it through the `project_*` tools.

## Sync

BT runs as a pod on `firefly-pi` (see the providers spec, Deployment). Syncthing runs as a second container in BT's pod, sharing the `bt-data` volume, with the vault at `/data/vault` and Syncthing's own config and keys at `/data/syncthing`. Both containers run as the same user, so BT can write the files Syncthing syncs. The pod uses the host network, so the Mac reaches Syncthing over Tailscale, and its web UI binds to loopback only. The Mac runs Syncthing too. Only the vault folder is shared. Syncthing keeps old versions only of changes that arrive from another device, so versioning is on at both ends; the Mac's copy is what protects notes from a bad write by BT. BT finds the vault through a `BT_VAULT_DIR` setting.

Revised 2026-12-10. The first draft ran Syncthing as a NixOS service on the node. A container keeps it in BT's manifest and on BT's volume, so Firefly's NixOS config doesn't change and the vault is backed up with the rest of BT's state.

Syncthing conflict files (`*.sync-conflict-*`) are never indexed. They show up as a "sync conflict" card in Today with the two paths.

## Server

### Index

A new `bt/projects/` module:

- Watches `Personal Projects/` (inotify, with a 5-minute full rescan as a backup) and stores an index in SQLite: id, path, frontmatter, the `## Next` items, the last log line, and a hash of the body without `## Log` and without a copied `## Next`.
- **Last touched without extra work:** when the body hash changes and BT didn't make the edit, `last_touched` is set to today. Owner edits in Obsidian count automatically and BT's own writes don't.
- The index can always be rebuilt from the files and GitHub. Deleting it is safe.

### Repo check

Once a night, and when the owner asks for a refresh, BT checks each project that has a `repo`:

- It fetches `docs/ROADMAP.md` and the date of the newest commit on the default branch through the GitHub API, using conditional requests (ETags) so an unchanged repo costs almost nothing. With about 15 projects, that's about 30 requests a night.
- A newer commit than `last_touched` moves `last_touched` to the commit date. No log line is written for commits.
- When the roadmap's open items changed, BT rewrites the hub note's copied `## Next`.
- A repo without `docs/ROADMAP.md` is fine: BT leaves `## Next` alone.
- A file without the matching `bt-project` marker is ignored, and the project shows "roadmap not linked" in the Projects screen.
- Access uses a fine-grained GitHub token with read-only access to repository contents, stored as `BT_GITHUB_TOKEN` in BT's Secret. Without the token BT skips this check and logs why once at startup. The startup check that refuses provider API keys doesn't apply to this token.

### Automatic statuses

After each index rescan and repo check, BT applies these rules and logs each change it makes:

| Rule | Change |
| --- | --- |
| `exploring` or `building`, untouched for 21 days | becomes `paused` |
| `paused`, with a commit or an owner edit newer than the pause | becomes `building` |

BT never sets `shipped` or `killed`, and never changes a `spark`. Those calls go to the weekly review. A project the owner snoozed or kept in the last 7 days isn't paused.

### Writes

- BT only changes frontmatter fields, ticks or adds `## Next` items (when the hub note holds the roadmap), rewrites a copied `## Next`, and appends to `## Log`. It never writes to a repo.
- Writes are atomic (write a temp file, then rename) and check the file's mtime first. If the file changed since it was read, BT re-reads it and re-applies the change, or gives up and says so.
- New notes (sparks, migration hub notes) follow the vault rules: the parent folder's casing, no new top-level folders, and attachments next to the note.

### API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/projects?status=&type=&stale=` | List with summary fields |
| GET | `/projects/{id}` | Full project: frontmatter, brief, next, recent log |
| PATCH | `/projects/{id}` | `status`, `next_add`, `next_done`, `log` |
| POST | `/projects` | New spark: `title`, optional `brief` |
| POST | `/projects/refresh` | Run the repo check now |
| GET | `/projects/review` | This week's review queue |

`next_add` and `next_done` are refused for a project whose roadmap is in its repo, with a message pointing at the repo's `docs/ROADMAP.md`.

### Tools

Declared with `@tool`, so they're available in BT chat and over `/mcp` to outside agents:

- `project_list(status?, stale?)` and `project_get(id)`: no approval.
- `project_add_spark(title, brief?)`: no approval, because capture has to be instant.
- `project_update(id, …)`: no approval for `## Next` edits, log appends, or status changes to `exploring`, `building` or `paused`. Setting `shipped` or `killed` needs approval. Approvals use the saved approval requests from the providers spec, so a change an agent proposes overnight waits in BT until the owner answers it from any device.

## Claude Code hook

A global `Stop` hook in the owner's `~/.claude/settings.json` keeps repo roadmaps current without Claude Code having to remember:

1. It exits at once unless the session's git root has a `docs/ROADMAP.md` whose first line is a `bt-project` marker. Work and school repos never get past this check.
2. If the session changed files in the repo and `docs/ROADMAP.md` wasn't among them, it blocks the stop once, asking Claude to tick finished items and add new ones in `docs/ROADMAP.md`, or to say none changed.
3. When the hook input has `stop_hook_active` set, it exits without blocking, so it can't loop.

The hook runs locally and makes no network calls. BT sees the result at its next repo check.

## Review loop

- **What it holds:** the changes BT made on its own since the last review, each with an undo button; sparks older than 14 days ("promote or kill"); and projects paused for more than 60 days ("keep paused, or kill?").
- **Where it shows up:** a card in Today with one row per item, plus one BT-started thread a week ("I paused two projects and one spark is waiting. Want to go through them?"). Both use the same endpoint.
- **Answers:** keep (sets `last_touched` to today and logs "reviewed"), pause, kill, ship, or snooze (hides the row for 7 days). Undoing an automatic pause restores the old status and counts as keep, so the project isn't paused again the next night.
- The context snapshot fragment for chat is one line ("Projects: 2 building, 3 paused"). BT brings it up only when the owner asks about projects or opens the review, never unprompted (see Anti-goals).

## Mac app

- A new `Screens/Projects` screen in Sand Grid style: a status board, sorted by staleness inside each column. A detail pane shows the brief, the next checklist and the log.
- The review card goes on the existing Today screen.
- No editing of the brief in the app. "Open in Obsidian" uses an `obsidian://` link instead.
- The Code screen's roadmaps move out of `SavedPlans`. For a tracked repo with a `bt-project` marker, the Code screen reads `docs/ROADMAP.md` from the local clone, and `roadmap_create` and `roadmap_update` write that file instead of `SavedPlans`. The owner commits the change with the rest of his work.

## Order of work

1. **Conventions + migration.** Turn 3–5 real projects into hub notes by hand, then use an agent to draft frontmatter for the rest. The owner approves each file, and many will go straight to `killed`. Each project that keeps its roadmap in its repo gets a `docs/ROADMAP.md` with the marker and its open items as a checklist, committed in that repo. Sparks, shipped and killed projects don't need one.
2. **Sync.** The Syncthing container in BT's pod, paired with the Mac; check that an edit made on either one appears on the other.
3. **Index + API + tools + repo check.** Including last-touched detection, the copied `## Next`, automatic statuses and safe writes.
4. **Review loop.** The Today card and the weekly thread. *Use it for a week before going further.*
5. **Claude Code hook.** It needs only step 1's markers, so it can be done any time after that.
6. **Projects screen and coding time.** The Projects screen on the Mac, the Code screen reading repo roadmaps, and coding-tracker time on a project's repo updating `last_touched`. Coding time needs the VS Code extension to send the workspace path.

## Tests

- Parser and writer round trips on real-looking notes: the owner's text before, inside and after the managed sections stays byte-for-byte the same.
- What counts as a project: notes with an `id` are found at any depth, notes without one are ignored, and `type: reference` notes stay out of project lists and reviews.
- Concurrent edit: a file changes between read and write, and BT re-applies or gives up.
- Last-touched: an owner edit counts; a BT write, including a copied `## Next`, doesn't.
- Roadmap copy: the open items of a fixture `docs/ROADMAP.md` appear in `## Next`; a file without the marker, or with a different id, is ignored; with no file, `## Next` is left alone and still accepts `next_add` and `next_done`.
- Automatic statuses: 21 quiet days pause a `building` project; a later commit sets it back to `building`; sparks, snoozed projects and recently kept projects are left alone; `shipped` and `killed` are never set by BT.
- Undoing an automatic pause isn't reversed by the next night's check.
- No `BT_GITHUB_TOKEN`: the repo check is skipped and everything else works.
- Hook: exits without blocking in a repo with no marker, blocks once when files changed and the roadmap didn't, and never blocks when `stop_hook_active` is set.
- Conflict files are ignored and reported.

## Left to the builder

- The watcher library and debounce timing.
- The exact Today card layout, within Sand Grid.
- How snooze is stored (index only, or a frontmatter field).
- The time of the nightly repo check, and where the hook script lives in this repo.
