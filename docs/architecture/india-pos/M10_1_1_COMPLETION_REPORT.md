# M10.1.1 - Backup Correctness, Visibility and Destructive-Operation Safety

**Status:** delivered on `india-pos-development`, awaiting review.
**Scope:** the correctness/safety patch requested before M10.2. No offsite queue,
no WAN-return upload, no weekly/monthly promotion, no backlog UI.
**Related:** `M10_BACKUP_DR.md` (plan and implemented format),
`IMPLEMENTATION_ROADMAP.md` § M10, `PENDING_DECISIONS.md` M10-01..05.

---

## 1. Problems found in M10.1 and what changed

| # | M10.1 problem | M10.1.1 fix |
|---|---------------|-------------|
| 1 | `_local_backup_status()` defaulted to `/var/lib/pos/backups`; Compose mounted nothing, so the API could never see a backup | `./backups:/backups:ro` on the `back` service, `BACKUP_ROOT=/backups`, host dir created `0700` by `install-local.sh` and `scripts/deploy-amvara9.sh`, documented in `M10_BACKUP_DR.md` § 5.1 |
| 2 | Status hashed the whole archive with `Path.read_bytes()` | 1 MiB streaming hash, memoised per archive+sidecar size/mtime |
| 3 | Counts filtered `orderitem` by `tenant_id` (no such column), read a non-existent `order_audit`, and turned SQL errors into `0` | One full-database counts query in `scripts/backup-manifest-counts.sql` over the real tables (`order`, `orderitem`, `order_payment`, `product`, `user`, `reservation`, `waiting_list_entry`, `print_job`, `order_change_event`, `tenant_activity_event`); `psql -v ON_ERROR_STOP=1`, non-empty and parseable JSON required, any failure aborts |
| 4 | Runtime config was not backed up | `config.env` tarred and **encrypted separately** as `<base>.config.enc`; the plaintext is deleted before publication |
| 5 | Automatic OpenSSL fallback; could publish unencrypted | age or GnuPG only. No OpenSSL code path at all. Missing tool/recipient fails before any work is published |
| 6 | Encrypted-archive hash written into the internal manifest after tar creation, so `--full` could never match | Internal `MANIFEST.json` holds no archive hash. External sidecar holds `payload`/`config` `{file,sha256,plain_sha256,byte_size,encryption}`; the verifier compares each hash with the right artifact and the decrypted tar against `plain_sha256` |
| 7 | Verifier depended on the caller's cwd, always looked in `daily/`, hardcoded `pos-postgres`, and called `--full` a restore | Checksums computed from the archive's own directory; sidecars resolved next to the archive; `--root`/absolute/bare-name/`latest` supported; `POSTGRES_CONTAINER` honoured; checksum verified before decryption; help/output say "full integrity, not a restore" |
| 8 | Capability could claim `available` from a directory | 4 states from the real archive: `available` (sidecar + hash match, ≤ 48 h), `stale` (> 48 h), `unconfigured` (no dir/archives), `failed` (missing/invalid sidecar, hash mismatch) |
| 9 | Demo reset wiped tenant-1 data with no backup | Guard: create → read the exact archive path from that run's `--result-file` → verify that archive → only then reset. `set -euo pipefail`, no bypass flag |
| 10 | Placeholder tests (`pass`, re-implemented logic) | 11 real-function status tests and 18 real-bash script tests (see § 4) |
| 11 | Pruning could delete a good archive or trust cwd-relative checksums | mtime-ordered candidates, per-file SHA-256 verified before eligibility, newest verified always kept, unverified never deleted, failed run never reaches pruning, atomic `mkdir` lock, staging + sidecar published last |

---

## 2. Implemented behaviour

### 2.1 One backup run

`scripts/backup-create.sh [--result-file PATH] [--keep N]`

1. Resolve encryption **first**: `BACKUP_ENCRYPTION=auto|age|gpg`; recipient from
   `BACKUP_AGE_RECIPIENT_FILE` or `BACKUP_GPG_RECIPIENT`. Fail if unavailable.
