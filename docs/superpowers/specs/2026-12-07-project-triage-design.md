# Project triage: design

Date: 2026-12-07. Status: draft

Depends on [BT on a Raspberry Pi with subscription providers](2026-12-07-pi-and-subscription-providers-design.md) for the MCP endpoint, the `needs_approval` tool flag and the saved approval requests.

## Why

The owner keeps every idea, startup idea and project in his Obsidian vault under `Personal Projects/`, but doesn't keep those notes up to date, so they aren't useful. He wants one place to see what exists, what state it's in and what's next; agents that can read and update it; and a portfolio page fed from the same data.

The underlying problem is maintenance, not display. A project page nobody opens is the same as a vault nobody updates. So BT has to **start the review** and **record progress itself**, and the owner's job shrinks to making decisions.

## Success for version 1

1. Every project in `Personal Projects/` shows up in BT with a status and a last-touched date.
2. Once a week, BT surfaces projects that have gone stale and the owner can keep, pause or kill each one in a few seconds.
3. "BT, idea: …" creates a spark note in the vault that shows up in Obsidian on his Mac and phone.
4. An agent (Claude Code on the Mac) can read a project's brief and next tasks, and log progress back, through MCP.

## Non-goals

- Replacing Obsidian. The vault stays the source of truth and stays fully editable by hand.
- Task management for school or work. That's the to-do list from the iOS design.
- Due dates or a schedule for projects. The vault notes say due-date tracking isn't built yet; keep the format extensible but don't add a schema for it.
- Push notifications. The iOS design rules them out. Reviews show up in BT.

## Anti-goals

- BT rewriting sentences the owner wrote, or padding notes. Same rule as the vault's agent rules.
- BT deleting anything from the vault. "Kill" is a status, not a delete.
- Bringing up stale projects while answering an unrelated question.
- A review that grows into a chore. If it takes more than about a minute a week, it has failed.

## Vault conventions

### What counts as a project

Under `Personal Projects/`:

- **A single note,** `X.md`, is a project. New sparks start here.
- **A folder,** `X/`, is a project with a hub note `X/X.md` (folder-note style). Other notes in the folder are its documents.
- Existing folders without a hub note get one during migration. `Project Idea dump.md` is split into sparks with the owner's approval and then left alone.
- `Hackathon Workflow/` and similar reference folders are opted out with `type: reference` or skipped by a list in config.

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
public: false
public_summary: One line for the portfolio.
---
```

### Body sections

- `## Brief`: what it is, the goal and constraints. Written by the owner or drafted by an agent with his approval. This is what agents read first.
- `## Next`: an Obsidian checklist (`- [ ] …`). The owner ticks items in Obsidian; BT ticks or adds items with approval.
- `## Log`: append-only. BT and agents add lines like `- 2026-12-07 (bt): moved to paused` or `- 2026-12-07 (claude-code): finished the indexer`.

Everything else in the note belongs to the owner and BT never edits it.

## Sync

BT runs as a pod on `firefly-pi` (see the providers spec, Deployment). Syncthing runs as a second container in BT's pod, sharing the `bt-data` volume, with the vault at `/data/vault` and Syncthing's own config and keys at `/data/syncthing`. Both containers run as the same user, so BT can write the files Syncthing syncs. The pod uses the host network, so Syncthing reaches the Mac and the iPhone over Tailscale, and its web UI binds to loopback only. The Mac runs Syncthing too, and the iPhone uses a Syncthing client app. Only the vault folder is shared. BT finds the vault through a `BT_VAULT_DIR` setting.

Revised 2026-12-10. The first draft ran Syncthing as a NixOS service on the node. A container keeps it in BT's manifest and on BT's volume, so Firefly's NixOS config doesn't change and the vault is backed up with the rest of BT's state.

Syncthing conflict files (`*.sync-conflict-*`) are never indexed. They show up as a "sync conflict" card in Today with the two paths.

## Server

### Index

A new `bt/projects/` module:

