# Running BT on Firefly

This guide is for the owner, who runs the live BT server. To run BT on your own computer, follow [Try it](../README.md#try-it) instead.

Firefly is the owner's home cluster of Raspberry Pi computers. It runs k3s, a small version of Kubernetes, which keeps programs running in containers. BT is one of those programs. It runs on the first computer, `firefly-pi`.

The Mac app and the browser reach it at `https://firefly-pi.<tailnet>.ts.net:8443`. That address works only on the owner's private Tailscale network. BT has no login, so that network is the only thing that controls access.

Firefly has its own repository, in `~/Documents/firefly` on the owner's Mac. Its `docs/hosting-an-app.md` covers how apps run there in general. This guide covers what is specific to BT. Every command below that reaches `firefly-pi` changes or reads the live server, so run it on purpose. An agent asks the owner before each one.

## How it fits together

- **Image.** `server/Dockerfile` builds an arm64 image with Python 3.14, BT, and the two CLIs at pinned versions: Claude Code 2.1.330 and Codex 0.175.0. Change a pin on purpose, together with new replay fixtures.
- **Manifest.** `deploy/firefly.yaml` holds four objects:
  - the `bt-config` ConfigMap with BT's settings
  - the `bt-data` volume
  - the `bt` Deployment, whose pod runs two containers: `bt` and `syncthing`
  - the `bt-backup` CronJob
- **Network.** The pod uses the host network and BT listens on `127.0.0.1:8080`. There is no Service or Ingress, because every `*.diamondjdev.me` hostname is public through Cloudflare. Firefly's `nix/bt-serve.nix` runs `tailscale serve --https=8443` on the host to forward the tailnet to that port.
- **State.** Everything BT keeps is on the `bt-data` volume, mounted at `/data`. It sits on HDD 1, under `/mnt/hdd/k3s-storage/`:
  - `bt.sqlite3` holds conversations
  - `attachments/` holds files sent with messages, each named after its SHA-256
  - `memories/` holds memory notes
  - `skills/` holds imported skills and the drafts you accepted. Syncthing doesn't mount it, so nothing syncs into it yet
  - `home/` is `HOME`, where the Claude CLI keeps its sign-in
  - `codex-home/` and `claude-home/` belong to the CLIs
  - `backups/` holds the nightly copies
  - `vault/` is the Pi's copy of the Obsidian vault
  - `syncthing/` holds Syncthing's config, its keys and old versions of notes
- **One writer.** The Deployment runs one replica with `strategy: Recreate`, so two BT processes never share the database.
- **Vault sync.** Syncthing keeps `/data/vault` in step with the owner's Mac, over Tailscale only. It mounts `vault/` and `syncthing/` and nothing else, so it can't read BT's database or the CLI sign-ins. See "Vault sync" below.
- **Voice.** There is no server voice. It needs Ollama, which the Pi doesn't run. Voice comes back with on-device speech in the iPhone and Mac apps.

## First install

1. Create the `bt-env` Secret, which holds `BT_MCP_TOKEN`. Generate the token on the Mac and pipe it in, so it never appears on a command line. The Pi has no `openssl`.

   ```bash
   openssl rand -hex 24 | tr -d '\n' | ssh firefly-pi 'sudo k3s kubectl create secret generic bt-env --from-file=BT_MCP_TOKEN=/dev/stdin --dry-run=client -o yaml | sudo k3s kubectl apply -f -'
   ```

   Keep the token out of git and manifests. The pod won't start without this Secret.

2. Run the tests, then ship from the repository root with a clean tree:

   ```bash
   make test SUITE=server
   ```

   ```bash
   ~/Documents/firefly/deploy/ship.sh bt server deploy/firefly.yaml
   ```

   `ship.sh` builds the image, pushes it to Firefly's Zot registry on `firefly-pi`, applies the manifest, and waits for the rollout. The first push sends about 0.75GB. Later pushes send only the layers that changed. The image tag is BT's commit, plus a timestamp if the tree has uncommitted changes.

3. Make sure Tailscale Serve is deployed. It ships with Firefly's own NixOS config (`nix/deploy.sh firefly-pi` from the Firefly repo). The tailnet also needs HTTPS certificates turned on. The first request after a new certificate can time out while Tailscale fetches it.

4. Sign in to both CLIs. Never copy credentials from another machine.
   - **Claude:** run this, and the sign-in lands in `/data/home`:

     ```bash
     ssh -t firefly-pi sudo k3s kubectl exec -it deploy/bt -- claude auth login
     ```

   - **Codex:** in the installed BT's settings, set the server address, then sign in under Codex. BT Dev works too, once you turn on "Allow a server that isn't on this Mac".

5. Run one real turn through each provider:

   ```bash
   ssh firefly-pi 'sudo k3s kubectl exec deploy/bt -- python scripts/smoke_provider.py claude; sudo k3s kubectl exec deploy/bt -- python scripts/smoke_provider.py codex'
   ```

   Claude should reply `ready`. Codex should use `memory_search`, which also checks `/mcp` and the token.

6. Set up Syncthing in [the Pi's web UI](#opening-the-pis-web-ui) before pairing anything. These settings live only on the volume, so a new volume needs them again. Until they are set, the Pi announces itself to Syncthing's public discovery servers.
   - Under Settings, Connections, turn off global discovery, local discovery, relaying and NAT traversal, and set the listen address to `tcp://:22000`.
   - Under Actions, Advanced, Options, turn off crash reporting.
   - Add the folder with ID `obsidian-vault`, path `/data/vault` and type Receive Only. Give it staggered versioning for 90 days in `/data/syncthing/versions`, and the ignore patterns from [Pairing a device](#pairing-a-device).

   Then pair the Mac, but make its folder Send Only instead of Receive Only, because it holds the notes. Once the files match, switch both folders to Send & Receive.

## Updates and rollback

To deploy a new commit, run `make test SUITE=server` and then the same `ship.sh` command. Shipping the same clean commit twice changes nothing.

`ship.sh` waits two minutes for the rollout. If BT's image changed in its larger layers, the Pi can take longer than that to pull it (3m49s for a 0.73GB image on 2026-12-20), and `ship.sh` exits with an error while the rollout carries on. The old pod has already stopped, so BT is down until the pull finishes. Check the pod before rolling back:

```bash
ssh firefly-pi 'sudo k3s kubectl rollout status deploy/bt --timeout=300s; sudo k3s kubectl describe pod -l app=bt | tail -15'
```

To go back to the previous image:

```bash
ssh firefly-pi sudo k3s kubectl rollout undo deploy/bt
```

A rollback switches the code only. If the newer release migrated the database, restore a backup taken before it (see below).

Settings live in the `bt-config` ConfigMap in `deploy/firefly.yaml`. Edit them there and ship again. BT reads its settings at startup, so ship or run `rollout restart deploy/bt` after a change.

## Checking on it

```bash
ssh firefly-pi 'sudo k3s kubectl get pod -l app=bt -o wide; curl -s 127.0.0.1:8080/ready'
```

```bash
ssh firefly-pi sudo k3s kubectl logs deploy/bt --tail=50
```

`/health` reports that the process is up. `/ready` checks the database and the provider in `BT_PROVIDER`, and returns 503 only when the database can't be read or that CLI isn't installed. A signed-out CLI still returns 200 and shows its status under `providers`. `/providers` lists both subscriptions.

The cluster has no metrics-server. To read the pod's memory, read its cgroup:

```bash
ssh firefly-pi 'sudo k3s kubectl exec deploy/bt -- sh -c "cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak"'
```

In its first day the pod used about 160MiB, peaking near 400MiB, against a 1Gi request and a 2Gi limit.

`kubectl exec` and `kubectl logs` use the `bt` container unless you add `-c syncthing`. Syncthing's peak was 433MiB of its 512MiB limit after the first sync, but only about 40MiB of that was Syncthing itself. The rest was file cache, which the kernel frees when it needs to. Check `anon` in `/sys/fs/cgroup/memory.stat` before raising the limit.

## Count scheduled turns

This counts each schedule's runs over the last week. It opens the database read-only and prints names and counts, never what a run said:

```bash
ssh firefly-pi 'sudo k3s kubectl exec -i deploy/bt -- python -' <<'PY'
import sqlite3
db = sqlite3.connect("file:/data/bt.sqlite3?mode=ro", uri=True)
found = db.execute("""
    SELECT COALESCE(s.name, '(deleted)'), COUNT(*), SUM(j.attempts),
        SUM(j.state = 'completed' AND j.silent), SUM(j.state = 'completed' AND NOT j.silent), SUM(j.state = 'failed')
    FROM jobs j LEFT JOIN schedules s ON s.id = j.schedule_id
    WHERE j.kind = 'check' AND j.created_at > unixepoch('now', '-7 days')
    GROUP BY j.schedule_id ORDER BY 1
""")
print("schedule | runs | attempts | silent | posted | failed")
for row in found:
    print(*row, sep=" | ")
PY
```

`attempts` is what counts toward your plan. It is the number of provider turns the runs started, so a run that was passed to the other provider or started again after a restart counts more than once. Runs that are still open or were cancelled are only under `runs` and `attempts`.

## Providers

Text chat runs on the owner's subscriptions. BT uses no API keys and refuses to start while `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `OPENAI_API_KEY` is set. Each conversation answers through Claude or Codex, and BT falls back to the other one when the first fails before any output. `BT_PROVIDER` only picks the provider for new conversations.

BT never reads the CLIs' credentials. The Claude CLI keeps its sign-in under `HOME` (`/data/home`). Codex runs as one `codex app-server` with `CODEX_HOME=/data/codex-home`.

## Vault sync

Syncthing runs on the Pi and on the Mac, with one shared folder: ID `obsidian-vault`, at `/data/vault` on the Pi. Both sides are Send & Receive, so a change or a deletion on either one reaches the other within seconds.

The Mac connects out to the Pi on TCP 22000 over Tailscale. Discovery, relays and NAT mapping are off on both devices. The Pi's firewall doesn't open 22000 or 8384 to the local network, and the web UI on 8384 listens on loopback only.

### Opening the Pi's web UI

Keep this running, then visit `http://localhost:8385`:

```bash
ssh -N -L 8385:127.0.0.1:8384 firefly-pi
```

The Mac's own web UI is at `http://127.0.0.1:8384`.

Syncthing's command line also works inside the pod, but only with `STGUIADDRESS` unset. Otherwise it asks for an API key:

```bash
ssh firefly-pi 'sudo k3s kubectl exec deploy/bt -c syncthing -- env -u STGUIADDRESS /bin/syncthing cli show connections'
```

### Restoring an old version

Syncthing keeps a file's old version only when the change came from another device. So the Pi holds what the Mac changed or deleted, and the Mac holds what the Pi changed or deleted. Both keep versions for 90 days:

- on the Pi, in `/data/syncthing/versions`
- on the Mac, in `~/vault-backups/versions`

Open the web UI of the device that did not make the change. Expand the folder, choose Versions, pick a time next to the file and choose Restore. The restored file syncs back to the other device.

If a note was edited on both devices while they were apart, one edit keeps the name and the other is saved beside it as `<name>.sync-conflict-<date>-<time>-<device>.md`. Merge them by hand and delete the conflict file.

The Pi's copy and its old versions are on the same drive, so they don't replace a backup. Firefly's planned restic job will cover them.

### Pausing sync

Choose Pause on the folder in either web UI. Both devices keep their full copy, and changes cross when you resume.

### Pairing a device

1. On the new device, turn off global discovery, local discovery, relaying and NAT traversal under Settings, Connections. Set its listen address to `tcp://127.0.0.1:22000` if it only connects out. On a Mac, also turn on "Start at login" in the Syncthing app's preferences, or sync stops after the next restart.
2. Add the Pi by its device ID, with the address `tcp://firefly-pi.<tailnet>.ts.net:22000`. On the Pi, add the new device and leave its address as `dynamic`. Keep device IDs out of git.
3. Set these ignore patterns on the new device, because Syncthing doesn't sync them:

   ```text
   (?d).DS_Store
   /.obsidian/workspace*.json
   ```

4. Add the folder on the new device as Receive Only, with staggered versioning, and share it from the Pi. Switch it to Send & Receive once its files match.

Both folders must belong to uid 1000. If Syncthing can't write to them on a new volume, find the volume's folder as in "Backups and restore" and run `sudo chown 1000:1000 vault syncthing` there.

### Upgrading Syncthing

The Pi's version is pinned by tag and digest in `deploy/firefly.yaml`, and the Docker image can't upgrade itself. The Mac app updates itself. To move the Pi to a new version, look up its digest, change both in the manifest, and ship:

```bash
docker buildx imagetools inspect docker.io/syncthing/syncthing:<version>
```

## Backups and restore

The `bt-backup` CronJob runs at 03:30 America/Chicago. It runs `python -m bt.backup /data/bt.sqlite3 /data/backups`, which takes a consistent copy with SQLite's backup API, checks its integrity, and keeps the 7 newest. It then copies the attachments that database names into `backups/attachments/`, which all the backups share, and deletes the ones no kept backup uses. If a file is missing or damaged, the job fails so you notice, but the database copy and every other file are kept. Copying the live database file is not safe.

The copies sit on HDD 1, the same drive as the database. Firefly's planned restic job will copy every volume to HDD 2. Until it exists, a dead drive loses both the database and its backups. The nightly job doesn't copy the memories, skills or vault.

To take a backup now and check it:

```bash
ssh firefly-pi 'sudo k3s kubectl create job bt-backup-now --from=cronjob/bt-backup && sudo k3s kubectl wait --for=condition=complete job/bt-backup-now --timeout=180s && sudo k3s kubectl logs job/bt-backup-now; sudo k3s kubectl delete job bt-backup-now'
```

To restore a backup, work in the volume's folder on the Pi itself. BT runs as uid 1000, so restored files must belong to it.

1. Find the folder and stop BT:

   ```bash
   ssh firefly-pi 'sudo k3s kubectl get pv -o jsonpath="{.items[?(@.spec.claimRef.name==\"bt-data\")].spec.local.path}"; echo; sudo k3s kubectl scale deploy/bt --replicas=0'
   ```

2. Open a shell on the Pi with `ssh firefly-pi`, then `cd` into that folder with `sudo`. Move `bt.sqlite3`, `bt.sqlite3-wal` and `bt.sqlite3-shm` aside, and copy the backup into place:

   ```bash
   sudo install -o 1000 -g 1000 -m 600 backups/<backup>.sqlite3 bt.sqlite3
   ```

   If `backups/attachments` exists, move the live `attachments` folder aside too and copy the backed-up files in. BT deletes the ones this database doesn't use.

   ```bash
   sudo mv attachments attachments.old
   sudo cp -R backups/attachments attachments
   sudo chown -R 1000:1000 attachments
   ```

3. Start BT again, and check that a conversation you expect is there before deleting the files you moved aside:

   ```bash
   ssh firefly-pi 'sudo k3s kubectl scale deploy/bt --replicas=1'
   ```

## Moving data in from another server

Two BT servers would split the transcripts, so only one runs at a time.

1. Stop BT on the old server. Take a backup there with `python -m bt.backup <db> <dir>` or `sqlite3 <db> ".backup <file>"`. Copy it to the Mac along with the memories and skills folders and the attachments: `<dir>/attachments` from `bt.backup`, or the `attachments` folder beside the database.
2. Clear the old server's CLI session references on the copy. They point at sessions that don't exist on the Pi. Clearing them makes each conversation's next turn start fresh, with the full history handed over.

   ```bash
   sqlite3 bt.sqlite3 "DELETE FROM provider_refs"
   ```

3. Copy everything to the Pi with `scp`. Then restore the database and attachments as above, and copy the memories and skills into the volume's `memories/` and `skills/` folders with the same `sudo install -o 1000 -g 1000` ownership.
4. Point the Mac app and the browser at the Serve address.
5. Leave the old server off.

## Limits

- One process, one replica. Conversation leases live in that process. A turn the Mac app has open is kept in the database instead, so its conversation stays busy across a restart. A busy conversation returns HTTP 409 rather than mixing two devices' turns.
- `firefly-pi` is a single point of failure. If the Pi or HDD 1 goes down, BT is down. k3s waits for `/mnt/hdd`, so after a reboot BT is back only once the drive mounts. Firefly's `hdd-rescan` unit handles the drive's slow cold-boot spin-up; if BT stays down after a reboot, check `findmnt /mnt/hdd` and `journalctl -b -u hdd-rescan` on the Pi.
- The registry runs on `firefly-pi` and is reachable only on the tailnet. If k3s garbage-collects BT's image, it pulls it from the registry again.
- Every device on the tailnet that can reach `firefly-pi` sees every conversation. Use tailnet grants to limit which devices can reach it, and remove a device's tailnet access to revoke it.
- Keep `BT_DEVUI` unset. The `/` client doesn't need developer routes.
