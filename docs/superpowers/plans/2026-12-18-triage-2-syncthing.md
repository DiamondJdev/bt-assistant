# Triage 2: Syncthing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Obsidian vault stays in sync between the Mac and BT's volume on `firefly-pi`, over Tailscale only.

**Architecture:** Syncthing runs as a second container in BT's pod and writes the vault to `/data/vault` on the `bt-data` volume. The Mac connects out to it. The Mac is the only source during the first sync.

**Tech Stack:** Syncthing 2.2.0 (container and the `syncthing-app` Mac cask), k3s, Firefly's `deploy/ship.sh`.

**Spec:** [2026-12-07-project-triage-design.md](../specs/2026-12-07-project-triage-design.md), section "Sync" and step 2 of "Order of work".

## Owner decisions

- 2026-12-18: the whole vault syncs.
- 2026-12-20: the iPhone is not part of this plan. It moves to the iPhone app step in [ROADMAP.md](../../ROADMAP.md).
- 2026-12-20: the vault stays in `~/Documents`.

## Global Constraints

- Every command that reaches `firefly-pi` needs the owner's approval for that one run. Approvals are numbered below. Installs and pairing on the Mac are the owner's to do or approve.
- This repo is public. Device IDs, API keys, `config.xml` and vault content never go in git, a PR or a log excerpt.
- Only Syncthing syncs the vault. If iCloud's Desktop & Documents sync ever starts uploading its folder, turn that off first.
- Syncthing's web UI listens on `127.0.0.1:8384` only. The image's default is `0.0.0.0:8384`, which on the host network would open it to the tailnet and to every pod.
- Global discovery, local discovery, relays and NAT mapping are turned off on both devices before they are paired. The Mac uses the Pi's tailnet address.
- The image is `docker.io/syncthing/syncthing:2.2.0@sha256:49a99e4b6c1304ecd7b726a0fc04c6481a51aa47b5b1cecfb7b595f2ef4f9078`.
- Both containers run as uid and gid 1000. Syncthing mounts only `vault` and `syncthing` from the volume, so it can't read BT's database or the CLI sign-ins.
- `bt` stays the first container in the pod. `kubectl exec` and `kubectl logs` default to the first one, so the commands in `docs/DEPLOYMENT.md` keep working.
- The uppercase placeholder that `ship.sh` replaces stays at exactly two uses in `deploy/firefly.yaml`, comments included.
- Nothing in the vault is edited or deleted by this work, apart from the `.stignore` file, Syncthing's `.stfolder` marker and the temporary `sync-check.md` note.
- `BT_VAULT_DIR` belongs to Triage 3. No BT code reads the vault yet.

## Stop conditions

Stop and bring it to the owner if any of these happens:

- Syncthing keeps crashing on the Pi.
- Port 8384 or 22000 is already in use on the Pi, or 8384 answers on any address except loopback.
- The Pi's files differ from the Mac's after the first sync, or the Mac's differ from the list made in Task 2.

## Review Focus

1. **A bad first sync.** An empty folder must never delete the Mac's notes. The Mac starts as send-only and the Pi as receive-only (Task 4), and there is an archive first (Task 2).
2. **A note deleted or overwritten by mistake.** The change reaches the other device within seconds. Syncthing only keeps old versions of changes that arrive from another device, so versioning is on at both ends: the Pi keeps what the Mac changed, and the Mac keeps what the Pi changed. The second half matters once BT writes notes in Triage 3.
3. **The same note edited on both devices while disconnected.** Both edits must survive, one of them as a `*.sync-conflict-*` file. Task 5 checks this.
4. **Syncthing failing beside BT.** There is no init container, so BT starts even when Syncthing can't. `ship.sh` would still report a failed rollout after 120 seconds.

---

## Part A: local work

### Task 1: Syncthing in the manifest

**Files:**
- Modify: `deploy/firefly.yaml` (the `bt` Deployment)

**Interfaces:**
- Produces: container `syncthing` in `deploy/bt`; config in `/data/syncthing`; the vault at `/data/vault`; sync on TCP 22000; web UI and API on `127.0.0.1:8384`.

- [ ] **Step 1:** Add the container after `bt`. It gets no `envFrom`, so it never sees BT's Secret.

  ```yaml
        - name: syncthing
          image: docker.io/syncthing/syncthing:2.2.0@sha256:49a99e4b6c1304ecd7b726a0fc04c6481a51aa47b5b1cecfb7b595f2ef4f9078
          env:
            - {name: HOME, value: /data/syncthing}
            - {name: STHOMEDIR, value: /data/syncthing}
            # The image listens on every address by default.
            - {name: STGUIADDRESS, value: "127.0.0.1:8384"}
            - {name: STNOUPGRADE, value: "1"}
          volumeMounts:
            - {name: data, mountPath: /data/syncthing, subPath: syncthing}
            - {name: data, mountPath: /data/vault, subPath: vault}
          resources:
            requests:
              memory: 128Mi
              cpu: 50m
            limits:
              memory: 512Mi
          livenessProbe:
            httpGet: {host: 127.0.0.1, port: 8384, path: /rest/noauth/health}
            initialDelaySeconds: 30
            periodSeconds: 30
            timeoutSeconds: 5
  ```

