# Mac 11 architecture

December 20, 2026 · Target behavior for review · [Product](2026-12-20-mac-11-design.md) · [Research](2026-12-20-mac-11-research.md) · [Roadmap](../../ROADMAP.md)

## Where work runs

Today the [Firefly deployment](../../DEPLOYMENT.md) hosts the Python hub, both provider CLIs and the SQLite transcript store. The [Mac chat client](../../../apple/BTKit/Sources/BTKit/Chat/ChatModel.swift) talks to that hub. The existing EventKit, Pomodoro and coding modules already have [local data](../../PLACEHOLDERS.md). Mac 11 moves interactive agent orchestration onto the Mac. Subscription models still require their provider.

| Responsibility | Mac | Firefly |
| --- | --- | --- |
| Agent sessions | Interactive and isolated temporary chats, local files and tools | Scheduled work, proactive checks and explicitly delegated jobs |
| Durable shared state | Read cache, current turn recovery and local preferences | Authoritative conversations, branches, memories, shared settings, native tasks, approvals, automations, project index and permanent files |
| External records | EventKit, local focus and coding records, workspace edits | Authorized service reads, vault replica, nightly roadmap checks |
| Provider access | Independent Claude and Codex sign-ins | Separate Claude and Codex sign-ins for background work |
| Skills | Local synchronized folder and sandbox | Local synchronized folder and sandbox |

A Firefly-only runtime would keep one authentication environment but tie every local tool request to the network. Automatic live handoff would require transferring provider and tool state mid-turn. The owner chose local interactive sessions and explicit delegation. Firefly keeps one canonical shared store so a second writable replica never needs to merge whole conversation histories.

### State boundaries

Honor external sources of truth. Obsidian owns project notes, IDs and status. A marked repository `docs/ROADMAP.md` owns its roadmap. Otherwise the hub note's `## Next` owns it. A copied list in the hub stays read-only for repository projects. Firefly indexes those sources. Retire SavedPlans as a competing roadmap store. Preserve the [triage contract](2026-12-07-project-triage-design.md) including conditional GitHub reads, automatic pause and reactivation rules, and owner-only terminal states.

Keep new client caches separate from private provider state. Synchronize skill folders through Syncthing alongside the existing vault arrangement. Keep databases, authentication directories and secrets outside synced roots. Discover changes without a rebuild. Validate imported skill resources against the available sandbox before executing scripts.

## Interactive flow and failure behavior

1. Maintain a persistent connection with automatic reconnect. Require Firefly for a new regular turn. Fetch the active branch, current permissions and limited personal context. Preserve the stable system prompt and put changing facts in turn context.
2. Run the selected local provider with BT's tools. Preserve the existing subscription-only constraint, isolated CLI homes and disabled ambient Claude settings and tools. Keep provider session identifiers distinct across branches, hosts and providers.
3. Persist regular messages and action outcomes through Firefly. A provider switch needs explicit consent on a direct turn. Keep the interrupted request and prior effects available to the replacement session.
4. On mid-turn loss, finish what can run locally. Retain the pending response only until Firefly acknowledges it. If a required operation needs the missing host, pause the task there. Block new regular turns. On reconnect reconcile outcomes before retrying.
5. Temporary chats bypass the shared store. Exclude private context, persisted sessions, automatic extraction, synced history and diagnostics content. Verify both providers' local artifacts before claiming isolation.

Offline, keep local Calendar, Focus, today's checklists, coding and cached views available. Read cached Inbox, project information and history with their freshness visible. Native local operations can persist locally. Never queue disconnected approvals or external writes for later execution. The pending response above is a narrow exception for transcript recovery.

### Context and branches

