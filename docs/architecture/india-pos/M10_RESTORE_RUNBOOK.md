# M10 Restore Runbook

How to prove that a POS backup can actually be restored, and what to do when it
cannot. The drill itself is `scripts/backup-restore-drill.sh`; the measured
result of the first execution is in `M10_DRILL_REPORT.md`.

**A backup that has not been restored is a hypothesis.** This runbook is the
procedure that turns it into evidence. It does not replace the clean-host drill
(M10.4b) and it does not authorise production deployment.

---

## 1. What the drill proves (and what it does not)

Proved by one successful run:

1. normal and `--full` verification of the chosen archive,
2. decryption with the operator key and payload hash match,
3. restore of the `pg_dump -Fc` payload into a **separate** PostgreSQL 18
   instance with `--exit-on-error --single-transaction`,
4. restored schema version equal to the manifest,
5. count reconciliation for the same ten tables the manifest uses,
6. sequence integrity (no id reuse),
7. uploads restored with matching file count and byte size, three files fetched
   back over HTTP,
8. runtime config decryption and sanitisation, with outbound integrations
   disabled,
9. backend start on the restored database and uploads (`/health`, `/health/db`,
   public menu, authenticated report),
10. financial comparison of a closed day: payment ledger vs the application's own
    `/reports/sales` payment totals,
11. measured timings and (on Linux) file-mode evidence,
12. cleanup of every scratch resource, source archive untouched.

Not proved by this drill:

* recovery on a machine with no prior checkout, Docker images or config (M10.4b),
* a comparison against a stored day-close record (the product has no day-close
  table; the app report is the authoritative aggregate),
* permission behaviour when the drill is executed on Windows (see §6),
* the production RTO promise - measured time is reported, never promised.

---

## 2. Safety boundary

The drill creates and removes its own:

| Resource | Name | Notes |
|----------|------|-------|
| Docker network | `pos-drill-net-<utc>-<pid>` | separated from `pos2_net` |
| PostgreSQL container | `pos-drill-postgres-<utc>-<pid>` | `postgres:18-alpine3.23`, **no host port** |
| PostgreSQL volume | `pos-drill-pgdata-<utc>-<pid>` | never `pos_pgdata` |
| Backend container | `pos-drill-back-<utc>-<pid>` | binds `127.0.0.1:<random>` only |
| Work dir | `mktemp -d` `0700` | plaintext payload/config, deleted on exit |

It never runs the demo reset, never touches `pos-postgres` data, never publishes
a database port, and never writes to the source archive (it re-checks the archive
SHA-256 before and after).

The backup under test must come from a development or other disposable
environment. Never run the drill against a customer's production archive.

---

## 3. Prerequisites

On the host that runs the drill:

* `bash`, `docker` (with the images `postgres:18-alpine3.23` and `pos-back:latest`
  available), `tar`, `sha256sum`, `curl`, `python3` (or `python`),
* the repository checkout **containing the commit recorded in the backup
  manifest** (the drill creates a detached worktree at that commit and builds the
  backend from it; if the commit is unavailable the drill fails rather than
  testing the current checkout),
* the backup root with the five published files of one run,
* the **operator private key**: an age identity (`BACKUP_AGE_IDENTITY_FILE`,
  default `$HOME/.pos-backup/age-identity.txt`) or the GnuPG secret key in an
  ambient/extra keyring (`GNUPGHOME`).

The private key must not be on the server that creates backups and must not live
inside the repository. The drill refuses key material found under the repo root.

---

## 4. Run the drill

```bash
# Linux host, newest archive under ./backups
export BACKUP_AGE_IDENTITY_FILE=/path/off/server/age-identity.txt   # age archives
# or, for GnuPG archives:
export GNUPGHOME=/path/off/server/gnupg

./scripts/backup-restore-drill.sh --root backups --archive latest
```

Windows/Git Bash (development only; permissions are not proven there):