- [ ] **Step 2: Check the structure.**

  ```bash
  ruby -ryaml -e 'YAML.load_stream(File.read("deploy/firefly.yaml")).each { |d| s = d.dig("spec", "template", "spec"); puts [d["kind"], *(s ? s["containers"].to_a.map { |c| c["name"] } : [])].join(" ") }'
  grep -c IMAGE deploy/firefly.yaml
  ```

  Expected: `ConfigMap`, `PersistentVolumeClaim`, `Deployment bt syncthing`, `CronJob`, and a count of 2.
- [ ] **Step 3:** Commit: `feat: run Syncthing beside BT on Firefly`.

### Task 2: Archive the vault

**Interfaces:**
- Produces: `~/vault-backups/obsidian-vault-<date>.tar.gz`, and `before.sha` in the scratchpad, a hash of every file that Task 4 compares against.

- [ ] **Step 1:** The owner quits Obsidian. Then archive the vault outside `~/Documents`:

  ```bash
  mkdir -p ~/vault-backups && tar -C ~/Documents -czf ~/vault-backups/obsidian-vault-$(date +%Y%m%d).tar.gz "Obsidian Vault"
  ```

- [ ] **Step 2: Prove the archive restores.** Extract it into a new scratchpad folder and compare:

  ```bash
  diff -r ~/Documents/"Obsidian Vault" <scratchpad>/restore/"Obsidian Vault" && echo same
  ```

  Expected: `same`. Then delete the extracted copy and keep the archive.
- [ ] **Step 3: Hash the vault**, leaving out what Syncthing ignores or adds:

  ```bash
  (cd ~/Documents/"Obsidian Vault" && find . -type f ! -name .DS_Store ! -path "./.st*" ! -path "./.obsidian/workspace*" -exec shasum -a 256 {} +) | LC_ALL=C sort -k2 > <scratchpad>/before.sha
  ```

---

## Part B: on `firefly-pi` (owner approval for each numbered command)

### Task 3: Prepare the Pi and ship

- [ ] **Step 1: Prepare** (approval 1). This checks the Pi, pulls the image, and creates both folders as uid 1000 so kubelet doesn't create them as root. BT stays up.

  ```bash
  ssh firefly-pi 'df -h /mnt/hdd; free -m; ss -ltnu | grep -E ":(8384|22000|21027) " || echo ports-free; sudo k3s crictl pull docker.io/syncthing/syncthing:2.2.0@sha256:49a99e4b6c1304ecd7b726a0fc04c6481a51aa47b5b1cecfb7b595f2ef4f9078; sudo k3s kubectl exec deploy/bt -- sh -c "mkdir -p /data/vault /data/syncthing && ls -ldn /data/vault /data/syncthing"'
  ```

  Expected: at least 5 GB free on the drive, `ports-free`, the image pulled, and both folders owned by `1000 1000`.
- [ ] **Step 2:** `make test SUITE=server`. Expected: all pass.
- [ ] **Step 3: Ship** (approval 2), from a clean, committed tree. BT restarts and is down for a short time.

  ```bash
  ~/Documents/firefly/deploy/ship.sh bt server deploy/firefly.yaml
  ```

- [ ] **Step 4: Check** (approval 3):

  ```bash
  ssh firefly-pi 'sudo k3s kubectl get pod -l app=bt; curl -s 127.0.0.1:8080/health; echo; curl -s 127.0.0.1:8384/rest/noauth/health; echo; ss -ltn | grep -E ":(8384|22000) "; sudo k3s kubectl exec deploy/bt -c syncthing -- ls /data'
  ```

  Expected: `2/2 Running`, both health checks fine, 8384 on `127.0.0.1` only, and `/data` listing only `syncthing` and `vault`.

  If BT doesn't come back, run `ssh firefly-pi sudo k3s kubectl rollout undo deploy/bt` (approve this with step 3).

### Task 4: Pair the Mac and sync

- [ ] **Step 1:** Owner installs Syncthing with `brew install --cask syncthing-app`, opens it, and allows access to the Documents folder when macOS asks. Turn on "Start at login" in its preferences, or sync stops after the next restart. If a default folder exists, remove it from Syncthing.
- [ ] **Step 2:** In the Mac's Syncthing under Settings → Connections, turn off NAT traversal, global discovery, local discovery and relaying. Set the listen address to `tcp://127.0.0.1:22000`, since the Mac only connects outward.
- [ ] **Step 3:** Open the Pi's web UI through SSH (approval 4), then visit `http://localhost:8385`:

  ```bash
  ssh -N -L 8385:127.0.0.1:8384 firefly-pi
  ```

  Turn off the same four settings there and set the listen address to `tcp://:22000`. Under Actions → Advanced → Options, turn off crash reporting. Until this step the Pi's device ID and address are visible to Syncthing's public discovery servers, but no device can connect until the owner accepts it.