2. Take the atomic lock `<backup_root>/.lock`; stage under `<backup_root>/.staging-*`
   with `umask 077`; `trap` removes stage + lock on any exit.
3. `docker exec <POSTGRES_CONTAINER> pg_dump -Fc` → `pg_restore --list` check.
4. `docker exec <BACK_CONTAINER> tar -C /app -cf - uploads` → file/byte counts.
5. Counts via `backup-manifest-counts.sql`; schema version via
   `SELECT COALESCE(MAX(version),0) FROM schema_version`. Both abort on error.
6. Write internal `MANIFEST.json` (`backup_version: 2`), validate it.
7. Tar the payload, record `plain_sha256`, encrypt, delete the plaintext tar,
   record the encrypted `sha256`.
8. Copy `config.env` to the stage, tar, encrypt, delete plaintext, record hashes.
9. Write the external sidecar; validate it.
10. Publish payload, payload checksum, config, config checksum, then the sidecar
    last, with atomic `mv`. `--result-file` records this run's exact paths.
11. Prune the daily tier.

### 2.2 Verification

`scripts/backup-verify.sh [--full] [--root DIR] [<archive>|latest]`

* Always: sidecar exists and validates; `payload.file` names this archive;
  `.sha256` == actual encrypted hash; `payload.sha256` == actual; config artifact
  hash == sidecar.
* `--full` (needs the private key): decrypt payload, match
  `payload.plain_sha256`, `tar -tf`, internal manifest validates and equals the
  sidecar, `pg_restore --list` accepts the dump; decrypt config, match
  `config.plain_sha256`, `tar -tf`.
* Output ends with `VERIFICATION PASSED (full integrity; not a restore)`.

### 2.3 Capability

`GET /system/capabilities` → `integrations.local_backup` in
`available|stale|unconfigured|failed`. The 30 s endpoint cache is unchanged; the
hash is additionally memoised per archive+sidecar size/mtime.

### 2.4 Destructive reset

`scripts/reset-demo-data-on-server.sh` creates a backup, reads the exact archive
from the result file, verifies it (normal mode by default, `BACKUP_GUARD_FULL=1`
to require decryption), then runs the reset. Any failure exits non-zero before
the reset. No bypass.

### 2.5 Retention

Daily only, 14 by default (`BACKUP_RETENTION_DAILY`). Candidates are ordered by
mtime, each is SHA-256 verified, the newest verified archive and every unverified
archive are never deleted, and pruning only runs after a successful publication.
Weekly/monthly promotion remains M10.2.

---

## 3. Files changed

| File | Change |
|------|--------|
| `scripts/backup-create.sh` | rewritten for M10.1.1 |
| `scripts/backup-verify.sh` | rewritten for M10.1.1 |
| `scripts/backup-manifest.py` | new: `field`, `validate`, `sidecar`, `compare`, `pair` (stdlib only) |
| `scripts/backup-manifest-counts.sql` | new: single source of truth for manifest counts |
| `scripts/reset-demo-data-on-server.sh` | fail-closed backup guard |
| `back/app/main.py` | streaming, memoised `_local_backup_status()` + classifier |
| `back/tests/test_backup_status.py` | rewritten: real function, real files |
| `back/tests/test_backup_scripts.py` | new: real scripts with stubbed `docker`/`age` |
| `docker-compose.yml` | `BACKUP_ROOT=/backups` + `./backups:/backups:ro` |
| `docker-compose.dev.yml` | `back` gets `.:/repo:ro` so backend tests can run `scripts/` |
| `install-local.sh` | create `backups/` `0700` |
| `scripts/deploy-amvara9.sh` | create `backups/` `0700` |
| `docs/architecture/india-pos/M10_BACKUP_DR.md` | implemented format, paths, semantics, status |
| `docs/architecture/india-pos/IMPLEMENTATION_ROADMAP.md` | M10 state |
| `docs/architecture/india-pos/PENDING_DECISIONS.md` | M10 status notes |
| `docs/0001-ci-cd-amvara9.md` | reset guard note |

