# Firefly Bring-up Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** BT runs as one container on `firefly-pi`, with its state on HDD 1, reachable only through Tailscale Serve, and the NixOS desktop service is stopped.

**Architecture:** One arm64 image (`server/Dockerfile`) carries Python 3.14, BT, and the pinned `claude` and `codex` CLIs. `deploy/firefly.yaml` runs it as a single `Recreate` Deployment with `hostNetwork` on `127.0.0.1:8080`, one local-path PVC on HDD 1, and a nightly backup CronJob that reuses `python -m bt.backup`. Tailscale Serve on the host (a Firefly change) is the only way in.

**Tech Stack:** Docker Desktop (arm64), k3s on NixOS, Firefly's `deploy/ship.sh`, Python 3.14 with uv, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md`, sections "Owner decisions", "Deployment" and phase 1 of "Order of work". Firefly's `docs/hosting-an-app.md` and `AGENTS.md`.

## Global Constraints

- Every command that reaches `firefly-pi`, Cloudflare or the NixOS desktop needs the owner's approval for that one run. That covers `ship.sh`, `ssh firefly-pi ...`, `nix/deploy.sh` and `systemctl` on the desktop. Each such command is written out verbatim below so the approval names an exact run.
- Pinned CLI versions: Claude Code `2.1.330` (the version the replay fixtures in `server/tests/fixtures/claude/` were recorded with) and Codex `0.175.0` (README).
- BT never reads CLI credentials. The owner runs `claude auth login` in the pod. Codex signs in from the Mac app. The owner creates the `bt-env` Secret. No token goes in git or a manifest.
- No Ingress, no Service. BT binds `127.0.0.1` on the host network.
- `nodeSelector: role: control`, `replicas: 1`, `strategy: Recreate`.
- Memory: 1Gi request, 2Gi limit. Stop and ask the owner if the pod needs more.
- State on the `bt-data` PVC at `/data`: `BT_DB_PATH=/data/bt.sqlite3`, `BT_MEMORY_DIR=/data/memories`, `HOME=/data/home`.
- Backups: nightly, with SQLite's backup API, to `/data/backups/`, keeping 7.
- Run `make test SUITE=server` before every ship.
- Firefly changes go on their own branch and PR in `~/Documents/firefly`, in a new worktree off `origin/main`. Leave `feat/firefly-pi-hdd` alone.

## Stop conditions

Stop and bring it to the owner if any of these happens:

- HDD 1 isn't mounted on `firefly-pi`, or local-path doesn't put volumes on it. Nothing that applies `deploy/firefly.yaml` runs before this is settled, because the first ship creates `bt-data`.
- Either pinned CLI crashes on the Pi's 16K pages.
- The pod needs more than about 2Gi.

## Review Focus

1. **Probes on the host network.** kubelet probes the pod IP by default, which on `hostNetwork` is the node's address, where BT doesn't listen. Both probes need `host: 127.0.0.1`.
2. **`/ready` spawns a CLI.** A cold `claude --version` plus `claude auth status` on a Pi can take seconds. The readiness probe gets a 10s timeout, and a startup probe covers the first boot, inside `ship.sh`'s 120s rollout wait.
3. **The Codex smoke test in the pod.** `scripts/codex_live.prepare_env` puts its throwaway database in `server/`, so `codex-home` resolves to `/app/server/codex-home`, which isn't signed in. Task 2 moves the throwaway database beside `BT_DB_PATH`.
4. **Stale resume refs after the move.** The copied database holds `provider_refs` rows for CLI sessions that don't exist on the Pi. Clearing the table on the copy makes every conversation's next turn start fresh with a full handoff (`set_native_ref(None)` deletes the row, which also resets the marker).
5. **The `IMAGE` placeholder.** `ship.sh` replaces every `IMAGE` in the manifest. The CronJob uses it too, and the word appears nowhere else in the file, comments included.

---

