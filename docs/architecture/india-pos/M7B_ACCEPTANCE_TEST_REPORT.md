# M7b - Acceptance Test Report

**Result:** Implementation complete; **runtime acceptance NOT executed**. Nothing
in this report is a claim of clean-install, LAN-client, offline, or hardware
verification.

## Test environment (actual)

| Item | Value |
|------|-------|
| Host | Windows 11 development machine |
| Docker CLI / Compose | 29.6.2 / v5.3.1 |
| Docker daemon | unavailable (`dockerDesktopLinuxEngine` pipe not found) |
| Ubuntu 24.04 target | not provisioned |
| Second LAN client | not available |
| Printers / UPS | not available |
| CI pipeline for local deployment | none (no workflow covers it) |

Only static and host-level checks could run. A successful `docker compose config`
is explicitly **not** acceptance.

## Part C - fresh installation on clean Ubuntu 24.04

| Check | Label | Notes |
|-------|-------|-------|
| Docker/prerequisite installation | **Not tested** | Script reviewed; no Ubuntu host |
| Configuration generation | **Simulated** | Unit test passed on dev host; see evidence |
| TLS certificate generation (mkcert, SAN, filenames, modes) | **Not tested** | mkcert not installed on this host |
| Docker networks and volumes created automatically | **Simulated** | Compose config shows `pos2_net` and `pos_pos_pgdata` owned by Compose, no `external:` |
| Full service startup | **Not tested** | daemon unavailable |
| Database initialization and migrations | **Not tested** | daemon unavailable |
| Login and first-owner registration | **Not tested** | no running stack |
| API and frontend availability | **Not tested** | no running stack |
| WebSocket connectivity | **Not tested** | no running stack |
| Print-agent connectivity | **Not tested** | no running stack/printer |
| Restart persistence | **Not tested** | daemon unavailable |

### Evidence that did run

```text
$ docker compose --env-file tmp/m7b-config.env \
    -f docker-compose.yml -f docker-compose.local.yml config
CONFIG_OK   (exit 0)

$ python -m pytest back/tests/test_local_config_generation.py -q
2 passed in 0.38s

$ bash -n install-local.sh start-local.sh stop-local.sh update-local.sh health-check-local.sh
OK (all five)

Generated config check:
  placeholder_free = True
  distinct         = True
  SECRET_KEY length 64, REFRESH_SECRET_KEY length 64, POSTGRES_PASSWORD length 43
```

The generated secrets were written to `tmp/` only (git-ignored) and are not in
this report.

## Part C.1 - M7b.1 corrections (software verified)

| Check | Label | Evidence |
|-------|-------|----------|
| HAProxy TLS bundle assembled and validated | **Designed only** (logic) / **Not tested** (runtime) | `install-local.sh` checks cert/key match, expiry, SANs and runs `haproxy -c`; no host |
| HAProxy reads single PEM bundle | **Simulated** | `haproxy.local.cfg` uses `ssl crt /certs/pos.local-bundle.pem`; `docker compose config` OK |
| Backend runs production command (no `--reload`) | **Simulated** | Compose config shows `uvicorn app.main:app --host 0.0.0.0 --port 8020` |
| Backend source-tree mount removed | **Simulated** | Compose config shows only uploads + read-only `config.env`/`CHANGELOG.md` |
| Update rollback for build/db/migration/startup/health | **Verified in clean local environment** | `bash scripts/tests/test-update-local-guards.sh` all cases pass with fake git/docker/curl |
| Recovery message distinguishes migration state | **Verified in clean local environment** | guards assert "No migration was started" / "MAY have been" / "migrations COMPLETED" |
| Split print health (container / heartbeat / printers) | **Simulated** | `health-check-local.sh` logic; no running stack |
| Printer reachability in heartbeat | **Verified in clean local environment** | agent unit test + backend test (backend test needs PostgreSQL: **Not tested** here) |

## Part D - LAN acceptance from a separate client

| Check | Label |
|-------|-------|
| Server reachable over the LAN | **Not tested** |
| Client opens `https://pos.local` | **Not tested** |
| Client trusts the certificate without `-k`/bypass | **Not tested** |
| Login from the client | **Not tested** |
| Create and settle a cash order | **Not tested** |
| WebSocket update reaches connected terminals | **Not tested** |
| Core operations continue with WAN/Internet disabled | **Not tested** |
| Data survives container and server restart | **Not tested** |