No migration, no dependency added, no secrets in the repo.

---

## 4. Test evidence

Environment: local Compose stack (`pos-back`, `pos-postgres` PostgreSQL 18,
`pos-front`, HAProxy `http://127.0.0.1:4202`). Shell tests run in `pos-back`
(Linux, bash/tar/sha256sum/python3; `docker` and `age` stubbed on `PATH`, so no
database and no destructive command is touched).

### 4.1 Unit / function tests (executed)

| Suite | Result |
|-------|--------|
| `tests/test_backup_status.py` | **11 passed** — missing dir, empty dir, missing sidecar, invalid JSON, checksum mismatch, truncated archive, recent valid, 50 h old, corrupt latest shadowing a valid older archive, "never calls `read_bytes()`", `BACKUP_ROOT` env |
| `tests/test_backup_scripts.py` | **18 passed** — two consecutive creates verified normal + full; manifest counts from the query; verify from an unrelated cwd (`latest` and absolute); tampered / truncated / missing sidecar / invalid sidecar / wrong-archive sidecar rejected; `--full` without key rejected; encryption recipient missing; runtime config missing; count SQL failure aborts and publishes nothing; failed run keeps the last good archive; pruning keeps the newest verified and never deletes unverified; guard blocks on create failure; guard blocks on verify failure; guard resets only after verifying that exact archive; `BACKUP_GUARD_FULL=1` |
| Documented backend regression selection | **107 passed** |
| `tests/test_print_jobs.py` + `tests/test_security_tenant_idor_orders.py` | **23 passed, 1 skipped** |
| Browser: `test-offline-queue.mjs` | **12/12** |
| Browser: `test-offline-queue-server-down.mjs` | **19/19** |
| Browser: `test-offline-queue-storage-loss.mjs` | **8/8** |
| `npm run build` (front) | exit 0 (pre-existing budget/CommonJS warnings only) |
| `docker compose config --quiet` (base + dev) | OK |

### 4.2 Integration against the running stack (executed)