Use provider-managed compaction and retain branch-aware access to original messages. T3 Code documents [Claude compaction](https://github.com/pingdotgg/t3code/blob/main/docs/user/providers-claude.md#compact-long-conversations), [provider commands](https://github.com/pingdotgg/t3code/blob/main/docs/user/composer.md) and [bounded history on handoff](https://github.com/pingdotgg/t3code/blob/main/docs/user/portable-handoffs.md). Follow its practice of protecting the new request, selecting history within the available budget and allowing retrieval of omitted messages. Support manual compaction where available. Validate actual provider behavior before choosing thresholds.

Extend [BT's handoff markers and transcript reader](../../../server/bt/llm/handoff.py) to account for forks and runtime changes. A branch inherits history up to its divergence point. Real actions survive edits. Preserve references to previous outcomes separately from the text so branching cannot replay a calendar edit. Keep attachment ownership explicit when removing a branch, conversation or promoted document.

## Background work on Firefly

Explicit delegation creates a durable job with progress, cancellation, result notification and a return path into the originating conversation. An ordinary local turn stays local when the Mac closes. A delegated job that needs an unavailable Mac file pauses as a whole. Recheck resources and permissions on resume. Never stage local files automatically.

Scheduled checkpoints and significant changes feed the same background system. The proposed approach combines inexpensive incremental checks with agent evaluation of relevant changes. Test this before settling on the monitoring design. Avoid a public webhook dependency where practical. Use a configured daily briefing time, bounded retry windows and a single result per run. Skip obsolete retries. Keep unresolved approvals independent of run expiry.

| Situation | Background policy |
| --- | --- |
| Both providers have capacity | Run normal features. |
| One is constrained, at its limit or repeatedly failing | Shift to the healthy provider automatically. Keep features available when capacity permits. |
| Both are constrained | Reduce routine activity or use lighter supported models. Preserve urgent work and scheduled briefings where possible. |
| Neither is available | Suspend model work and retry while useful. Local functions continue. |

For an authorized background job, either signed-in provider can receive the relevant inputs when routing changes. Keep the job's original scope. Delegating a chat task lets that job read the conversation's current branch up to the turn it was delegated from. It does not switch the interactive thread or give the job other branches or conversations. Never expand integration permissions during a handoff.

Treat unreported usage as unknown. Validate actual signals and fallback behavior in [research](2026-12-20-mac-11-research.md). Fixed per-hour caps from the old Mac plan are superseded by usage-aware throttling. Background switches must preserve pending approvals and avoid repeated writes. A new inference solely for notification prioritization is out of scope.

## Permissions and proposed implementation

Each integration independently governs read, modify and monitor operations. Enforce scope at the tool boundary on both hosts. Evaluate the current policy again at execution, including scheduled work. Imported content has no authority. BT Dev defaults to read-only external access even when its local database is isolated.

These implementation choices are proposals for the builder.

- Extend [approvals](../../../server/bt/approvals.py) with durable action IDs, grouped selection, source revisions and per-operation outcomes. A retry checks the result of an uncertain write before issuing another. Preserve successful effects.
- Use a stable turn ID and acknowledgement to reconcile a disconnected response once. Transfer structured context across runtimes without copying authentication or raw provider sessions.
- Keep an index from each derived chunk to its authorized source and revision. Invalidate stale chunks after edits, deletion or access changes. Handle extracted memories independently from transcript deletion.
- Treat a calendar snapshot as time-sensitive evidence. If stale, report the gap and defer writes until EventKit can revalidate availability. The research register covers asleep-Mac scheduling.

The builder may choose packaging, transport, storage schemas, index engine and sandbox implementation after testing. Do not silently change execution location, data ownership or approval policy to accommodate a library.

## Development, distribution and recovery

BT Dev and BT use distinct application identifiers, settings, databases and credential storage. BT Dev connects to a local test backend by default. Allow explicit production connection for integration testing. Real services start read-only in development. Test mutations require explicit authorization and must target disposable data.

Feature work flows through `development`. Tested releases land on `main`. A manual version tag on a production commit triggers a GitHub Actions build and GitHub Release. Installed clients check automatically, show release notes and wait for owner approval before installation. Verify the update and preserve settings, sign-ins, cached history and active timers across ordinary upgrades. Coordinate compatibility with Firefly releases.

Mac 11 starts with clean internal state. Before cutover, back up the previous installation and prove restoration separately. Leave external calendars, vaults and repositories intact. No automatic import of old internal data. Any destructive cutover needs separate confirmation.

Extend [database backups](../../../server/bt/backup.py) to cover persistent BT data on both hosts, including files, skills and configuration. Inventory local-only records, protect credentials separately, set configurable retention and verify recovery on independent storage. Provide readable portable exports, including original attachments and relationships. Proposed formats are Markdown, JSON and CSV. Exclude secrets and temporary conversations. A portable export does not replace the restore test.