- [ ] **Step 4:** Pair the two by device ID. On the Mac, set the Pi's address to `tcp://firefly-pi.<tailnet>.ts.net:22000`. On the Pi, leave the Mac's address as `dynamic`. Expected: both show "Connected", and the Mac's connection type is TCP with a `100.x` address.
- [ ] **Step 5:** On the Pi, add the folder before sharing from the Mac: ID `obsidian-vault`, path `/data/vault`, type **Receive Only**, shared with the Mac. Set versioning to Staggered, 90 days, with the versions path `/data/syncthing/versions`. Set the ignore patterns to:

  ```text
  (?d).DS_Store
  /.obsidian/workspace*.json
  ```

- [ ] **Step 6:** On the Mac, add the vault folder with the same ID and ignore patterns, type **Send Only**, shared with the Pi. Set versioning to Staggered, 90 days, with the versions path `~/vault-backups/versions`. Expected: both sides reach "Up to Date".
- [ ] **Step 7: Compare the copies** (approval 5). Keep Obsidian closed until this passes. Run the Task 2 hash command again into `mac.sha`, then:

  ```bash
  ssh firefly-pi 'sudo k3s kubectl exec deploy/bt -c bt -- sh -c "cd /data/vault && find . -type f ! -name .DS_Store ! -path \"./.st*\" ! -path \"./.obsidian/workspace*\" -exec sha256sum {} +"' | LC_ALL=C sort -k2 > <scratchpad>/pi.sha
  diff <scratchpad>/before.sha <scratchpad>/mac.sha && diff <scratchpad>/mac.sha <scratchpad>/pi.sha && echo same
  ```

  Expected: `same`. Any difference is a stop condition, and `diff` names the files.
- [ ] **Step 8:** Set both folders to **Send & Receive**.
- [ ] **Step 9: Round trip and restore** (approval 6 covers the command on the Pi).
  1. Create `sync-check.md` at the vault root on the Mac and see it on the Pi.
  2. Append a line on the Pi as uid 1000: `kubectl exec deploy/bt -c bt -- sh -c 'echo pi >> /data/vault/sync-check.md'`. See it on the Mac, and see the earlier version under the Mac's "Versions" button.
  3. Delete the note on the Mac, then bring it back from the Pi's "Versions" button.

  Expected: each change arrives within a minute, and the restored note reappears on the Mac. Keep the note for Task 5.

### Task 5: Gate, docs and PR

**Files:**
- Modify: `docs/DEPLOYMENT.md`, `docs/ROADMAP.md`, `AGENTS.md`

- [ ] **Step 1: Conflict check** (approval 7, for the edit on the Pi). Quit Syncthing on the Mac, edit `sync-check.md` there and differently on the Pi, then open Syncthing again. Expected: one version keeps the name, the other becomes a `*.sync-conflict-*` file, and no text is lost. Delete both files.
- [ ] **Step 2: Memory and restart** (approval 8). The memory figures come first, because a restart resets the peak.

  ```bash
  ssh firefly-pi 'sudo k3s kubectl exec deploy/bt -c syncthing -- cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak; sudo k3s kubectl rollout restart deploy/bt && sudo k3s kubectl rollout status deploy/bt --timeout=120s; sudo k3s kubectl get pod -l app=bt'
  ```

  Expected: the pod returns to `2/2` and the Mac reconnects without any help. Raise the memory limit only if the peak is above 400Mi. Then the owner restarts the Mac. Expected: Syncthing opens by itself and reconnects.
- [ ] **Step 3: Closed from outside.** From a device on home Wi-Fi with Tailscale off, `nc -vz <pi LAN IP> 22000` and `nc -vz <pi LAN IP> 8384` both fail. From the Mac on the tailnet, `nc -vz firefly-pi 8384` fails and `nc -vz firefly-pi 22000` connects.
- [ ] **Step 4: Docs.** Invoke `humanizer:humanizer` first.
  - `docs/DEPLOYMENT.md`: the second container, both new folders under `/data`, the SSH tunnel to the web UI, pairing a device, restoring an old version from either end, pausing sync, and upgrading the pinned image. Include the iCloud warning from Global Constraints. Say that the Pi's copy and its old versions share one drive, so they don't replace a backup until Firefly's restic job exists.
  - `docs/ROADMAP.md`: tick step 4.
  - `AGENTS.md`: add only the gotchas that actually came up.
- [ ] **Step 5:** Show the owner the PR draft, with a test plan that separates what ran on real devices from what didn't. Push and open it on their yes.

## Undo

1. Pause the `obsidian-vault` folder on the Mac. It keeps its full copy.
2. Revert the Task 1 commit and ship again, with the owner's approval. `rollout undo` only goes back one revision, which still has Syncthing once the pod has been restarted or shipped again. The vault stays on the volume.
3. If notes were damaged, restore them from either device's versions, or from the Task 2 archive.
