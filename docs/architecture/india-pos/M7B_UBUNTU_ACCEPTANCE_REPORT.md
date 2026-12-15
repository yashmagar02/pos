# M7b - Ubuntu 24.04 Clean-Host Acceptance Report

**Branch:** `india-pos-development`
**Starting commit:** `94952bf5cd41373e89e30d58a0fcdacff6eadb9c`
**Result: NO-GO for Ubuntu acceptance.** No genuine Ubuntu 24.04 host (or VM with
systemd and Docker Engine) exists in this environment, so the clean-host,
reboot-persistence, second-device and backup/restore acceptance items are
**Blocked** and labelled as such below. Nothing here claims production
readiness.

The deliverable of this sprint is therefore: (a) the completed acceptance matrix
with honest labels, (b) corrections to defects and stale documentation found
while auditing that matrix, and (c) a reproducible Ubuntu 24.04 runbook that a
tester can execute verbatim on a real host.

Labels used: **Implemented** / **Locally tested** / **Ubuntu host tested** /
**CI validated** / **Simulated** / **Not tested** / **Blocked**.

---

## 1. Environment used (actual, not assumed)

| Item | Value |
|------|-------|
| Development host | Windows 11 Home Single Language, build `10.0.26300.10251`, PowerShell `5.1.26100.10248` |
| Docker engine | Docker Desktop (containerized), server `29.6.2`, `linux/amd64`, storage driver `overlayfs` |
| Docker kernel | `6.18.58.1-microsoft-standard-WSL2` |
| Docker Compose | `v5.3.1` |
| WSL distributions | `docker-desktop` only (`wsl -l -v`) |
| VM tooling | none: `multipass`, `vagrant`, `VBoxManage`, `qemu-system-x86_64` all absent |
| SSH target | Windows OpenSSH present, no `~/.ssh/config`, no Linux host to reach |
| Git / Python / Node | `2.56.1.windows.2` / `3.13.17` / `v22.23.5` |

**Why this host is not acceptance evidence.** Docker Desktop runs a
containerized engine on a WSL2 kernel on Windows NTFS. It has no systemd, no
ext4, no real UID/GID ownership, and no Ubuntu userspace. The user's acceptance
criteria explicitly exclude Docker Desktop/WSL2 substitutes, so no Ubuntu item
is marked as tested here. Requests carrying a `Host` header from the same
Windows host are likewise not second-device acceptance.

---

## 2. Acceptance matrix

### 2.1 Clean Ubuntu 24.04 installation

| # | Check | Label | Notes |
|---|-------|-------|-------|
| 1 | Installer runs on clean Ubuntu 24.04 (prerequisites, Docker Engine, Compose v2, `mkcert`, `age`, `curl`, `python3`) | **Blocked** | `install-local.sh` reviewed line by line; no Ubuntu host |
| 2 | `POS_INSTALL_REF` pinned to a tag/SHA and checked out detached | **Implemented** | installer validates the ref after `git fetch`, warns on a moving ref |
| 3 | `config.env` generated with placeholder-free, distinct secrets, mode 600, refuses overwrite | **Locally tested** | `back/tests/test_local_config_generation.py` (2 passed) |
| 4 | TLS bundle assembled (`mkcert`, SAN `pos.local` + LAN IP), key/cert match, expiry, `haproxy -c` | **Blocked** | requires `mkcert` on the target; installer logic reviewed |
| 5 | `openssl` available for the certificate checks | **Implemented** (preflight) / **Blocked** (runtime) | installer calls `openssl` but never installed it; runbook now installs it explicitly |
| 6 | Docker network `pos2_net` and volume `pos_pos_pgdata` created by Compose (no manual step) | **Simulated** | rendered config shows no `external:` and no pre-created resource |
| 7 | Full stack starts (`db`, `redis`, `back`, `front`, `ws-bridge`, `haproxy`, `print-agent`) | **Blocked** | dev-overlay stack runs on the Windows host only |
| 8 | Migrations apply on a virgin database and are idempotent | **Locally tested** (historical, M8a.1) / **Blocked** (this host) | recorded in `M7B_ACCEPTANCE_TEST_REPORT.md` addendum |
| 9 | First owner registration completes | **Blocked** | needs SMTP + a real mailbox; see defect 4 |
| 10 | `back/uploads`, `config.env`, `backups/` ownership matches `DOCKER_UID:GID` on ext4 | **Blocked** | NTFS cannot demonstrate Linux ownership or modes |

