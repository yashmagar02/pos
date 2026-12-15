# India POS - Local LAN Deployment Runbook

**Status:** M7b hardening implemented. Windows 11 acceptance executed (see
`docs/architecture/india-pos/WINDOWS_ACCEPTANCE_TEST_REPORT.md`). The Ubuntu
24.04 clean-host and separate-physical-LAN-client phases are **blocked**: no
genuine Ubuntu 24.04 host/VM and no second physical device are available in the
development environment. The completed matrix, reproducible runbook and exact
blocker are in `docs/architecture/india-pos/M7B_UBUNTU_ACCEPTANCE_REPORT.md`;
the earlier audit remains in `M7B_ACCEPTANCE_TEST_REPORT.md`.
**Branch:** `india-pos-development`.
**Target:** one restaurant, one server on the restaurant LAN. Supported server OS:
Ubuntu 24.04 LTS (`install-local.sh`), or Windows 10/11 with Docker Desktop
(`pos-local.ps1`). macOS/Linux-with-Docker use the same Compose files; see
`docs/architecture/india-pos/CROSS_PLATFORM_COMPATIBILITY.md`.

All commands run from the project root (`/opt/pos`). After installation, run the
lifecycle scripts as the operator user that owns `/opt/pos` and is in the `docker`
group (the installer adds `SUDO_USER` to that group; log out and back in once).
`sudo ./install-local.sh` is the only step that requires root.

All commands below assume that user; if the group change is not active yet, prefix
with `sudo`. Windows equivalents are in section 3b.

---

## 1. What this deployment is

- One Docker Compose stack: PostgreSQL, Redis, FastAPI backend, WebSocket bridge,
  Angular frontend served by nginx, HAProxy, print agent.
- The backend runs the built image in production mode: no Uvicorn `--reload` and no
  host source-tree mount. Only uploads and read-only config are mounted.
- `PRODUCTION=true` and `PRODUCT_EDITION=india`: placeholder secrets refuse boot,
  `/docs` and `/openapi.json` are disabled, platform/SaaS routes are absent.
- Only HAProxy publishes ports. PostgreSQL and Redis are not published.
- The server is authoritative. WAN is optional; see section 11 for what is still
  external.

### Networks and volumes (created automatically)

| Name | Type | Purpose |
|------|------|---------|
| `pos2_net` | bridge, name fixed in base Compose | app services |
| `pos-network` | bridge | print agent + HAProxy (printer reachability) |
| `pos_pos_pgdata` | volume | PostgreSQL data (Compose project prefix) |

A fresh machine needs no manual `docker network create` or `docker volume create`.
Do not mark these as `external:` in an overlay.

---

## 2. Prerequisites

- Ubuntu 24.04 LTS, 4+ cores, 8+ GB RAM, 256+ GB SSD.
- Internet access for the install (Docker, git, mkcert, images). Offline install is
  not implemented (see acceptance report).
- Routers/switch: stable LAN, DHCP reservation for the server.
- A hostname used by terminals, default `pos.local`.

The installer installs Docker Engine, Compose v2, `mkcert`, `age`, `curl`, `python3`
when missing. It must run as root.

---

## 3. Fresh installation (the only supported procedure)

```bash
sudo apt update && sudo apt install -y git openssl
git clone https://github.com/yashmagar02/pos.git /opt/pos
cd /opt/pos

# Optional but recommended for production: pin a tag or commit.
# POS_INSTALL_REF=v1.0.0-india sudo -E ./install-local.sh
sudo ./install-local.sh
```

The installer installs Docker Engine, Compose v2, `mkcert`, `age`, `curl`, and
`python3` when missing. `openssl` (used to validate the certificate/key pair and
SANs) is expected to be present; the `apt install` above makes that explicit for
minimal Ubuntu images.

The installer performs, in order:

1. Prerequisite checks and installation.
2. `git fetch`, then checkout of `POS_INSTALL_REF`
   (default `origin/india-pos-development`; **pin a tag/SHA for real installations**).