```bash
& 'C:\Program Files\Git\bin\bash.exe' -l
export GNUPGHOME=/c/Users/<you>/AppData/Local/Temp/opencode/drill-gnupg
export DRILL_LOGIN_EMAIL='<owner account with REPORT_READ>'
export DRILL_LOGIN_PASSWORD='<its password>'
./scripts/backup-restore-drill.sh --root backups --archive <archive-file-name>
```

Options: `--root DIR` (backup root), `--archive NAME|latest` (a bare filename, a
path, or `latest`), `--help`. A positional archive name is also accepted.

Environment: `BACKUP_ROOT`, `DRILL_POSTGRES_IMAGE`, `DRILL_BACK_IMAGE`,
`DRILL_LOGIN_EMAIL`, `DRILL_LOGIN_PASSWORD`, plus the key variables above.

Exit code is `0` only when every required stage passed. Any failure exits
non-zero, prints the failed stage, and removes the scratch resources.

The final timing block lists `preflight`, `source-build`, `provisioning`,
`decrypt`, `db-restore`, `uploads`, `config`, `startup`, `other` and `total`, with
a reconciliation line. `source-build` includes building the backend image from the
recorded commit. The original 2026-12-11 run used the current `back/` checkout and
its totals did not reconcile; see `M10_DRILL_REPORT.md` §13 for the dated
correction.

### What each stage does

| Stage | Action | Fails closed when |
|-------|--------|-------------------|
| A | resolve archive, normal verification, full verification, record metadata, key custody, permission check on Linux | archive/sidecar/config missing, checksum mismatch, wrong key, key inside repo, wrong modes on Linux |
| B | create network/volume/container, decrypt payload, `pg_restore` into the scratch DB, compare schema version | container unhealthy, decryption or hash mismatch, any `pg_restore` error, schema mismatch |
| C | compare uploads count/bytes, check referenced files, pick three files for an HTTP check | count/byte mismatch, a referenced file missing from the restore |
| D | decrypt config, confirm `config.env`, scan for plaintext config in the backup root, write sanitised config, neutralise outbound integrations in the scratch DB | config hash/contents wrong, plaintext config leaked into the backup root |
| E | manifest counts via `scripts/backup-manifest-counts.sql`, sequence checks | any count mismatch, any sequence that would reuse an id |
| G | start backend on the restored DB + uploads, `/health`, `/health/db`, public menu, three uploads over HTTP | backend unhealthy, DB health failed, schema changed by startup, empty menu, byte mismatch |
| F | newest closed day with payments: ledger sum vs `/reports/sales` `by_payment_method_daily` | login/report failed, totals differ |

---

## 5. Reading the output

A successful run ends with a block like:

```
=== drill evidence ===
archive:            pos-backup-<host>-<utc>.tar.enc
archive sha256:     <sha256> (unchanged after drill)
created_at/commit:  <utc> / <commit>
schema_version:     <version> (unchanged after startup)
uploads:            <n> files / <bytes> bytes; referenced-present=<n> referenced-missing=0
financial:          PASS (<day>, ledger = /reports/sales)
timings:            preflight ... | decrypt ... | db-restore ... | uploads ... | config ... | startup ... | total ...
DRILL PASSED (with the limitations printed above)
```

Record from that block: archive name/size/SHA-256, timestamps, commit, schema
version, counts table, sequence table, upload checks, financial result, and each
timing. Copy them into a drill record (template in §8) - do not retype numbers.

Limitations are printed, not hidden. The development dataset has no row that
references an uploaded file, so the "three referenced files" criterion reports
`referenced-present=0`; the three-file HTTP check still proves the restored
uploads are served. A real restaurant dataset with product logos or tenant
headers satisfies the stronger check.

---

## 6. Linux permission evidence

File modes cannot be demonstrated on Windows/NTFS: the drill prints
`NOT Linux ... file-mode acceptance is not demonstrated by this run` and does not
claim otherwise.