### 2.2 Runtime behaviour on the installed host

| # | Check | Label | Notes |
|---|-------|-------|-------|
| 11 | `GET /api/health` → `{"status":"ok"}` through HAProxy TLS | **Locally tested** (dev overlay) / **Blocked** (install) | `http://127.0.0.1:4202/api/health` returned `{"status":"ok"}` |
| 12 | Frontend `GET /health` → 200 | **Locally tested** (dev overlay) | returned 200 |
| 13 | HTTP → HTTPS redirect and single-URL routing (`/api`, `/ws`, `/`) | **Simulated** | verified in `haproxy/haproxy.local.cfg` + rendered config |
| 14 | Backend runs the production command (no `--reload`, no source mount) | **Simulated** | rendered local overlay: `uvicorn ... --port 8020`, `PRODUCTION=true`, `ENABLE_API_DOCS=false` |
| 15 | WebSocket updates reach a connected terminal | **Blocked** | needs two clients |
| 16 | Print agent authenticated heartbeat + printer reachability | **Blocked** | no printer; agent container not started in the local install |
| 17 | Reboot survival (Docker service enabled, containers `restart: unless-stopped`, data persists) | **Blocked** | no systemd; no reboot possible here |
| 18 | Second physical LAN device: CA trust, `https://pos.local`, login, cash order + settlement | **Blocked** | no second device |
| 19 | WAN-down operation (cash order, settlement, kitchen print queue) | **Blocked** | no target LAN; no offline claim is made |

### 2.3 Backup, recovery and exposure

| # | Check | Label | Notes |
|---|-------|-------|-------|
| 20 | Encrypted backup set created (5 artifacts, age, fails closed) | **Implemented** / **Locally tested** | `scripts/backup-create.sh` + unit tests; no target host run |
| 21 | `backup-verify.sh` and `--full` accept the created set | **Implemented** / **Locally tested** | no target host run |
| 22 | Isolated restore drill (`backup-restore-drill.sh`) passes, including a closed-day financial comparison | **Blocked** | needs the offsite private age key, an owner account and a Linux host |
| 23 | Backup root `2750`, artifacts `0640`, backend read-only, create/delete denied | **Blocked** (Linux modes) | drill prints `NOT Linux` on Windows and does not claim otherwise |
| 24 | API reports the real backup state in `/system/capabilities` | **Implemented** / **Locally tested** | **defect 1 fixed in this sprint**: the local overlay had dropped `/backups` |
| 25 | Only HAProxy publishes LAN ports; PostgreSQL/Redis not published | **Simulated** | rendered local overlay: `db`/`redis` have no `published` ports |
| 26 | `config.env`, `certs/*`, `backups/` not committed | **Locally tested** | `.gitignore` checked; `git status` clean of them |
| 27 | `pos-backup.timer` not installed or enabled | **Implemented** (guard) | templates only; report and runbook forbid enabling until M10-01/M10-04 are approved |
| 28 | Update + rollback guards (dirty tree, backup-before-update, code-only rollback) | **Locally tested** (historical) | `scripts/tests/test-update-local-guards.sh`; not re-run on a host |

### 2.4 CI

| # | Check | Label | Notes |
|---|-------|-------|-------|
| 29 | `India POS CI` covers backend tests/migrations, print-agent build, frontend build, Compose validation (base+local/prod/dev), i18n, Windows/macOS repo checks | **CI validated** (historical run) | run `48644841249`, 2026-12-10: 6 jobs passed, `macOS repo checks` **cancelled** → run conclusion `failure` |
| 30 | CI re-run for this sprint's commits | **Not tested** | GitHub Actions is disabled on the fork (`HTTP 422: Actions has been disabled for this repository`); `check-runs` for this HEAD is `0` |
| 31 | Shell lifecycle scripts syntax-checked in CI | **Not tested** (gap) | no CI job runs `bash -n`; this sprint validated them manually in a Linux container (see §3) |

---

## 3. Evidence that did run in this sprint

All on the Windows development host; none of it is Ubuntu acceptance.