3. `config.env` creation from `config.env.local.example` with freshly generated
   `SECRET_KEY`, `REFRESH_SECRET_KEY`, and `POSTGRES_PASSWORD` (mode 600).
   It refuses to overwrite an existing `config.env`.
4. TLS certificate for `pos.local`, `*.pos.local`, `haproxy`, the detected LAN IP,
   `127.0.0.1`, `localhost`, written to `certs/pos.local.pem` +
   `certs/pos.local-key.pem`. The installer assembles
   `certs/pos.local-bundle.pem` (certificate + private key) for HAProxy, checks
   that the key matches the certificate and the SAN includes `pos.local` and the
   LAN IP, then runs `haproxy -c` against the generated config before starting.
   The mkcert root CA is copied to `certs/rootCA.pem` for terminal trust.
5. Image build.
6. `db` + `redis` start, wait for PostgreSQL readiness, `python -m app.migrate`.
7. Full stack start and health verification (API, frontend, database). The TLS
   bundle, certificate/key match and HAProxy configuration are validated in step
   4 before startup. `./health-check-local.sh` additionally checks Redis, port
   exposure, the TLS bundle and - once `PRINT_AGENT_TOKEN` is configured - the
   print-agent container, authenticated heartbeat and printer reachability. The
   installer only warns when no print-agent token exists yet.

If any critical verification fails, the installer exits non-zero.

### 3b. Windows server installation (Docker Desktop)

Prerequisites: Windows 10 22H2+ or Windows 11, virtualization enabled in the BIOS,
Docker Desktop with the WSL2 backend and Compose v2.24+, Git, and Python 3
(used only to generate secrets). No Ubuntu machine is needed.

```powershell
git clone https://github.com/yashmagar02/pos.git C:\pos
cd C:\pos
powershell -NoProfile -ExecutionPolicy Bypass -File .\pos-local.ps1 install
```

`pos-local.ps1` drives the same `docker-compose.yml` + `docker-compose.local.yml`
stack and performs the same steps as `install-local.sh`. Because Windows has no
`mkcert`/`openssl`, the local CA and the `pos.local` certificate are generated by
OpenSSL **inside the backend image** (SAN: `pos.local`, `*.pos.local`, `haproxy`,
the detected LAN IP, `127.0.0.1`, `localhost`). Keep `certs\ca-key.pem` private;
distribute only `certs\rootCA.pem`.

| Action | Command |
|--------|---------|
| Start / stop | `.\pos-local.ps1 start` / `.\pos-local.ps1 stop` |
| Status / health | `.\pos-local.ps1 status` / `.\pos-local.ps1 health` |
| Backup | `.\pos-local.ps1 backup` (writes `backups\pos_backup_<timestamp>.sql`) |
| Restore | `.\pos-local.ps1 restore -Backup backups\<file>.sql` |
| Update + rollback | `.\pos-local.ps1 update -Target <tag-or-sha>` |

Windows-specific behaviour:

- **Firewall:** allow inbound TCP 80/443 on the Private profile once, elevated:

  ```powershell
  New-NetFirewallRule -DisplayName "India POS" -Direction Inbound -Protocol TCP -LocalPort 80,443 -Action Allow -Profile Private
  ```

- **`pos.local` name resolution:** Windows cannot be a DNS server by default. Add a
  router DNS record, or a hosts entry on each client. Clients can also use
  `https://<server-LAN-IP>/`; the certificate covers that IP.
- **Docker Desktop must be running.** It is a user application, not a service:
  enable "Start Docker Desktop when you sign in" and automatic login on the
  dedicated POS server, otherwise the POS stays down after a reboot.
- **Do not use `docker compose down -v`** on Windows either; it deletes the
  PostgreSQL volume.
- **File ownership:** Windows bind mounts have no UID/GID; the container user
  `1000:1000` still reads `config.env` and writes `back/uploads` through Docker
  Desktop. `chmod 600` is a no-op; protect `config.env` and `certs\ca-key.pem` with
  NTFS permissions.
- **Docker Desktop licensing** is the customer's responsibility above Docker's free
  tier. A Linux server avoids it.

### Post-install