## Part A: local work (no approvals needed)

### Task 1: The image

**Files:**
- Create: `server/Dockerfile`
- Create: `server/.dockerignore`

**Interfaces:**
- Produces: an arm64 image whose `CMD` is `bt`, with `claude` and `codex` on `PATH`, working directory `/app`, running as uid 1000. A build stage named `clis` holds only the two CLIs, for the 16K check in Task 5.

- [ ] **Step 1:** Write the `clis` stage: `node:22-bookworm-slim`, `npm install -g @anthropic-ai/claude-code@2.1.330 @openai/codex@0.175.0`.
- [ ] **Step 2:** Write the final stage: `python:3.14-slim-bookworm`, Node runtime copied from `clis` along with the global npm modules, uv copied from `ghcr.io/astral-sh/uv`, `uv sync --frozen --no-dev --python 3.14` in `/app`, then the `bt/` and `scripts/` sources. `ENV PATH=/app/.venv/bin:$PATH`, `USER 1000:1000`, `CMD ["bt"]`.
- [ ] **Step 3:** `.dockerignore` excludes `.venv`, `__pycache__`, `tests`, `*.sqlite3*`, `.env`, `claude-home`, `codex-home`, `memory`.
- [ ] **Step 4: Build and check.** Run from `server/`:

  ```bash
  docker build --platform linux/arm64 -t bt:local .
  docker run --rm bt:local sh -c 'getconf PAGESIZE; claude --version; codex --version'
  ```

  Expected: `4096` (Docker Desktop, so this proves nothing about 16K), `2.1.330 (Claude Code)`, `codex-cli 0.175.0`.
- [ ] **Step 5: Run it.**

  ```bash
  docker run --rm -d --name bt-local -p 127.0.0.1:18080:8080 -e BT_HOST=0.0.0.0 -e BT_DB_PATH=/data/bt.sqlite3 -e BT_MEMORY_DIR=/data/memories -e HOME=/data/home --tmpfs /data:uid=1000 bt:local
  curl -s localhost:18080/health; curl -s localhost:18080/ready
  docker stats --no-stream bt-local; docker image ls bt:local
  ```

  Expected: both 200. `/ready` shows Claude installed and signed out. `BT_HOST=0.0.0.0` is only for this test; if config refuses it, use `--network host` instead. Write the image size and idle memory into the PR.
- [ ] **Step 6:** If the image is over about 3GB or idle memory is over 1Gi, look at the voice packages. `pipecat` is imported at module top in `bt/tools/registry.py`, `bt/llm/provider.py` and `bt/transcript/store.py`, so an optional group means a code change. Do it only if the numbers force it.
- [ ] **Step 7:** Commit: `feat: build BT as an arm64 image`.

### Task 2: Smoke script finds the signed-in Codex home

**Files:**
- Modify: `server/scripts/codex_live.py` (`prepare_env`)
- Test: `server/tests/test_codex_live.py`

**Interfaces:**
- Produces: `prepare_env()` puts the throwaway database in the directory of the configured `BT_DB_PATH` (default `bt.sqlite3`, relative to the working directory), so `codex-home` beside it is the real one.

- [ ] **Step 1: Failing test.** `test_prepare_env_keeps_codex_home_beside_the_configured_database`: set `BT_DB_PATH` to `tmp_path / "bt.sqlite3"`, call `prepare_env()`, and assert `Path(os.environ["BT_DB_PATH"]).parent == tmp_path`.
- [ ] **Step 2:** Run `uv run python -m pytest -q tests/test_codex_live.py`. Expected: FAIL (the parent is `server/`).
- [ ] **Step 3:** Change `prepare_env` to use `Path(os.environ.get("BT_DB_PATH", "bt.sqlite3")).resolve().parent`.
- [ ] **Step 4:** Run the test. Expected: PASS.
- [ ] **Step 5:** Commit: `fix: run the codex smoke test beside the configured database`.