On Linux the drill checks and fails on: backup root and tier directories `2750`
(operator-owned, setgid, backend group read-only), every archive, sidecar and
config artifact `0640`, scratch work dir `0700`.

To produce permission evidence where the drill host is not Linux, run the real
creation path inside a Linux container on a Docker volume. Stub `docker` and
`gpg` (same idea as the stubs in `back/tests/test_backup_scripts.py`) so no
database or key is touched - this is permission evidence, not restore evidence:

```bash
# stub dir: ./bin/docker (pg_dump/psql/tar answers), ./bin/gpg (copy src to --output)
docker volume create pos-linuxpermissions
docker run --rm -v "$PWD":/repo:ro -v "$PWD/bin":/stubs/bin:ro \
  -v pos-linuxpermissions:/backups \
  -e PATH=/stubs/bin:/usr/local/bin:/usr/bin:/bin \
  -e BACKUP_ROOT=/backups -e BACKUP_CONFIG_FILE=/repo/config.env \
  -e BACKUP_ENCRYPTION=gpg -e BACKUP_GPG_RECIPIENT=drill@pos.local \
  --entrypoint bash pos-back:latest \
  -c 'bash /repo/scripts/backup-create.sh && stat -c "%a %U:%G %n" /backups /backups/daily /backups/daily/*'
docker run --rm -u 65534:65534 -v pos-linuxpermissions:/backups \
  --entrypoint bash pos-back:latest -c 'cat /backups/daily/*.config.enc'
docker volume rm pos-linuxpermissions
```

Expected: root and `daily/` `2750`, all five artifacts `0640`, and the uid-65534
read attempt denied. The measured result is in `M10_DRILL_REPORT.md` §6.

Operator key: keep it outside the repository and off the backup server; losing it
means every archive is unreadable. Record who holds it (M10-03).

---

## 7. Failure handling

* The run stops at the failing stage and exits non-zero; the message names the
  stage and the failing check.
* Recent backend/postgres log lines are printed (secret-ish tokens masked) before
  cleanup, so the operator gets diagnostics without plaintext secrets.
* Scratch containers, network, volume and the plaintext work dir are removed on
  success and on failure. The source archive is never modified.
* A failed drill is a **finding**, not a retry-until-green event: investigate,
  fix, then re-run against the same archive. If the archive is corrupt, create a
  new backup and report the corruption separately.
* Do not mark a backup "restore-verified" because a later drill passed; the
  report names the exact archive SHA-256 that was proved.

---

## 8. Drill record template

```
Date / host / operator:
Archive:            <name>  <bytes> bytes  sha256 <hash>
Created at / commit / schema:
Verification:       normal PASS, full PASS
Database restore:   pg_restore exit 0, errors 0, schema <version>
Counts:             <table>=<manifest>/<restored> (all match)
Sequences:          <n> checked, 0 invalid
Uploads:            <n> files / <bytes> bytes; referenced-present=...; HTTP 200 x3
Config:             config.env present, plaintext not in backup root, integrations disabled
Startup:            /health 200, /health/db 200, schema unchanged
Financial:          <day> ledger=<n> cents, /reports/sales=<n> cents -> PASS/PENDING (reason)
Permissions:        Linux: root 2750, artifacts 0640 (stat attached) / not demonstrated (Windows)
Timings:            preflight / decrypt / db-restore / uploads / config / startup / total
Cleanup:            containers, network, volume, plaintext removed; source sha unchanged
Limitations / risks:
Signed by:          ______________________  (M10-05)
```

---

## 9. After the drill

Local restore proof is **not** production readiness. Still required:

1. M10.2 - disk-space preflight, backup schedule/timer installation, weekly and
   monthly retention promotion with verification.
2. M10.3 - customer-owned offsite destination, WAN-return upload queue and
   backlog-age warnings.
3. M10.4b - the same drill on a clean host (fresh checkout, images, config,
   login) with a measured RTO.

Production deployment stays blocked until the restore drill, the clean-host
recovery and the automated regression gates are demonstrated.