0. Configure SMTP in `config.env` (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`,
   `SMTP_PASSWORD`, `EMAIL_FROM`) and restart `back` **before** registration.
   Owner signup sends a 6-digit code by email; with SMTP unset the code is not
   delivered and the owner cannot complete login. Use a real mailbox, never an
   `example.com` address.
1. Point `pos.local` at the server LAN IP in the router DNS (or `/etc/hosts` on
   each terminal).
2. Install `certs/rootCA.pem` as a trusted root CA on every terminal (section 5).
3. Open `https://pos.local/register`, create the first owner account, and enter
   the 6-digit code from the signup email.
4. Settings -> Printing -> Create Agent; paste the token into `config.env`
   (`sudoedit config.env`), then `./start-local.sh`.
5. Settings -> Printing -> set printer IPs and run Test Receipt / Test Kitchen.

---

## 4. Configuration (`config.env`)

`config.env` is git-ignored, mounted read-only into the backend and ws-bridge,
and read by Compose via `--env-file`. The backend runs as `DOCKER_UID:DOCKER_GID`
(default 1000:1000), so the installer chowns `config.env` and `back/uploads` to
that ID.

| Variable | Required | Meaning |
|----------|----------|---------|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | yes | Database credentials; Compose passes them to the backend as `DB_*` |
| `SECRET_KEY`, `REFRESH_SECRET_KEY` | yes | JWT signing keys; generated by installer; distinct values |
| `PRODUCTION` | yes | must be `true` for a restaurant install |
| `ENABLE_API_DOCS` | no | must stay `false`; docs are off when production |
| `PRODUCT_EDITION` | yes | `india` |
| `CORS_ORIGINS` | yes | exact origins, default `https://pos.local,https://localhost,https://127.0.0.1` |
| `API_URL`, `WS_URL` | yes | `/api`, `/ws` (relative through HAProxy) |
| `DOCKER_UID`, `DOCKER_GID` | yes | container user ID for file ownership |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | before first owner registration | owner signup 6-digit verification code; use a real mailbox |
| `EMAIL_FROM` | before first owner registration | sender address on a real mailbox |
| `PRINT_AGENT_TOKEN` | after setup | from Settings -> Printing |
| `KITCHEN_PRINTER_HOST`, `RECEIPT_PRINTER_HOST`, `BAR_PRINTER_HOST` | after setup | printer LAN IPs |
| `AGE_PUBLIC_KEY` | yes (before any update/deploy) | age public key for the encrypted backup set; without it backup creation fails closed |

Never put real secrets in documentation, tickets, or commits. `config.env` and
`certs/*` are ignored by git.

---

## 5. TLS and client trust

Files:

- `certs/pos.local.pem` - certificate (public)
- `certs/pos.local-key.pem` - private key, mode 600
- `certs/pos.local-bundle.pem` - certificate + private key, mode 600, read by HAProxy
- `certs/rootCA.pem` - mkcert root CA, public; the only file distributed to terminals

HAProxy reads `/certs/pos.local-bundle.pem` through `ssl crt`. Do not chmod the
key or bundle world-readable to "fix" a permission error; keep them root-only.
The installer validates the bundle and runs `haproxy -c` before services start.

Terminal trust, once per device:

| Platform | Procedure |
|----------|-----------|
| Windows | Install `rootCA.pem` -> Local Machine -> Trusted Root Certification Authorities |
| macOS | Keychain Access -> System -> import `rootCA.pem` -> Always Trust |
| Linux/Chrome | Settings -> Privacy and security -> Manage certificates -> Authorities -> Import |
| Android | Settings -> Security -> Encryption & credentials -> Install a certificate -> CA certificate |
| iOS/iPadOS | AirDrop `rootCA.pem` -> Settings -> General -> VPN & Device Management -> Install -> Certificate Trust Settings -> enable |

Verify from a terminal:

```bash
curl https://pos.local/api/health      # no -k; must return {"status":"ok",...}
```

If the server LAN IP changes, delete `certs/pos.local*.pem` and re-run
`sudo ./install-local.sh`. Client trust for the CA does not change.

---

## 6. Daily operations

```bash
./start-local.sh      # start db/redis, migrate, start stack, verify
./stop-local.sh       # graceful stop; volumes preserved
./health-check-local.sh   # non-zero exit on any critical failure
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml logs -f
```

`stop-local.sh` never removes volumes. `docker compose ... down -v` **deletes the
database volume** (data loss) and is not a restart command.

---

## 7. Updates, backup, and recovery

```bash
./update-local.sh
```

Behaviour:

1. Refuses to run with uncommitted changes.
2. Records the current commit and validates the requested target commit/tag.
3. Creates one canonical encrypted five-artifact backup set under
   `backups/daily/` **before** any migration (payload, payload checksum,
   encrypted config, config checksum, manifest), verifies that exact archive,
   and records its path in the deploy record. Encryption uses the age public key
   from `AGE_PUBLIC_KEY` in `config.env` (the private key stays offsite). There
   is no unencrypted fallback: if no recipient is configured the update aborts
   before checkout.
4. Checks out the target commit, rebuilds images.
5. Starts db/redis, waits for readiness, runs migrations, starts the stack.
6. Verifies `/api/health`; writes `backups/last-deploy.txt`.

Code rollback is attempted for every failure after checkout: image build,
database readiness, migration execution, service startup, and final health
verification. The script returns the **code** to the previous commit and
rebuilds. It does **not** roll back the database: migrations are not assumed
reversible. The recovery output says whether no migration started, a migration
may have been partially applied, or migrations completed, and keeps the backup
path. Never delete volumes to recover.

The failure paths are exercised without Docker by
`bash scripts/tests/test-update-local-guards.sh`.

### Restore drill (manual, required before go-live)

A verified backup is not a restore. Restore the canonical five-artifact set
(payload, payload checksum, encrypted config, config checksum, manifest) with the
isolated drill. It uses a separate PostgreSQL 18 container and disposable volume,
scratch uploads, the commit recorded in the manifest, and compares counts,
sequences, uploads and a closed-day financial total:

```bash
export BACKUP_AGE_IDENTITY_FILE=/path/off/server/age-identity.txt
export DRILL_LOGIN_EMAIL='<owner account with report access>'
export DRILL_LOGIN_PASSWORD='<its password>'
./scripts/backup-restore-drill.sh --root backups --archive latest
```

`scripts/backup-verify.sh --full` proves the archive is intact and the dump is
readable; it is not a restore. Keep the age private key off this server and
outside the repository; `AGE_PUBLIC_KEY` in `config.env` cannot decrypt. The
complete procedure, failure handling and evidence template are in
`docs/architecture/india-pos/M10_RESTORE_RUNBOOK.md`. Do not install or enable
`pos-backup.timer` until M10-01 (RPO) and M10-04 (retention) are approved.

Availability: current RPO is the last manual/update backup. **Point-in-time
recovery (WAL-G/PITR) is not implemented and is not claimed.**

---

## 8. Ports, exposure, and firewall

| Service | Port | Reachable from |
|---------|------|----------------|
| HAProxy | 80 (redirect), 443 | restaurant LAN |
| Frontend nginx | 80 (container only) | `pos2_net` |
| Backend | 8020 (container only) | `pos2_net` |
| WebSocket bridge | 8021 (container only) | `pos2_net` |
| PostgreSQL | 5432 (container only) | `pos2_net` |
| Redis | 6379 (container only) | `pos2_net` |
| Printers | 9100 | print-agent container -> LAN |

Server firewall:

- allow LAN -> 443 and 80
- allow print-agent -> printer 9100 (outbound)
- allow optional outbound 443 for updates/backups
- no inbound Internet -> server

`./health-check-local.sh` fails if PostgreSQL or Redis is published outside Docker.

---

## 9. Print agent

- Runs on `pos-network`, calls `https://haproxy/api` and verifies HAProxy's
  certificate using `certs/rootCA.pem` via `SSL_CERT_FILE`.
- Reaches printers by LAN IP on port 9100; no host networking.
- If the printer is on a different VLAN/subnet, routing/firewall must allow the
  Docker bridge range to reach it.
- Printers per role are configured in `config.env`: `KITCHEN_PRINTER_HOST/PORT`,
  `BAR_PRINTER_HOST/PORT`, `RECEIPT_PRINTER_HOST/PORT`. Paper width and protocol
  are tenant settings (Settings -> Printing).
- Heartbeats report a TCP reachability result per printer (no bytes sent). The
  UI and `./health-check-local.sh` distinguish container running, authenticated
  heartbeat, and printer reachability. TCP reachable does not prove the printer
  can print: paper, cover, or power can still block it.
- Heartbeats also report `raqm_available`, `raster_available`, `font_available`,
  and `devanagari_font_available`. The image build fails if libraqm or the Noto
  Devanagari font is missing, so a broken image never ships silently.
- Dry-run mode writes the exact bytes to `tmp/print-agent/print-agent-last.bin`
  and a readable preview to `tmp/print-agent/print-agent-last.txt`.
- Devanagari (Hindi/Marathi) uses a raster bitmap path (`PRINT_AGENT_RASTER=auto`)
  with Noto Sans Devanagari in the container. If shaping (RAQM) or the Devanagari
  font is missing, the job **fails with an actionable error** instead of printing
  unshaped text. The code path and dry-run output are tested; **physical printer
  output is not tested**. ESC/POS output for Epson TM-T88VII and TM-m30III is
  designed but **not tested on hardware**.

### Delivery semantics and staff recovery

Printing is **at-most-once** by default and never auto-resends:

- An agent claims a job, prints it, then acks `done`. If the ack is lost, the job
  stays `claimed`; it is **not** requeued automatically.
- A `claimed` job older than 5 minutes is listed under **Stale claims** in
  Settings -> Printing. Staff must decide:
  1. Check the printer for the paper ticket.
  2. If it printed, press **Cancel** - the job closes without a reprint.
  3. If it did not print, press **Cancel** then **Retry** on the failed list.
- Cancel-then-retry can print a **duplicate ticket** if the printer already
  received the bytes. That is the deliberate trade-off: a duplicate is safer than
  a silently lost kitchen order, and only staff can trigger it.
- Duplicate completion requests are idempotent: a terminal job (`done` /`failed`
  /`cancelled`) is never changed by a later ack, so a late "failed" cannot
  overwrite a successful print.


---

## 10. Printer and hardware assumptions

See `M7_HARDWARE_AND_NETWORK_REQUIREMENTS.md`. No hardware has been purchased or
tested. UPS/NUT configuration is documented, not configured or validated on a
real UPS.

---

## 11. Known limitations and external dependencies

- **Offline/WAN-down operation:** core billing uses the local server, but no
  WAN-disabled end-to-end test has been run. External calls (SMTP, online payments,
  updates) remain external. Do not claim verified offline capability.
- **Clean Ubuntu 24.04 install:** **blocked** - no genuine Ubuntu 24.04 host or
  VM with systemd and Docker Engine is available; Docker Desktop/WSL2 is not a
  substitute. See `M7B_UBUNTU_ACCEPTANCE_REPORT.md`.
- **Separate LAN client:** **blocked** - no second physical device or trust store
  is available. A request with a `Host` header is not treated as LAN acceptance.
- **PITR / WAL archiving:** not implemented.
- **Razorpay / online payments:** not implemented.
- **GST production activation:** blocked pending CA answers; nothing in this
  deployment activates GST.
- **Marketing/SaaS surfaces:** absent by design in the India edition.

---

## 12. Troubleshooting quick checks

```bash
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml ps
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml logs --tail=100 back
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml logs --tail=100 haproxy
```

| Symptom | Check |
|---------|-------|
| 502/503 from HAProxy | backend health: `logs haproxy`, `ps`; migrations completed? |
| TLS error in browser | `certs/rootCA.pem` installed on the client; SAN contains the host used |
| `PRODUCTION refuses placeholder secrets` | regenerate `config.env` with the installer |
| Print agent offline | token in `config.env`; `logs print-agent`; printer IP reachable from container |
| Login works, API 500 | `logs back`; DB credentials match `POSTGRES_*` |