- Watches `Personal Projects/` (inotify, with a 5-minute full rescan as a backup) and stores an index in SQLite: id, path, frontmatter, the `## Next` items, the last log line, and a hash of the body without `## Log`.
- **Last touched without extra work:** when the body hash changes and BT didn't make the edit, `last_touched` is set to today. Owner edits in Obsidian count automatically and BT's own log appends don't.
- The index can always be rebuilt from the files. Deleting it is safe.

### Writes

- BT only changes frontmatter fields, ticks or adds `## Next` items, and appends to `## Log`.
- Writes are atomic (write a temp file, then rename) and check the file's mtime first. If the file changed since it was read, BT re-reads it and re-applies the change, or gives up and says so.
- New notes (sparks, migration hub notes) follow the vault rules: the parent folder's casing, no new top-level folders, and attachments next to the note.

### API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/projects?status=&type=&stale=` | List with summary fields |
| GET | `/projects/{id}` | Full project: frontmatter, brief, next, recent log |
| PATCH | `/projects/{id}` | `status`, `next_add`, `next_done`, `log`, `public`, `public_summary` |
| POST | `/projects` | New spark: `title`, optional `brief` |
| GET | `/projects/review` | This week's review queue |

### Tools

Declared with `@tool`, so they're available in BT chat and over `/mcp` to outside agents:

- `project_list(status?, stale?)` and `project_get(id)`: no approval.
- `project_add_spark(title, brief?)`: no approval, because capture has to be instant.
- `project_update(id, …)`: needs approval for status changes and `public` edits. Log appends from agents don't need approval. Approvals use the saved approval requests from the providers spec, so a change an agent proposes overnight waits in BT until the owner answers it from any device.

## Review loop

- **Stale:** a project in `exploring`, `building` or `paused` that hasn't been touched in 21 days. A spark that's 14 days old gets "promote or kill."
- **Where it shows up:** a card in Today with one row per project and keep / pause / kill / snooze buttons, plus one BT-started thread a week ("Three projects went quiet. Want to go through them?"). Both use the same endpoint.
- **Keep** sets `last_touched` to today and logs "reviewed". **Snooze** hides the project for 7 days.
- The context snapshot fragment for chat is one line ("Projects: 2 building, 3 stale"). BT brings it up only when the owner asks about projects or opens the review, never unprompted (see Anti-goals).

## Mac app

- A new `Screens/Projects` screen in Sand Grid style: a status board, sorted by staleness inside each column. A detail pane shows the brief, the next checklist and the log.
- The review card goes on the existing Today screen.
- No editing of the brief in the app. "Open in Obsidian" uses an `obsidian://` link instead.

## Portfolio

BT is tailnet-only with no login, so the public site can't fetch from it. Instead, when a project with `public: true` changes, BT writes `projects.json` with only public fields (`id`, title, `status`, `type`, `public_summary`, `repo`, the first three open `## Next` items, `last_touched`) and pushes it to the portfolio repo with a deploy key, or uploads it to the CDN in the vault's "Custom Portfolio CDN" note. The site rebuilds from that file. Nothing private is ever exported, and the exporter has a test that fails if any non-public field appears.

## Order of work

1. **Conventions + migration.** Turn 3–5 real projects into hub notes by hand, then use an agent to draft frontmatter for the rest. The owner approves each file, and many will go straight to `killed`.
2. **Sync.** The Syncthing container in BT's pod, paired with the Mac and the iPhone; check that an edit made on one device appears on the others.
3. **Index + API + tools.** Including last-touched detection and safe writes.
4. **Review loop.** The Today card and the weekly thread. *Use it for a week before going further.*
5. **Projects screen** on the Mac.
6. **Automatic signals.** Git commits to a project's `repo` and coding-tracker time update `last_touched` and log a line.
7. **Portfolio export.**

## Tests

- Parser and writer round trips on real-looking notes: the owner's text before, inside and after the managed sections stays byte-for-byte the same.
- Concurrent edit: a file changes between read and write, and BT re-applies or gives up.
- Last-touched: an owner edit counts; a BT log append doesn't.
- Conflict files are ignored and reported.
- Export: only public fields, and only public projects.

## Left to the builder

- The watcher library and debounce timing.
- The exact Today card layout, within Sand Grid.
- How snooze is stored (index only, or a frontmatter field).
