# Running BT on Firefly

BT runs as one container on `firefly-pi`, Pi #1 of the owner's Firefly k3s cluster (`~/Documents/firefly`). It serves one owner. The Mac app and the browser client at `/` reach it at `https://firefly-pi.tail868a2f.ts.net:8443`, through Tailscale Serve. BT has no login, so the tailnet is its only access boundary.

Firefly's `docs/hosting-an-app.md` covers how apps run there in general. This guide covers what is specific to BT. Every command below that reaches `firefly-pi` changes or reads the live server, so run it on purpose. An agent asks the owner before each one.

## How it fits together

- **Image.** `server/Dockerfile` builds an arm64 image with Python 3.14, BT, and the two CLIs at pinned versions: Claude Code 2.1.330 and Codex 0.175.0. Change a pin on purpose, together with new replay fixtures.
- **Manifest.** `deploy/firefly.yaml` holds four objects:
  - the `bt-config` ConfigMap with BT's settings
  - the `bt-data` volume
  - the `bt` Deployment
  - the `bt-backup` CronJob
- **Network.** The pod uses the host network and BT listens on `127.0.0.1:8080`. There is no Service or Ingress, because every `*.diamondjdev.me` hostname is public through Cloudflare. Firefly's `nix/bt-serve.nix` runs `tailscale serve --https=8443` on the host to forward the tailnet to that port.
- **State.** Everything BT keeps is on the `bt-data` volume, mounted at `/data`. It sits on HDD 1, under `/mnt/hdd/k3s-storage/`:
  - `bt.sqlite3` holds conversations
  - `memories/` holds memory notes
  - `home/` is `HOME`, where the Claude CLI keeps its sign-in
  - `codex-home/` and `claude-home/` belong to the CLIs
  - `backups/` holds the nightly copies
- **One writer.** The Deployment runs one replica with `strategy: Recreate`, so two BT processes never share the database.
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

   `ship.sh` builds the image, copies it into the Pi's containerd, applies the manifest, and waits for the rollout. The image is about 1.5GB, so the copy takes several minutes. The image tag is BT's commit, plus a timestamp if the tree has uncommitted changes.

3. Make sure Tailscale Serve is deployed. It ships with Firefly's own NixOS config (`nix/deploy.sh firefly-pi` from the Firefly repo). The tailnet also needs HTTPS certificates turned on. The first request after a new certificate can time out while Tailscale fetches it.

4. Sign in to both CLIs. Never copy credentials from another machine.
   - **Claude:** run this, and the sign-in lands in `/data/home`:

     ```bash
     ssh -t firefly-pi sudo k3s kubectl exec -it deploy/bt -- claude auth login
     ```

   - **Codex:** in the Mac app's settings, set the server address, then sign in under Codex.

5. Run one real turn through each provider:

   ```bash
   ssh firefly-pi 'sudo k3s kubectl exec deploy/bt -- python scripts/smoke_provider.py claude; sudo k3s kubectl exec deploy/bt -- python scripts/smoke_provider.py codex'
   ```

   Claude should reply `ready`. Codex should use `memory_search`, which also checks `/mcp` and the token.

## Updates and rollback

To deploy a new commit, run `make test SUITE=server` and then the same `ship.sh` command. Shipping the same clean commit twice changes nothing.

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

## Providers

Text chat runs on the owner's subscriptions. BT uses no API keys and refuses to start while `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `OPENAI_API_KEY` is set. Each conversation answers through Claude or Codex, and BT falls back to the other one when the first fails before any output. `BT_PROVIDER` only picks the provider for new conversations.

BT never reads the CLIs' credentials. The Claude CLI keeps its sign-in under `HOME` (`/data/home`). Codex runs as one `codex app-server` with `CODEX_HOME=/data/codex-home`.

## Backups and restore

The `bt-backup` CronJob runs at 03:30 America/Chicago. It runs `python -m bt.backup /data/bt.sqlite3 /data/backups`, which takes a consistent copy with SQLite's backup API, checks its integrity, and keeps the 7 newest. Copying the live database file is not safe.

The copies sit on HDD 1, the same drive as the database. Firefly's planned restic job will copy every volume to HDD 2. Until it exists, a dead drive loses both the database and its backups.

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

3. Start BT again, and check that a conversation you expect is there before deleting the files you moved aside:

   ```bash
   ssh firefly-pi 'sudo k3s kubectl scale deploy/bt --replicas=1'
   ```

## Moving data in from another server

Two BT servers would split the transcripts, so only one runs at a time.

1. Stop BT on the old server. Take a backup there with `python -m bt.backup <db> <dir>` or `sqlite3 <db> ".backup <file>"`. Copy it to the Mac along with the memories folder.
2. Clear the old server's CLI session references on the copy. They point at sessions that don't exist on the Pi. Clearing them makes each conversation's next turn start fresh, with the full history handed over.

   ```bash
   sqlite3 bt.sqlite3 "DELETE FROM provider_refs"
   ```

3. Copy both to the Pi with `scp`. Then restore the database as above, and copy the memories into the volume's `memories/` folder with the same `sudo install -o 1000 -g 1000` ownership.
4. Point the Mac app and the browser at the Serve address.
5. Leave the old server off.

## Limits

- One process, one replica. Conversation leases live in that process. A busy conversation returns HTTP 409 rather than mixing two devices' turns.
- `firefly-pi` is a single point of failure. If the Pi or HDD 1 goes down, BT is down. k3s waits for `/mnt/hdd`, so after a reboot BT is back only once the drive mounts. Firefly's `hdd-rescan` unit handles the drive's slow cold-boot spin-up; if BT stays down after a reboot, check `findmnt /mnt/hdd` and `journalctl -b -u hdd-rescan` on the Pi.
- `ship.sh` copies the image into `firefly-pi` only, since there is no registry yet. k3s can garbage-collect imported images when the disk fills. If the pod restarts with `ErrImageNeverPull`, ship again.
- Every device on the tailnet that can reach `firefly-pi` sees every conversation. Use tailnet grants to limit which devices can reach it, and remove a device's tailnet access to revoke it.
- Keep `BT_DEVUI` unset. The `/` client doesn't need developer routes.