```text
$ docker compose --env-file config.env.local.example \
    -f docker-compose.yml -f docker-compose.local.yml config -q      -> exit 0
$ docker compose --env-file config.env.local.example \
    -f docker-compose.yml -f docker-compose.prod.yml config -q       -> exit 0
$ docker compose --env-file config.env.local.example \
    -f docker-compose.yml -f docker-compose.dev.yml config -q        -> exit 0

Rendered local overlay, back volumes (after defect 1 fix):
  /app/uploads      rw
  /app/config.env   ro
  /app/CHANGELOG.md ro
  /backups          ro        BACKUP_ROOT=/backups

$ docker run --rm -v "$PWD:/w" --entrypoint bash pos-back:latest /w/tmp/bashsyntax.sh
  install-local.sh start-local.sh stop-local.sh update-local.sh health-check-local.sh
  scripts/backup-create.sh scripts/backup-verify.sh scripts/backup-restore-drill.sh
  scripts/backup-preflight.sh scripts/update-backup.sh                     -> exit=0

$ python -m pytest back/tests/test_local_compose_overlay.py \
                   back/tests/test_local_config_generation.py -q         -> 4 passed

$ curl http://127.0.0.1:4202/api/health                                 -> {"status":"ok"}
$ curl -o /dev/null -w '%{http_code}' http://127.0.0.1:4202/health      -> 200
```

The `bash -n` run happened **inside a Linux container** because the host's WSL
bash is unusable (`execvpe(/bin/bash) failed`). Compose validation is static
config rendering, not a running install.

---

## 4. Defects found by the audit and their corrections

| # | Defect | Impact | Correction |
|---|--------|--------|-----------|
| 1 | `docker-compose.local.yml` replaced the base `back` volume list with `!override` and dropped `./backups:/backups:ro`, while `BACKUP_ROOT=/backups` stayed set | `/system/capabilities` and the UI could never report the real backup state on an installed LAN server, even with valid backups on disk | Mount restored (`docker-compose.local.yml`), with `back/tests/test_local_compose_overlay.py` as the regression guard (static assertion + rendered-config assertion) |
| 2 | `LOCAL_DEPLOYMENT.md` §7 restore drill used a single-file `backups/pos_pre_update_*.sql.age` and `age -d \| psql` | The documented drill does not exist any more; a tester following it would find no such file and could restore a dump into the live database | Section rewritten to the canonical five-artifact set, `scripts/backup-verify.sh --full` vs a real drill, `scripts/backup-restore-drill.sh`, offsite key, and the `pos-backup.timer` hold |
| 3 | `config.env.local.example` described the preflight estimate as `2 x (database + uploads) + 1 MiB` | Operators sizing a backup disk would under-estimate by roughly the whole database | Comment updated to the real M10.2a.3 formula (`3 × D_est + 2 × U_tar + U_disk + 2 MiB`) |
| 4 | Post-install steps created the first owner **before** configuring SMTP | Owner signup requires a 6-digit email code; with SMTP unset the code never arrives and the owner cannot log in | Runbook step added, `SMTP_*`/`EMAIL_FROM` marked as required-before-registration in the config table and in `config.env.local.example` |
| 5 | `LOCAL_DEPLOYMENT.md` claimed installer step 7 verifies the TLS bundle and the print-agent container/heartbeat/reachability | Overstated verification: step 4 does TLS validation; step 7 checks API, frontend, database; `health-check-local.sh` does the deeper checks | Text corrected; `openssl` added to the documented prerequisites |
| 6 | `M10_RESTORE_RUNBOOK.md` still described backup root `0700` / artifacts `0600` | Contradicted the implemented policy (`2750`/`0640`) and the drill, which fails on a mismatch | Corrected to `2750`/`0640` in the runbook and its evidence template |

No test was weakened or replaced with a mock to make anything pass.

---

## 5. Reproducible Ubuntu 24.04 runbook

Run on a **clean Ubuntu 24.04 LTS** machine (4+ cores, 8 GB RAM, 256 GB SSD) on
the restaurant LAN, with internet for installation and a DHCP reservation or
static address for the server. Use a tag or SHA for `POS_INSTALL_REF`; never
accept a moving ref as production evidence.

### R0 - Record the host

```bash
uname -a; cat /etc/os-release; lsb_release -a 2>/dev/null
docker version; docker compose version
```