Two consecutive real runs with a throwaway GnuPG key under `tmp/gnupg-drill`
(never the user's keyring):

```
pos-backup-Hermione-20261211T103118Z.tar.enc  sha256 c006878502b623af24e8071d71189e3613ef09b2461e8b953f8c753795ba65e4
pos-backup-Hermione-20261211T103137Z.tar.enc  sha256 4b4c512c4863cfbe17aa743cf798ee8d5a482dde20dff058f89c9a30522c0fcb
```

* Both: normal verification passed and `--full` passed (decrypt, plain-hash,
  tar, manifest compare, `pg_restore --list`), archive 2 also via
  `--root <root> latest` from an unrelated cwd.
* Counts matched the live database: orders 65, order_items 130, order_payments
  16, products 16, users 6, reservations 37, waiting_list_entries 4, print_jobs 0,
  order_change_events 0, tenant_activity_events 39; schema_version 20261210120000.
* Config artifact decrypts to a tar containing exactly `config.env`.
* Plaintext scan of `backups/` for `SECRET_KEY` / `POSTGRES_PASSWORD`: none.
* Rejection drill: **8/8** — appended byte, truncation, missing sidecar, invalid
  sidecar JSON, missing encrypted config, missing archive, `--full` without the
  private key, and an intact copy verifying from cwd `/`.
* API: `/api/system/capabilities` reports `local_backup: available` both
  authenticated and anonymous after the two runs; `docker exec pos-back
  printenv BACKUP_ROOT` → `/backups`; the container lists both archives.

### 4.3 CI

**No CI run exists for this commit: GitHub Actions is disabled on the repository.**
The push to `india-pos-development` created no workflow run, and a manual
dispatch was refused:

```
could not create workflow dispatch event: HTTP 422: Actions has been disabled for this repository.
```

The account has `push` but not `admin` on the repository, and
`GET /repos/.../actions/permissions` returns `403`, so Actions cannot be
re-enabled from here. The workflow file is unchanged; once Actions is
re-enabled, the same push (or a re-run of the branch head) executes the normal
jobs.

Reported honestly, not as a pass:

| Job | Result |
|-----|--------|
| Backend tests + migrations | **not run in CI** (local: 107 + 23/1-skip passed in `pos-back`) |
| Frontend production build | **not run in CI** (local: exit 0) |
| Print agent image + RAQM/Devanagari | **not run in CI** |
| Compose configuration validation | **not run in CI** (local: `docker compose config --quiet` OK) |
| Translation key parity | **not run in CI** (no i18n strings changed) |
| Windows repo checks | **not run in CI** |
| macOS repo checks | **not run in CI** — previously always cancelled by the runner, never a pass |

For reference, the last run that did execute (48641792819, head `003d667eb`,
M10.1) had 6/6 executable jobs green with macOS cancelled. That result does not
cover this commit.

### 4.4 Evidence classes

| Class | Status |
|-------|--------|
| Unit/function | **executed** (§ 4.1) |
| Integration with real PostgreSQL + real encryption | **executed** (§ 4.2) |
| CI (Linux, per-job) | see § 4.3 |
| Running Compose (API sees the mount, reports `available`) | **executed** (§ 4.2) |
| Restore drill into a scratch database | **NOT performed** — M10.4 |
| Clean-host (fresh machine) restore | **NOT performed** — M10.4 |

---

## 5. Limitations and things not tested

1. **No restore was performed.** `--full` proves integrity and that
   `pg_restore --list` accepts the dump. It does not prove the data restores or
   that the app starts. That is M10.4 acceptance.
2. **The demo-reset guard was not run for real** (it would delete tenant-1
   orders). It is proven with stubbed create/verify/docker. The real reset path
   is unchanged.
3. **File modes:** `umask 077` gives `0600` on Linux; the Windows/Git Bash drill
   host uses NTFS ACLs and showed `0644`. Not verified on a Linux filesystem.
4. **Git Bash needs `MSYS_NO_PATHCONV=1`** and a POSIX `python3` for the host
   scripts. Production hosts are Linux; this only affects local Windows runs.
5. **`commit` is `unknown`** when the run environment has no `git` (e.g. a bare
   container). Schema version and created_at are always recorded.
6. **Daily tier only.** No weekly/monthly promotion, no offsite queue, no
   WAN-return upload, no backlog warning (M10.2).
7. **No schedule is installed.** The scripts exist; the nightly/day-close cron or
   timer installation is deployment work and is not part of this patch.
8. **Crash window between `mv`s:** archives are published before the sidecar. A
   crash in that window leaves files without a sidecar, and the capability
   reports `failed` until the next successful run. Nothing partial is ever
   reported as `available`.
9. **macOS CI:** reported separately in § 4.3. A cancelled runner is not a pass.
10. `tests/test_saas_billing.py` still has 3 pre-existing failures on the
    untouched tree; unrelated to this patch.

---

## 6. Remaining risks

| Risk | Impact | Mitigation / next step |
|------|--------|------------------------|
| Private key custody is undecided (M10-03) | Without the key no backup is restorable | Operator-held key + drill (M10.4); decision still pending |
| No offsite copy | Disk/server loss still loses everything | M10.2 |
| No restore drill | Backup reliability is unproven by definition | M10.4 acceptance gate |
| Backups are not scheduled by this patch | RPO depends on deployment cron | install/deploy docs + M10.2 timer |
| Guard's normal mode does not prove decryptability | A wrong-key future restore would fail late | `BACKUP_GUARD_FULL=1` where the key is mounted for the job |

---

## 7. Commit and CI record

| Item | Value |
|------|-------|
| Implementation commit | `4f5a0209d271facd27ef986223ae079276afff3d` |
| Branch head at delivery | the implementation commit followed by one documentation-only commit (this report's CI note) |
| CI run | **none** — Actions disabled on the repository (HTTP 422); see § 4.3 |
| Previous run (M10.1 only) | 48641792819 — 6/6 executable jobs pass, macOS cancelled |