### Task 3: Backup keeps 7 copies

**Files:**
- Modify: `server/bt/backup.py` (`main`)
- Test: `server/tests/test_backup.py`

**Interfaces:**
- Produces: `python -m bt.backup <source> <directory>` keeps the 7 newest `bt-*.sqlite3` files.

- [ ] **Step 1: Failing test.** `test_main_keeps_the_seven_newest_copies`: create 9 files named `bt-2026120{1..9}T000000000000.sqlite3` in a directory, run `main()` with `sys.argv` patched to a real source database and that directory, and assert 7 `bt-*.sqlite3` files remain, the two oldest gone.
- [ ] **Step 2:** Run it. Expected: FAIL (10 remain).
- [ ] **Step 3:** Set the retention to 7 (`KEEP = 7`).
- [ ] **Step 4:** Run it. Expected: PASS.
- [ ] **Step 5:** Commit: `fix: keep seven nightly backups`.

### Task 4: The manifest

**Files:**
- Create: `deploy/firefly.yaml`

**Interfaces:**
- Consumes: the image from Task 1, the `bt-env` Secret (key `BT_MCP_TOKEN`) the owner creates.
- Produces: `ConfigMap bt-config`, `PersistentVolumeClaim bt-data` (local-path, `ReadWriteOnce`, 20Gi), `Deployment bt`, `CronJob bt-backup`.

- [ ] **Step 1:** ConfigMap: `BT_HOST=127.0.0.1`, `BT_PORT=8080`, `BT_DB_PATH=/data/bt.sqlite3`, `BT_MEMORY_DIR=/data/memories`, `HOME=/data/home`, `BT_PROVIDER=claude`, `TZ=America/Chicago`.
- [ ] **Step 2:** Deployment: `replicas: 1`, `strategy: Recreate`, `hostNetwork: true`, `dnsPolicy: ClusterFirstWithHostNet`, `nodeSelector: role: control`, `securityContext: {runAsUser: 1000, runAsGroup: 1000, fsGroup: 1000}`, `envFrom` the ConfigMap and the Secret, the PVC at `/data`, requests `memory: 1Gi, cpu: 100m`, limit `memory: 2Gi`. Probes all use `host: 127.0.0.1`, port 8080: startup on `/health` (`failureThreshold: 30`, `periodSeconds: 2`), liveness on `/health`, readiness on `/ready` with `timeoutSeconds: 10`, `periodSeconds: 30`.
- [ ] **Step 3:** CronJob `bt-backup`: `schedule: "30 3 * * *"`, `concurrencyPolicy: Forbid`, same node selector, security context and PVC, command `python -m bt.backup /data/bt.sqlite3 /data/backups`, memory limit 256Mi.
- [ ] **Step 4: Validate.**

  ```bash
  sed 's|IMAGE|firefly/bt:test|g' deploy/firefly.yaml | kubectl apply --dry-run=client --validate=false -f -
  grep -c IMAGE deploy/firefly.yaml
  ```

  Expected: four objects "created (dry run)", and a count of 2.
- [ ] **Step 5:** Commit: `feat: add BT's Firefly manifest`.

---

## Part B: on `firefly-pi` (owner approval for each numbered command)

### Task 5: Probe the Pi, then check the CLIs on 16K pages

- [ ] **Step 1: Read-only probe** (approval 1):

  ```bash
  ssh firefly-pi 'findmnt /mnt/hdd; getconf PAGESIZE; sudo k3s kubectl -n kube-system get configmap local-path-config -o jsonpath="{.data.config\.json}"; echo; ss -ltn | grep -E ":(8080|8443) " || echo ports-free; free -m; df -h / /mnt/hdd 2>/dev/null'
  ```

  Go on only if `/mnt/hdd` is mounted, local-path's `paths` points under it, and 8080 and 8443 are free. Otherwise stop (see Stop conditions).