Save the output. It is the only proof that the host is a genuine Ubuntu 24.04
with systemd and Docker Engine rather than a substitute.

### R1 - Prerequisites

```bash
sudo apt update && sudo apt install -y git openssl age
sudo systemctl status docker --no-pager   # after install, must be enabled+active
```

### R2 - Install

```bash
sudo mkdir -p /opt/pos && sudo chown "$USER" /opt/pos
git clone https://github.com/yashmagar02/pos.git /opt/pos
cd /opt/pos
sudo POS_INSTALL_REF=<tag-or-sha> ./install-local.sh 2>&1 | tee /tmp/pos-install.log
```

Expect: prerequisite install, config generation with secrets written to
`config.env` (mode 600), `certs/` with `pos.local` + LAN-IP SANs, image build,
db+redis start, `python -m app.migrate`, full stack start, health verification.
The installer exits non-zero on a critical failure. It only **warns** when
`AGE_PUBLIC_KEY` or `PRINT_AGENT_TOKEN` is not yet set - both must be set before
go-live.

Log out and back in once (the installer adds `SUDO_USER` to the `docker` group).

### R3 - Prove the rendered config and running stack

```bash
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml config > /tmp/pos-compose.yml
grep -n 'published' /tmp/pos-compose.yml          # only haproxy 80/443
grep -n '/backups' /tmp/pos-compose.yml           # read-only backend mount
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml ps
docker volume ls | grep pos_pgdata
./health-check-local.sh     # must exit 0; run with sudo only if needed for probes
```

Record `docker compose ps`, the health-check output and `docker volume ls`.

### R4 - Register the owner (SMTP required)

1. Fill `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_FROM` in
   `config.env` with a real mailbox (never `example.com`), then `./start-local.sh`.
2. Open `https://pos.local/register`, create the owner account, enter the 6-digit
   code from the signup email, then log in.

### R5 - Print agent

1. Settings → Printing → Create Agent; paste the token into
   `config.env` (`PRINT_AGENT_TOKEN`), set the printer IPs, `./start-local.sh`.
2. `./health-check-local.sh` must report the agent container running, a heartbeat
   within 60 s and the printer reachable from the agent network.
3. Settings → Printing → Test Receipt / Test Kitchen; keep the paper and the
   printer self-test output as evidence.

### R6 - Second physical device (required)

On a second device on the same LAN: import `certs/rootCA.pem` into the OS trust
store, open `https://pos.local` **without** any certificate bypass, log in, create
a cash order, settle it, and confirm a WebSocket update appears on a second
terminal. Record screenshots and the exact browser/OS versions. A `curl` with a
`Host` header from the server is not this test.

### R7 - WAN-down

Disable the internet uplink (keep the LAN switch/router up). Repeat: login, cash
order, settlement, kitchen print. Restore the uplink afterwards. Record what
fails (SMTP, online payments and updates are expected to).

### R8 - Reboot persistence

```bash
sudo reboot
# after boot, as the operator (no manual start commands):
systemctl is-enabled docker; systemctl is-active docker
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml ps
./health-check-local.sh
```

Confirm data and login persist and that no container was started by hand.

### R9 - Backup (manual, timer stays off)

```bash
export AGE_PUBLIC_KEY=age1...            # or set it in config.env
./scripts/backup-create.sh --result-file /tmp/backup-result.txt
./scripts/backup-verify.sh --root backups --archive latest
./scripts/backup-verify.sh --root backups --archive latest --full   # needs the private key
ls -l backups/daily
stat -c '%a %U:%G' backups backups/daily
```

Expect five artifacts per set, `2750` on the root and tier directory, `0640` on
the artifacts, and no plaintext SQL anywhere.

**Do not install or enable `pos-backup.timer`.** It stays off until M10-01 (RPO)
and M10-04 (retention) are approved; the unit templates exist but nothing
installs them.

### R10 - Restore drill (mandatory before go-live)

```bash
export BACKUP_AGE_IDENTITY_FILE=/media/offline/age-identity.txt   # off this server, outside the repo
export DRILL_LOGIN_EMAIL='<owner account with report access>'
export DRILL_LOGIN_PASSWORD='<its password>'
./scripts/backup-restore-drill.sh --root backups --archive latest 2>&1 | tee /tmp/pos-drill.log
```