None of these were simulated with a second client either. No claim of offline
capability is made.

## Part E - security and recovery

| Check | Label | Evidence / status |
|-------|-------|-------------------|
| PostgreSQL not publicly exposed | **Simulated** | `ports: !reset []`; compose config has no `published` for db |
| Redis not publicly exposed | **Simulated** | same |
| Only HAProxy ports exposed to LAN | **Simulated** | compose config publishes only 80 and 443 on haproxy |
| Secrets not committed / not logged | **Simulated** | `config.env` and `certs/*` git-ignored; generator prints key names only; `backups/` ignored |
| Config/TLS key permissions restrictive | **Designed only** | installer enforces 600 on config, 600 on key, 644 on cert/CA; not verified on ext4 |
| Data volumes survive stop/start and updates | **Designed only** | no `-v` in any lifecycle script; not executed |
| Encrypted backup can be restored | **Not tested** | restore procedure documented; no drill run |
| Decryption key kept offsite | **Designed only** | template and runbook require an offsite age key; not operational |
| PITR capability | **Not implemented** | current RPO is the last dump; no WAL archiving |

## Why acceptance did not run

The development host has no reachable Docker engine and no second device. The
milestone boundaries also forbid deploying to a restaurant or purchasing
hardware. Running the tests anyway (for example against a simulated local stack on
the dev machine) would not satisfy the "clean Ubuntu 24.04" or "separate LAN
client" criteria, so no result is recorded as verified.

## Required next steps to close M7b acceptance

1. Provision a clean Ubuntu 24.04 machine or VM on a lab LAN.
2. Run `sudo POS_INSTALL_REF=<tested commit> ./install-local.sh` and record the
   full output plus `docker compose ps`.
3. From a second device, install `certs/rootCA.pem`, open `https://pos.local`,
   log in, create and settle a cash order, and confirm a WebSocket update on a
   second terminal.
4. Disable the WAN uplink and repeat cash order + settlement + print queue.
5. Reboot the server and the client; confirm data and login persist.
6. Run a backup -> restore drill on a copy and record commands and row counts.
7. Attach the actual outputs to this report and replace labels accordingly.

---

# M8a.1 runtime addendum (partial M7b re-check)

Environment: Windows 11 development host, Docker Engine 29.6.2, Docker Compose
v5.3.1, `postgres:18-alpine3.23`, `pos-back` image built from `back/Dockerfile`,
print-agent image built from `scripts/print-agent/Dockerfile`. This is **not** the
clean Ubuntu 24.04 target host, so no M7b acceptance item is marked verified.

| Item | Label | Evidence |
|------|-------|----------|
| Docker engine reachable | **Verified locally** | `docker info` -> ServerVersion 29.6.2 |
| Database bootstrap on a virgin volume | **Verified locally** | `python -m app.migrate` applied every migration, ending at `20261209120000` |
| Migration idempotency | **Verified locally** | second run -> "Database is up to date (version 20261209120000)" |
| Backend image build | **Verified locally** | `docker compose build back` succeeded |
| Backend tests against PostgreSQL | **Verified locally** | print tests 23 OK (1 skipped); see M8A report |
| Print-agent image build (Pillow + fonts + RAQM) | **Verified locally** | RAQM True, Noto Devanagari present; Hindi/Marathi raster renders |
| Angular production-ish build | **Verified locally** | `ng build --configuration development` succeeded |
| HAProxy certificate load and real TLS handshake | **Not run** | requires the target host install with generated certs |
| Production backend without `--reload` or source bind mount | **Not run** | only the dev overlay was used here |
| Owner registration, login, main POS routes on installed host | **Not run** | no installed host |
| Agent authenticated heartbeat + reachability on LAN | **Partially verified** | heartbeat + reachability covered by backend tests; no real LAN printer |
| Test print / dry-run output inspection | **Not run** | no agent container running against a printer |
| Second LAN client access | **Not run** | no second device in this environment |
| WAN down, LAN billing/kitchen/printing continue | **Not run** | no target LAN |
| Backup + restore drill | **Not run** | no target host |
| Update success and injected failures | **Not run** | no target host |

These gaps are unchanged from the main report above and remain the blockers for
marking M7b accepted.