- [ ] **Step 2: CLIs on the Pi** (approval 2). Build `--target clis`, import it, and run both:

  ```bash
  docker build --platform linux/arm64 --target clis -t firefly/bt-clis:check server
  docker save firefly/bt-clis:check | ssh firefly-pi sudo k3s ctr images import -
  ssh firefly-pi 'sudo k3s ctr run --rm docker.io/firefly/bt-clis:check clis-check sh -c "claude --version && codex --version"'
  ```

  Expected: both versions print. A crash (often `Unsupported system page size` or a segfault) is a stop condition.

### Task 6: Secret and first ship

- [ ] **Step 1:** Owner creates the Secret on the Pi (owner runs it, Claude never sees the token):

  ```bash
  ssh firefly-pi 'sudo k3s kubectl create secret generic bt-env --from-literal=BT_MCP_TOKEN="$(openssl rand -hex 24)"'
  ```

  If the owner wants to keep the desktop's token so the Mac's MCP clients keep working, they paste it instead.
- [ ] **Step 2:** `make test SUITE=server`. Expected: all pass.
- [ ] **Step 3: Ship** (approval 3), from a committed tree so the tag is clean:

  ```bash
  ~/Documents/firefly/deploy/ship.sh bt server deploy/firefly.yaml
  ```

  `ship.sh` on Firefly `main` tags from the build directory's own repository, so a new BT commit gets a new tag and no `rollout restart` is needed. A dirty tree gets a `-dirty-<time>` tag.
- [ ] **Step 4: Check** (approval 4):

  ```bash
  ssh firefly-pi 'sudo k3s kubectl get pod,pvc -l app=bt -o wide; sudo k3s kubectl get pvc bt-data -o jsonpath="{.spec.volumeName}"; echo; ls -d /mnt/hdd/k3s-storage/*bt-data*; curl -s 127.0.0.1:8080/health; curl -s 127.0.0.1:8080/ready; sudo k3s kubectl top pod -l app=bt'
  ```

  Expected: pod Running on `firefly-pi`, the volume directory under `/mnt/hdd`, `/health` and `/ready` 200, memory under 1Gi.

### Task 7: Tailscale Serve (Firefly PR)

**Files (Firefly repo, branch `feat/bt-tailscale-serve` off `origin/main`):**
- Create: `nix/bt-serve.nix`
- Modify: `nix/flake.nix` (add it to `firefly-pi` only)
- Modify: `nix/tests/test_config.py`
- Modify: `AGENTS.md`, `docs/hosting-an-app.md` (a tailnet-only app section)

- [ ] **Step 1: Failing test.** `test_bt_is_served_on_the_tailnet_only`: `firefly-pi` has a `bt-tailscale-serve` service whose `ExecStart` contains `serve --bg --https=8443 http://127.0.0.1:8080`, and no agent has it.
- [ ] **Step 2:** Run the Nix tests in the `firefly-nix` builder container as Firefly's README shows. Expected: FAIL.
- [ ] **Step 3:** `nix/bt-serve.nix`: a oneshot unit, `after`/`wants` `tailscaled.service`, `RemainAfterExit`, running `tailscale serve --bg --https=8443 http://127.0.0.1:8080`, and `tailscale serve --https=8443 off` on stop.
- [ ] **Step 4:** Run the tests. Expected: PASS. Commit, push, open the Firefly PR.
- [ ] **Step 5: Deploy** after the owner merges or approves the branch (approval 5): `~/Documents/firefly/nix/deploy.sh firefly-pi`.
- [ ] **Step 6:** From the Mac: `curl -s https://firefly-pi.<tailnet>.ts.net:8443/health`. Expected: 200.

### Task 8: Sign-in and smoke

