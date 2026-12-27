# Mac 11 Phase 1 data and backup inventory

Paths below come from the app, server and deployment configuration at `4471e23`. The installed Mac paths, bound Pi volume, backup job results and restore results still need live verification. Firefly owns committed chat history. BT Dev keeps a pending response on the Mac until Firefly acknowledges it. [Direct turns](../../MAC-RUNTIME.md#chat-turns-on-this-mac) · [Firefly state and backups](../../DEPLOYMENT.md#backups-and-restore)

## Mac data

| Data and owner | Location | Backup coverage and restore check |
| --- | --- | --- |
| In-flight message and reply, owned by the BT Dev installation | `~/Library/Application Support/BT Dev/direct/turns/*.json` (one file, `pending-turn.json`, until December 27, 2026) and `profile-id`. The private JSON can contain the message and a completed reply. BT clears each file after acknowledgement. | No BT backup covers these files. Test with an isolated hub and a matching fixture pair. Recover a completed response exactly once and verify an interrupted turn cannot restart the model. Keep the identity with the record and stop the original app before restoring its identity. Exclude the record from portable exports. [PendingTurn.swift](../../../apple/BTKit/Sources/BTKit/Runtime/PendingTurn.swift) |
| Focus sessions and coding heartbeats, owned by each app profile | BT Dev uses `~/Library/Application Support/BT Dev/BT.store`. Installed BT uses the framework-selected SwiftData store inside its sandbox. Its exact file and both stores’ sidecars are unverified. | No BT backup covers either store. Restore a consistent store snapshot into isolated storage and compare focus and coding counts and sample records. Keep Dev and release snapshots separate. Raw editor heartbeats in the Dev `inbox/` or production `~/.bt/inbox` are transient input. [RuntimeProfile.swift](../../../apple/BTKit/Sources/BTKit/Runtime/RuntimeProfile.swift) · [BTMacApp.swift](../../../apple/BTMac/BTMacApp.swift) · [CodingInbox.swift](../../../apple/BTKit/Sources/BTKit/Coding/CodingInbox.swift) |
| Settings and local plans, owned by each app profile | `UserDefaults.standard` in the `com.diamondjdev.bt.dev` and `com.diamondjdev.bt` domains. Includes server address, the Dev remote-hub opt-in, saved plans and timer state. On-disk preferences locations are unverified. | No BT backup covers these domains. Restore fixture preferences into the corresponding isolated profile and check server address, plans and the active timer’s deadline. macOS permissions and EventKit data belong to the OS or calendar account and require their own recovery checks. [ChatSettingsView.swift](../../../apple/BTKit/Sources/BTKit/Chat/ChatSettingsView.swift) · [SavedPlans.swift](../../../apple/BTKit/Sources/BTKit/Store/SavedPlans.swift) · [PomodoroModule.swift](../../../apple/BTKit/Sources/BTKit/Pomodoro/PomodoroModule.swift) |
| Vault notes and versions, owned by the Obsidian user | The owner’s Mac vault root is unverified. Deployment documents `~/vault-backups/versions` for Syncthing versions. | Syncthing mirrors changes and deletions and keeps 90 days of versions for changes received from the other device. It skips `.DS_Store` and `.obsidian/workspace*.json`. Restore a sample note to an isolated directory and compare contents. Independent Mac backup coverage and retention are unverified. [Vault sync](../../DEPLOYMENT.md#vault-sync) |
| Local development hub, owned by `bt-dev` | `~/.bt-dev/` holds an optional local test database, memories and provider folders. | Outside the Firefly backup job. Use disposable local fixtures for restore tests and keep this database separate from production. [Developer commands](../../DEVELOPMENT.md#bt-dev) |

## Firefly data

The `bt-data` PVC mounts at `/data`. BT and its backup job run as UID/GID 1000. The deployment guide places the volume on HDD 1 under `/mnt/hdd/k3s-storage/`. The exact host path for the bound volume is unverified. [Deployment manifest](../../../deploy/firefly.yaml) · [Firefly deployment](../../DEPLOYMENT.md#how-it-fits-together)

| Data and owner | Location | Backup coverage and restore check |
| --- | --- | --- |
| Transcripts, provider references, approval rows and direct-turn reservations/receipts, owned by the BT hub | `/data/bt.sqlite3` and its SQLite sidecars. | `bt-backup` is configured for 03:30 America/Chicago. It uses SQLite’s backup API, runs `PRAGMA integrity_check` and keeps seven copies in `/data/backups`. Restore a copy to a separate test directory, run the integrity check again and compare representative sessions, turns and receipts. Live job success and restore remain unverified. [Transcript schema](../../../server/bt/transcript/store.py) · [Backup code](../../../server/bt/backup.py) |
| Memory notes, owned by the BT hub | `/data/memories/` from `BT_MEMORY_DIR`. | Outside the nightly SQLite copy. Restore a sample Markdown note with its metadata and check that memory search finds it. Separate backup coverage is unverified. [Deployment manifest](../../../deploy/firefly.yaml) · [Memory library](../../../server/bt/library.py) |
| Built-in skills, owned by the BT release | `bt/skills/library` in the server image, relative to the installed `bt` package. The Pi image’s live package path is unverified. | Rebuild or redeploy the matching image from Git and load a sample skill. The nightly job covers only SQLite. Source establishes no separate volume for user-authored skills. [Image build](../../../server/Dockerfile) · [Skill discovery](../../../server/bt/library.py) |
| Vault replica and versions, owned by Syncthing | `/data/vault` and `/data/syncthing/versions`; `/data/syncthing` also holds sidecar configuration and device identity. | Outside the nightly SQLite copy. Versions stay on HDD 1 and cover changes from the paired device. Check a sample restore away from the active sync folder. Keep Syncthing device keys out of portable exports. [Vault sync](../../DEPLOYMENT.md#vault-sync) |
| Hub settings, owned by the Firefly operator | `bt-config` in `deploy/firefly.yaml`. The separate `bt-env` Kubernetes Secret supplies the MCP token. | Recreate the ConfigMap from the matching manifest and compare nonsecret settings in an isolated deployment. Reprovision the secret separately. The backup job covers neither object. [Deployment manifest](../../../deploy/firefly.yaml) |

## Independent storage and exclusions

HDD 1 holds both the live SQLite database and the nightly copies. Firefly documents a planned restic copy to HDD 2. Before cutover, confirm the live PVC and restic repository are on different physical disks, check the snapshot date and contents, and restore to an isolated destination. Verify the database, a memory note and a vault file from that restore. HDD 2 coverage and this restore remain unverified. [Firefly backup procedure](../../DEPLOYMENT.md#backups-and-restore) · [Roadmap](../../ROADMAP.md)

R13 needs coverage for local-only records, files and settings, plus retention and recovery on independent storage. Keep secrets and temporary conversations out of exports and backups intended for persistent BT data. The current SQLite job copies the entire database. Temporary chat isolation still needs an audit of both providers’ local artifacts and backups before that feature ships. Rebuild app and image artifacts from their matching revisions. [Mac 11 architecture](../../superpowers/specs/2026-12-20-mac-11-architecture.md)

## Reauthentication after restore

On the Mac, Claude uses the owner’s native CLI sign-in and writes session files under `~/.claude/projects`. BT Dev’s Codex sign-in and native sessions use `~/Library/Application Support/BT Dev/companion/codex-home`. On Firefly, Claude uses `/data/home` and Codex uses `/data/codex-home`. `/data/claude-home` is Claude’s working directory. Live sign-in state and artifacts are unverified on both hosts. [Companion runtime](../../MAC-RUNTIME.md) · [Firefly providers](../../DEPLOYMENT.md#providers) · [Server configuration](../../../server/bt/config.py)

Sign in through each host’s native flow after restore. Keep CLI homes and credentials out of portable exports and re-pair Syncthing if its identity is lost. A database restore preserves provider references even when their native sessions are missing. For a move to a new server, follow the migration procedure for clearing references on the offline copy so the next turn can resume from BT’s history. [Firefly migration procedure](../../DEPLOYMENT.md#moving-data-in-from-another-server)

## Local release check

Run from a checkout with the release tag and its production main history available locally. Pass the trusted local ref or commit for production main.

```sh
python3 scripts/check_mac_release.py --ref refs/tags/v1.2.3 \
  --commit "$RELEASE_SHA" --main refs/remotes/origin/main --bundle '/path/to/BT.app'
```

The checker returns 0 when the tag and build metadata agree and macOS verifies the app and embedded native code signatures. It checks the release mode stamp and the presence of the packaged runtime without launching it. Use a candidate from a clean, trusted build. The SHA stamp alone cannot establish the source of every compiled byte. In the Phase 1 baseline, Release omits the companion and fails this check. R12 still owns distribution signing, notarization, publishing and updates. [Build modes](../../DEVELOPMENT.md#build-modes) · [Mac 11 research register](../../superpowers/specs/2026-12-20-mac-11-research.md)
