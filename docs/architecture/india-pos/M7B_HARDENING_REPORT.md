# M7b - Local Deployment Hardening Report

**Branch:** `india-pos-development`
**Baseline:** M7a `5a37fc48c`
**Scope:** correct M7a defects, safe update/rollback, environment and network
correctness. Acceptance testing is reported separately in
`M7B_ACCEPTANCE_TEST_REPORT.md` (audit) and `M7B_UBUNTU_ACCEPTANCE_REPORT.md`
(current matrix, Ubuntu runbook, blockers).

## Environment used for this work

| Item | Value |
|------|-------|
| Development host | Windows 11, Git Bash available |
| Docker CLI / Compose | Docker 29.6.2 / Compose v5.3.1 |
| Docker daemon | **Not running** (Docker Desktop engine unavailable) |
| Target host | Ubuntu 24.04, not provisioned for this milestone |
| Second LAN client | Not available |
| Printer hardware | Not available |

Because the daemon and a target Linux host were unavailable, most runtime items
below are **Simulated** (static Compose parsing, shell syntax checks, unit tests,
code review) - not clean-environment or LAN verification.

## Part A - corrections

| # | Problem found | Correction | Evidence label |
|---|---------------|------------|----------------|
| 1 | Installer pinned `912b3df39`, older than M7a | Replaced with `POS_INSTALL_REF` (default `origin/india-pos-development`, any tag/SHA accepted); validates the ref after `git fetch`; warns when installing a moving ref | Simulated |
| 2 | Installer and runbook described different procedures | One fresh-install procedure in `LOCAL_DEPLOYMENT.md`, matching `install-local.sh` step by step | Designed only |
| 3 | Local example carried dev-only comments and values | `config.env.local.example` is now restaurant-only and is never used by the dev overlay (`docker-compose.dev.yml` unchanged) | Simulated |
| 4 | Local overlay forced `PRODUCTION=false` in `back` | `back` and `ws-bridge` now both use `PRODUCTION=true`; compose config output confirms it | Simulated |
| 5 | Installer generated `DB_PASSWORD`, which Compose never consumed | Phase A: template and installer now generate three independent secrets: `SECRET_KEY`, `REFRESH_SECRET_KEY`, `POSTGRES_PASSWORD`. Compose maps `POSTGRES_*` to `DB_*` for the backend | Simulated + unit test |
| 6 | Public API docs could stay reachable | `ENABLE_API_DOCS=false` set in the overlay; existing settings gate returns no `/docs`, `/redoc`, `/openapi.json` when `PRODUCTION=true` | Simulated (unit test needs backend image - see acceptance report) |
| 7 | Env var audit | Removed unconsumed `DEFAULT_CURRENCY/TIMEZONE/LANGUAGE` (tenant data, not env). Verified every remaining key is read by Compose, the backend settings, the frontend entrypoint, or the print agent | Simulated |
| 8 | Overlay declared `pos2_net` and `pos_pgdata` as `external`, requiring undocumented manual creation | Base Compose owns both; overlay no longer re-declares them. `pos-network` is created by Compose. Fresh machine needs no manual network/volume commands | Simulated (compose config) |
| 9 | Print agent could not build: `scripts/print-agent/Dockerfile` did not exist | Added a stdlib-only Dockerfile. Agent now calls `https://haproxy/api`, verifies TLS with `certs/rootCA.pem` via `SSL_CERT_FILE`, and the certificate SAN includes `haproxy` | Simulated |
| 10 | TLS was never used: overlay mounted the plain HTTP `haproxy.cfg` | Added `haproxy/haproxy.local.cfg` (443 TLS, 80->443 redirect, `/api`, `/ws`, `/`), mounted `certs/pos.local.pem`; mkcert now uses explicit `-cert-file`/`-key-file` and fixed SAN; key mode 600, cert/CA 644 | Designed only |
| 11 | Health check printed failures but exited 0 | `health-check-local.sh` accumulates failures and exits 1; adds port-exposure assertions and TLS verification | Simulated (syntax + review) |
| 12 | Runbook inaccuracies (pinned commit, cert filenames, backup/rollback claims, ports) | `LOCAL_DEPLOYMENT.md` rewritten against the actual scripts | Designed only |