- [ ] **Step 1:** Owner runs `ssh -t firefly-pi sudo k3s kubectl exec -it deploy/bt -- claude auth login` and completes it.
- [ ] **Step 2:** Owner points the Mac app at the Serve address and signs Codex in from it.
- [ ] **Step 3: Smoke** (approval 6):

  ```bash
  ssh firefly-pi 'sudo k3s kubectl exec deploy/bt -- python scripts/smoke_provider.py claude; sudo k3s kubectl exec deploy/bt -- python scripts/smoke_provider.py codex'
  ```

  Expected: `reply='ready'` from Claude, and a Codex reply with `tools_used=['memory_search']`, each exit 0.

### Task 9: Backup and restore test

- [ ] **Step 1: Run the CronJob once and restore its copy** (approval 7):

  ```bash
  ssh firefly-pi 'sudo k3s kubectl create job bt-backup-check --from=cronjob/bt-backup && sudo k3s kubectl wait --for=condition=complete job/bt-backup-check --timeout=120s && sudo k3s kubectl logs job/bt-backup-check && sudo k3s kubectl exec deploy/bt -- python -c "import glob,sqlite3; p=sorted(glob.glob(\"/data/backups/bt-*.sqlite3\"))[-1]; c=sqlite3.connect(p); print(p, c.execute(\"pragma integrity_check\").fetchone(), c.execute(\"select count(*) from sessions\").fetchone())" && sudo k3s kubectl delete job bt-backup-check'
  ```

  Expected: the backup path, `('ok',)` and the session count matching the live database.

### Task 10: Move off the desktop

**Outcome (2026-12-11):** skipped. The desktop was offline and the owner chose to start fresh on the Pi. Steps 2 to 4 did not run; step 5 is still the owner's to do.

- [x] **Step 1:** Confirm the voice gap with the owner (now under Decisions in `docs/ROADMAP.md`): server voice ends when the desktop service stops, until on-device speech lands.
- [ ] **Step 2:** On the desktop (approval 8): stop `bt-assistant`, take a backup with the desktop's own release, and copy it plus the memories folder to the Mac. Exact paths come from the desktop's `services.bt-assistant` config, read in the same approval.
- [ ] **Step 3:** Clear the stale refs on the copy: `sqlite3 bt.sqlite3 "DELETE FROM provider_refs"`.
- [ ] **Step 4:** (approval 9) Scale `bt` to 0, copy the database and memories into `bt-data` with `kubectl cp` through a short-lived pod that mounts it, remove the pod's empty database and WAL files first, scale back to 1, and check that a known conversation is there.
- [ ] **Step 5:** Owner disables `services.bt-assistant` and `services.bt-deploy` in the desktop's NixOS config.

### Task 11: Gate, docs and PRs

**Outcome (2026-12-11):** the first reboot left `/mnt/hdd` unmounted (the drive attached as 0 bytes after a slow spin-up), so k3s and BT stayed down until a manual rescan. Firefly's `hdd-rescan` unit fixes this; the second reboot came back on its own. The owner confirmed Mac chat, browser chat and the off-tailnet phone check.

- [ ] **Step 1: Gate checks** (approval 10 for the reboot):
  - chat from the Mac app and from the browser at the Serve address
  - `ssh firefly-pi sudo reboot`, then `/health` and `/ready` over Serve once it's back
  - from a phone on home Wi-Fi with Tailscale off: `http://<pi LAN IP>:8080` and `:8443` don't answer
  - `curl -s -o /dev/null -w '%{http_code}' https://bt.diamondjdev.me` returns no BT page (Traefik 404)
  - the Task 9 restore
- [ ] **Step 2:** Rewrite `docs/DEPLOYMENT.md` for Firefly: install, secret, ship, sign-in, backups and restore, rollback with `kubectl rollout undo deploy/bt`, and moving data.
- [ ] **Step 3:** Tick step 2 in `docs/ROADMAP.md`, and add gotchas from this work to `AGENTS.md` "Learned mistakes".
- [ ] **Step 4:** Open the BT PR and the Firefly PR, each with a test plan that separates what ran on real hardware from what didn't.
