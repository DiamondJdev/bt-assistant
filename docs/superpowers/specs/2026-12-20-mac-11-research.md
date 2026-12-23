# Mac 11 research register

Updated December 21, 2026 · R1–R5 recommendations recorded · Live checks pending · [Architecture](2026-12-20-mac-11-architecture.md) · [Acceptance](2026-12-20-mac-11-acceptance.md) · [Roadmap](../../ROADMAP.md)

Resolve these questions before committing to the affected implementation. Start with R1 to R5. For each result record the tested versions, environment, method, observed limits, decision and remaining risk. Keep evidence free of personal content. A possible approach below is a test candidate, not a finding.

## Runtime and background work

The [consolidated recommendation](../../research/mac-11/README.md) records the architecture, dependencies and live evidence still needed.

| ID | Question | Evidence needed | Investigation status |
| --- | --- | --- | --- |
| R1 | Can both hosts run the agent reliably? | Compare a local Python companion reusing server adapters with direct native CLI orchestration. Test packaged launch at login, independent subscription sign-ins, isolated profiles, local tools, updates and cancellation. Show a regular turn and a delegated job with distinct host identities. | [Report](../../research/mac-11/r1-runtime.md). Adapter replay and relocatable launcher verified. The signed install and live turns with both providers passed on the Mac ([evidence](../../research/mac-11/phase-1-evidence.md)). Mac turns saved to an isolated Pi pod survived a cut connection and a pod restart. Each provider also completed a turn inside that pod. A real login is pending, and a delegated job moves to Phase 2. |
| R2 | What happens when the Mac sleeps? | Test a morning run with a fresh, stale and missing calendar snapshot. Compare authorized calendar access and last-synced availability. Distinguish a missing optional source from a required Mac operation. Verify whole-task pause for required operations, stale data warnings and approval-time rechecks. | [Report](../../research/mac-11/r2-availability.md). Calendar and chat suites and snapshot rules verified. Physical sleep and disposable EventKit write pending. |
| R3 | Can monitoring stay within the owner's tolerance? | Compare polling, change feeds and scheduled checks with representative quiet and busy days. Measure event-to-pitch latency against 15 to 30 minutes, missed changes, duplicates, subscriptions consumed, Pi resource use and maintenance. Test quiet hours, retries, wake after sleep and dismissal. Run live as features become available. | [Report](../../research/mac-11/r3-monitoring.md). Polling and replay compared with synthetic traces. Authorized source coverage, live latency and Pi load pending. |
| R4 | Can usage-aware routing see both subscriptions? | Inspect available reset times, quota signals and failure classes on both hosts. Exercise unknown capacity, repeated failures, one healthy provider and both exhausted. Specify backoff and recovery from evidence. Check direct consent and duplicate effects across retries. | [Report](../../research/mac-11/r4-routing.md). Adapters, signed-out quota RPC and routing rules exercised. Authenticated quota and billing checks pending. |
| R5 | Which provider capabilities are available? | Build a Claude/Codex matrix for models, effort, attachment formats, reasoning summaries, tool events, compaction, branching and session persistence. Exercise missing features, oversized input and temporary chats. Inspect local files, provider session lists, caches and backups for unintended retention. | [Report](../../research/mac-11/r5-capabilities.md). Capability matrix and local CLI probes recorded. Signed-in functionality pending. [Temporary-chat audit](../../research/mac-11/temporary-chat-audit.md): Claude passed, signed-in Codex pending. |

## Integration feasibility

| ID | Question | Evidence needed |
| --- | --- | --- |
| R6 | Which university sources can the owner authorize? | Test university mail, assignment and deadline access via approved account connections, including Outlook and Blackboard where available. Validate changed due dates, cancellation, duplicates and timezone handling. Record each unavailable permission and test a syllabus or email fallback. |
| R7 | How much work does each native integration require? | Prototype incremental Gmail checks, weather, EventKit, read-only GitHub and vault sync. Record renewal, costs, stale reads, revoked access and recovery. Evaluate later Teams, Slack and Drive separately. Keep external MCP connectors out of the default design. |
| R8 | Can Firefly search the vault and files within its resource limits? | Benchmark incremental indexing and retrieval on representative documents. Measure RAM, disk, latency and recall. Test deleted sources, attachments shared across forks, permissions, duplicate documents, metadata preservation and temporary-chat exclusion. |
| R9 | How should imported skills run safely? | Compare sandbox options on macOS and Linux ARM. Verify scripts cannot bypass declared file and network permissions or access credentials. Exercise synchronized edits, failed imports, missing interpreters and unavailable tools. Check that external text cannot authorize actions. |

## Correctness and operations

| ID | Question | Evidence needed |
| --- | --- | --- |
| R10 | How are effects reconciled after interruptions? | Disconnect before and after each acknowledgement, restart both hosts and retry a partially applied batch. Test stale revisions, revoked access, branch isolation and manual forks. Show no lost completed writes or repeated effects. |
| R11 | Can time and status remain accurate across sources? | Verify workspace-to-project mapping, heartbeat gaps, simultaneous editors, overnight sessions, clock changes and duplicate events. Test ignored automated edits, repo mirrors and weekly undo against the triage spec. |
| R12 | Can production and development coexist? | Verify profile, database, credentials, file permissions, notification separation and read-only Dev defaults. Evaluate signing, notarization and a GitHub Releases updater such as Sparkle. Test a tagged upgrade with an active timer, interrupted download and incompatible server. |
| R13 | Can the owner recover after disk loss? | Inventory both hosts, prove an independent copy exists beyond HDD 1, restore to isolated targets, compare relationships and exercise readable exports. Verify vault and skills sync after a restart. Check the two outstanding Firefly network and restart tests in the roadmap. |

## Evidence links

Use [T3 Code's handoff design](https://github.com/pingdotgg/t3code/blob/main/docs/user/portable-handoffs.md) and [compaction behavior](https://github.com/pingdotgg/t3code/blob/main/docs/user/providers-claude.md#compact-long-conversations) for R5. For R7 compare [Gmail partial sync](https://developers.google.com/workspace/gmail/api/guides/sync) with [mailbox notifications](https://developers.google.com/workspace/gmail/api/guides/push). For Google Workspace, verify whether the account permits direct reads under the [February 2027 agent access rules](https://developers.google.com/workspace/guides/quota-usage-tiers) and test the official CLI if needed. Review [Slack Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/) and [Teams message permissions](https://learn.microsoft.com/en-us/graph/api/chatmessage-delta?view=graph-rest-1.0) before expanding scope.

Record unresolved platform restrictions explicitly. If a test would require weakening permissions or changing an agreed behavior, bring the tradeoff back to the owner.