The drill uses a separate PostgreSQL 18 container, a disposable volume and
scratch uploads, checks the commit recorded in the manifest, compares row counts,
sequences, uploads and a closed-day financial total, then removes its scratch
resources. It never touches `pos_pgdata` and never publishes the database port.
If `DRILL_LOGIN_PASSWORD` cannot be provided, the financial check is reported
`PENDING` - that is a gap, not a pass. Full procedure and failure handling:
`docs/architecture/india-pos/M10_RESTORE_RUNBOOK.md`.

### R11 - Update and rollback

```bash
git status                       # must be clean; the updater refuses otherwise
./update-local.sh
```

Expect: encrypted backup created **before** checkout, code-only rollback on a
failed build/startup/health check, and no automatic database rollback. Inject a
failure (see `scripts/tests/test-update-local-guards.sh`) to confirm the message
distinguishes "no migration started" from "migrations completed".

### R12 - Exposure and permissions

```bash
sudo ss -tlnp | grep -E ':(5432|6379|8020|8021|4202|80|443)\b'
stat -c '%a %U:%G' config.env certs/*.pem back/uploads
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml config | grep -c 'published'
sudo systemctl list-timers | grep pos-backup    # must be empty
```

Expect: only 80/443 listening publicly, `config.env` 600, key 600, cert/CA 644,
uploads owned by `DOCKER_UID:GID`, and no `pos-backup` timer.

### R13 - Attach the evidence

Replace each **Blocked** row in §2 with the observed output, the host facts from
R0, and the run timestamp. Only then may the corresponding rows be relabelled
**Ubuntu host tested**.

---

## 6. Remaining blockers

1. **No genuine Ubuntu 24.04 host or VM.** No systemd host, no hypervisor
   (`multipass`/`vagrant`/VirtualBox/QEMU absent), no SSH target. Docker Desktop
   on WSL2 is explicitly not acceptable evidence.
2. **No second physical LAN device**, so CA trust, `https://pos.local` from a
   client, login, cash settlement and WebSocket updates from a client are all
   untested.
3. **No printer hardware and no UPS**, so the print-agent heartbeat/printer
   checks and power-loss behaviour remain untested (see
   `PRINTER_HARDWARE_ACCEPTANCE_CHECKLIST.md`).
4. **No backup/restore evidence on Linux**: requires the offsite private age key
   and an owner account for the financial check.
5. **CI unavailable for these commits**: Actions is disabled on the fork; the last
   run (2026-12-10, `48644841249`) passed 6 of 7 jobs with `macOS repo checks`
   cancelled.

## 7. Explicitly not tested (do not assume)

- Clean Ubuntu installation and every step of `install-local.sh` on ext4.
- `mkcert`/`openssl` certificate generation and a real HAProxy TLS handshake.
- systemd, reboot persistence, `restart: unless-stopped` behaviour on a real boot.
- Owner registration with a live SMTP server.
- Physical printing, cash drawer, kitchen/bar routing.
- WAN-down operation, UPS/power loss, PITR/WAL archiving.
- Backup creation, verification and restore drill on a Linux filesystem.
- Update rollback on a real host (only the guard tests, with stubs).

## 8. Decisions still required

`M10-01` (RPO) and `M10-04` (retention) block enabling `pos-backup.timer`;
`XP-02` (Ubuntu clean-host test) and `XP-03` (physical second device) remain open
in `docs/architecture/india-pos/PENDING_DECISIONS.md`. All three must be
answered by the customer/owner before this milestone can be closed.

## 9. Related documents

- `LOCAL_DEPLOYMENT.md` - operator runbook (corrected in this sprint).
- `M7B_ACCEPTANCE_TEST_REPORT.md` - earlier M7b audit, kept for history.
- `WINDOWS_ACCEPTANCE_TEST_REPORT.md` - Windows 11 runtime evidence.
- `M10_BACKUP_DR.md`, `M10_RESTORE_RUNBOOK.md`, `M10_2A_COMPLETION_REPORT.md` -
  backup contract, preflight sizing and restore procedure.
- `M7_HARDWARE_AND_NETWORK_REQUIREMENTS.md`,
  `PRINTER_HARDWARE_ACCEPTANCE_CHECKLIST.md` - hardware assumptions.