### Additional defects fixed during the audit

- Scripts were committed mode `100644`; `./install-local.sh` would have been
  permission-denied. All five lifecycle scripts are now `100755`.
- `install-local.sh` exported Docker group membership only in the original
  branch; it now adds the invoking user (`SUDO_USER`) to the `docker` group.
- `config.env` is mode 600 but the backend runs as UID 1000; the installer now
  chowns `config.env` and `back/uploads` to `DOCKER_UID:DOCKER_GID`.
- Print agent previously used plain HTTP to HAProxy, which the new TLS frontend
  redirects; a 301 would have turned POSTs into GETs. It now uses HTTPS with a
  trusted CA.
- The local overlay published PostgreSQL and Redis on loopback. They are now not
  published at all (`!reset []`), so LAN exposure is HAProxy only.

## Part B - update and rollback

`update-local.sh` now:

1. Refuses to run with a dirty working tree.
2. Records the current commit and resolves/validates the target commit.
3. Takes a `pg_dump` backup before any migration. Encrypted with `age` when
   `AGE_PUBLIC_KEY` is present; otherwise unencrypted with mode 600 and a loud
   warning. **Any backup failure aborts the update.**
4. Checks out the target, rebuilds, starts db/redis, waits for readiness, runs
   migrations as a one-off container, then starts the stack.
5. Verifies `/api/health` with retries and writes `backups/last-deploy.txt`.
6. On failure, returns **code** to the previous commit, rebuilds, and prints the
   manual database restore procedure.

Database rollback is explicitly **not automatic**: migrations are not assumed
reversible, and the script never restores data over a running database. It never
removes volumes.

Evidence: shell syntax OK; script logic reviewed; not executed (no daemon/host).
Label: **Designed only**.

## Files changed

- `install-local.sh`, `start-local.sh`, `stop-local.sh`, `update-local.sh`,
  `health-check-local.sh`
- `docker-compose.local.yml`
- `config.env.local.example`
- `haproxy/haproxy.local.cfg` (new)
- `scripts/print-agent/Dockerfile` (new)
- `back/scripts/generate_local_config.py` (new)
- `back/tests/test_local_config_generation.py` (new)
- `LOCAL_DEPLOYMENT.md`
- `docs/architecture/india-pos/PENDING_DECISIONS.md` (new)
- roadmap / requirements traceability

## Residual risks

- HAProxy bundle permissions and the official `haproxy:2.8-alpine` entrypoint are
  exercised by `haproxy -c` at install time, but a full TLS handshake has not been
  run on a clean host.
- `!reset`/`!override` port overrides require Compose v2.24+; documented.
- Certificate regeneration is manual when the server LAN IP changes.
- No WAN-disabled or separate-client test was run.
- Backup restore is documented but not drilled.

## M7b.1 corrections (follow-up)

1. **HAProxy TLS bundle.** `install-local.sh` keeps the certificate and key
   separate, assembles `certs/pos.local-bundle.pem` (certificate + key, mode 600)
   for `ssl crt`, validates the key/certificate match, expiry and SANs, and runs
   `haproxy -c` in the configured image before building or starting the stack.
   `certs/rootCA.pem` remains the only file copied to terminals.
2. **Production backend.** `docker-compose.local.yml` overrides the backend
   command (no `--reload`) and replaces the source-tree mount with uploads plus
   read-only `config.env`/`CHANGELOG.md`. The base development profile is
   unchanged; migrations still run through a one-off backend container.
3. **Update failure handling.** `update-local.sh` rolls code back for build,
   database-readiness, migration, startup and health failures. Recovery output
   distinguishes "no migration started", "migration may be partially applied" and
   "migrations completed"; the backup is preserved and database rollback is never
   claimed. Failure paths are covered by
   `scripts/tests/test-update-local-guards.sh` (fake git/docker/curl).
4. **Print health.** Heartbeats now include a TCP reachability result per printer.
   `health-check-local.sh` reports container running, authenticated heartbeat and
   printer reachability separately; the UI shows unreachable printers.

Evidence: `bash -n` clean; Compose config parse clean; HAProxy/backend changes
inspected; update guards pass with fake commands. Runtime install and physical TLS
handshake: **Not tested** (no Docker daemon, no clean host).

