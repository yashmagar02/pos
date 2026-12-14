# M10.2a Completion Report — Disk-space preflight

**Date:** 2026-12-14 (IST)
**Branch:** `india-pos-development`
**Implementation commits:** `12ce949df` (M10.2a) and this M10.2a.1 correction
**Status:** **Implemented, locally tested** (pytest inside Docker Desktop Linux
containers, plus live runs against the running stack and one real-`age` run on a
tmpfs that was allowed to fill). **Not Linux-runtime tested** on a systemd host,
**not CI validated**, **not a production sign-off**.

---

## 0. Correction history (M10.2a → M10.2a.1)

M10.2a shipped this estimate:

```
estimate = 2 × (database bytes + uploads bytes) + 1 MiB
```

Independent review found it understated the peak. `backup-create.sh` keeps the
staged payload, the plaintext payload tar and the encrypted archive on disk at the
same time (payload → `tar` → `age` → `rm` of the tar), so three copies coexist, not
two. The review also found the "early lower bound" used the newest encrypted
archive size, which is not a bound at all: ciphertext is smaller than the tar and
an older database says nothing about the next dump.

M10.2a.1 corrects both, and adds the safety checks the review asked for. The file
lifecycle itself was **not** refactored: the duplications exist for verification
and for "plaintext is never published", and trading them away would re-open the
whole create path.

| Issue found in review | Correction |
|-----------------------|------------|
| Peak is three copies, not two | `estimate = 3 × (D_est + U) + 2 MiB`, with a measured peak assertion (§ 6.2) |
| Previous encrypted archive used as a "lower bound" | Removed from the decision; the newest **verified** set is reported only |
| Uploads missing/unreadable treated as zero | Missing dir refuses; unknown `du` refuses |
| Only `daily/` writability probed | Staging directory (where `.staging-*` is really created) is probed; `BACKUP_STAGING_DIR` honoured by both scripts |
| `pg_database_size` called an upper bound | Documented as a deliberate 25% margin, with live dump measurements (§ 2.1) |
| `df`/`stat`/`du`/`find` failures | All fail closed with a specific refusal message |

## 1. Scope

M10.2a only: a backup must not start when it cannot finish safely, and must never
put the last recoverable copy at risk. M10.2b (schedule) and M10.2c (promotion) are
**not** implemented — see § 7.

## 2. What the preflight does

`scripts/backup-preflight.sh`, called by `scripts/backup-create.sh` **after** the
age-recipient preflight and **before** the `.lock`, `pg_dump`, any staging file
and any Docker call other than a read-only size query. Every path that creates a
backup ends in `backup-create.sh`, so deploy, update and future scheduled runs
inherit it (§ 3).

| # | Check | Implementation | On doubt |
|---|-------|----------------|----------|
| 1 | Destination exists / can be created | `mkdir -p "$DAILY_DIR"` | refuse `cannot create backup destination` |
| 2 | Destination writable by this operator | probe file created and removed | refuse `backup destination is not writable` |
| 3 | Staging directory exists and is writable | probe file inside `BACKUP_STAGING_DIR` | refuse `staging directory does not exist` / `is not writable` |
| 4 | Available bytes known | `df -Pk` on staging and destination, `min()` of both | refuse `cannot determine free space` |
| 5 | Staging and destination on one filesystem | `stat -c %d` equality | refuse `different filesystems` |
| 6 | Uploads size known | `du -sb` of `BACKUP_UPLOADS_DIR`; a missing dir is unknown, never zero | refuse `uploads directory is missing` / `cannot determine uploads size` |
| 7 | Existing verified backups listable | `find` newest-first, verified with `backup-set.py verify`; reported only, never used for capacity | refuse `cannot list existing backups` / `cannot stat existing archive` |
| 8 | Database size known | `pg_database_size(current_database())` via `docker exec` (read-only) | refuse `cannot determine database size` |
| 9 | Reserve known | `BACKUP_MIN_FREE_BYTES`: env → `config.env` (read with `sed`, never sourced) → 512 MiB | refuse `malformed …` |

Capacity model, **no compression ratio assumed**:

```
D_est    = pg_database_size + 25%                   # deliberate margin, not a bound
estimate = 3 × (D_est + uploads) + 2 MiB
usable   = available − reserve
safe     = usable ≥ estimate
```

Why 3: payload (`pg_dump.custom` + uploads), the plaintext payload tar, and the
`age` ciphertext all exist when `age` finishes; the plain tar is removed only
afterwards. `2 MiB` covers `MANIFEST.json`, the sidecar, both checksum files,
`config.env` plus its plaintext tar and ciphertext, and tar headers.

The check refuses in two stages:

1. **Uploads-only floor** `3 × U + 2 MiB`, before any Docker call. Uploads must be
   staged three times whatever the database turns out to be, so an impossible disk
   is refused without asking the database.
2. **Full estimate** with the live database size.

### 2.1 Is `pg_database_size()` a defensible stand-in for the dump?

Measured against the running stack (`tmp/dump-size-evidence.log`, not committed):

| Measure | Bytes | Ratio to `pg_database_size` |
|---------|-------|------------------------------|
| `pg_database_size(current_database())` | 23,836,351 | 1.000 |
| `pg_dump -Fc` (what the backup writes) | 461,557 | 0.019 |
| `pg_dump -Fc -Z 0` (uncompressed worst case) | 543,233 | 0.023 |
| Margin used by the preflight (+25%) | 29,795,438 | 1.250 |

The dump is ~2% of the database footprint even with compression disabled, so the
25% margin is a large deliberate cushion on this data set. It is **not** claimed
to be a mathematical upper bound: data that compresses badly, large object
headers or a schema with many small objects could in principle grow the dump. A
future measurement may justify a different margin; it may never lower the peak
factor, which is a property of the file lifecycle.

Operator output (stdout, no secrets, keys or identities):

```
preflight: backup root      <root>
preflight: staging fs dev   <dev> (destination <dev>)
preflight: available        <bytes> B
preflight: database         <bytes> B (dump estimate <bytes> B, +25% margin)
preflight: uploads          <bytes> B
preflight: estimated        <bytes> B (3 x (dump + uploads) + 2097152 B)
preflight: reserve          <bytes> B (<source>)
preflight: newest verified  <name> (<bytes> B, left untouched) | none
preflight: safe             yes|no
preflight: OK
```

The floor path prints `estimated        at least <bytes> B (uploads only,
database size not queried)`. On refusal: `PREFLIGHT REFUSED: <reason>` on stderr
plus "No dump was started, no lock taken, no backup published, no pruning done.",
exit 1.

## 3. Integration point

`scripts/backup-create.sh` → `scripts/backup-preflight.sh` (before `mkdir
"$LOCK_DIR"` and before `pg_dump`); `scripts/deploy-backup.sh` and
`scripts/update-backup.sh` both call `backup-create.sh`. `backup-create.sh` now
creates its `.staging-*` directory in `BACKUP_STAGING_DIR` (default the backup
root) and passes the same directory to the preflight, so the writability probe and
the real work use one location. Static tests assert the ordering and both callers
(`test_backup_create_runs_preflight_before_the_lock`,
`test_update_and_deploy_paths_reach_the_preflight`,
`test_create_stages_where_the_preflight_checked`).

## 4. Files

* New (M10.2a): `scripts/backup-preflight.sh` (executable in git: `100755`),
  `scripts/systemd/pos-backup.service`, `scripts/systemd/pos-backup.timer`,
  this report.
* Modified (M10.2a.1): `scripts/backup-preflight.sh` (peak model, staging probe,
  uploads unknown, uploads floor, fail-closed outputs), `scripts/backup-create.sh`
  (`BACKUP_STAGING_DIR`, staging passed to the preflight, header docs),
  `scripts/systemd/pos-backup.service` (no `--result-file`),
  `back/tests/test_backup_scripts.py` (peak sampling in the age stub, 10 new
  tests), `M10_BACKUP_DR.md` (§ 6.1, § 6.2, § 7.1),
  `M10_DEVELOPMENT_READINESS_REPORT.md`, `IMPLEMENTATION_ROADMAP.md`,
  `PENDING_DECISIONS.md`.

## 5. Tests

Command (repo root):

```bash
docker run --rm -e POS_REPO_ROOT=/repo -v "$PWD:/repo:ro" -w /repo/back \
  pos-back:latest python -m pytest tests/test_backup_status.py tests/test_backup_scripts.py -q
```

**94 passed, 3 skipped** (77.41 s). M10.2a baseline was 84 passed, 3 skipped; the
3 skips are the git-worktree tests (no `git` in the container) and were already
skipped. No existing test was weakened.

New tests (10) for the correction:

| Test | What it proves |
|------|----------------|
| `test_preflight_refuses_a_large_database_before_the_dump` | No previous archive, huge database: refusal, `pg_database_size` queried, `pg_dump` never called, no lock, no archive |
| `test_preflight_does_not_trust_a_small_previous_archive` | A 4 KiB "archive" present, database huge: still refuses; the archive is left in place |
| `test_preflight_estimates_three_coexisting_copies_plus_allowance` | Printed estimate equals `3 × (D + 25% + U) + 2 MiB` exactly |
| `test_preflight_estimate_covers_the_measured_staging_peak` | Measures the real staging peak with the age stub and asserts `peak ≥ 2×(D+U)` and `peak ≤ estimate` |
| `test_preflight_refuses_an_unwritable_staging_directory` | Staging writability is checked, not only `daily/` |
| `test_preflight_refuses_a_missing_staging_directory` | Missing staging refuses with a specific message |
| `test_preflight_refuses_a_missing_uploads_directory` | Missing uploads is unknown, not zero |
| `test_preflight_fails_closed_when_uploads_size_is_unknown` | `du` failure refuses |
| `test_preflight_fails_closed_when_staging_stat_fails` | `stat` failure refuses |
| `test_create_stages_where_the_preflight_checked` | A custom staging dir is used for real; nothing leaks to the backup root |

Earlier M10.2a tests still cover: sufficient space, refusal before any Docker
call, unknown `df`, unknown database size, cross-filesystem staging, unverified
leftovers ignored and kept, no lock/staging/probe/artifact on refusal, the
existing verified set byte-for-byte intact, a successful run's five-artifact set,
and the static ordering/caller checks.

Other checks: `bash -n` clean on the changed scripts; `python -m py_compile
tests/test_backup_scripts.py` clean; `docker compose … config --quiet` clean for
base, dev and prod overlays.

The full backend suite was **not** re-run: this change touches shell scripts,
tests and docs only, no Python application code. Its last result (870 passed, 8
failed, 19 skipped, failures classified in `M10_DEVELOPMENT_READINESS_REPORT.md`
§ 4.2) stands.

## 6. Evidence

### 6.1 Live preflight against the running stack

`tmp/m102a-preflight-evidence.log` (not committed), real `df`, `stat`, `du`,
`docker exec`, no stubs:

| Case | Condition | Result |
|------|-----------|--------|
| A | Normal stack | `available 22,644,748,288 B`, `database 23,836,351 B`, `dump estimate 29,795,438 B`, `uploads 78,446 B`, `estimated 91,718,804 B`, `reserve 536,870,912 B`, `safe yes`, exit 0 |
| B | 4 KiB file named like an old archive | Used only for reporting (`warning: existing archives fail verification`); `estimated` **unchanged** at 91,718,804 B — the old formula would have taken its size as a bound |
| C | `BACKUP_MIN_FREE_BYTES=999999999999999` | exit 1, `insufficient free space`, no lock, no staging, no artifact |
| D | `BACKUP_UPLOADS_DIR` missing | exit 1, `uploads directory is missing`, no lock, no staging, no artifact |

Case C actually hits the **uploads-only floor** path (`estimated at least
2,332,490 B (uploads only, database size not queried)`), i.e. the cheapest refusal
happens without touching the database.

### 6.2 Peak measurement with the real `age` binary

`tmp/peak-evidence.sh` (alpine 3.20 + `age`, not committed) runs the real
`backup-create.sh` with a stubbed `docker` that produces an 8 MiB dump and 4 MiB of
uploads, and wraps `age` so the staging directory is measured right after each
encryption finishes:

```
database used for the estimate : 8388608 B
uploads                       : 4194304 B
staging samples after age runs : 0 37776909 25202543 B
observed staging peak         : 37776909 B
preflight estimate (new 3x)   : 46137344 B
old 2x formula would allow    : 26214400 B
peak <= new estimate          : yes
peak >  old estimate          : yes
peak / (dump+uploads)         : 300%
pos-backup-...tar.enc, .sha256, .config.enc, .config.enc.sha256, .manifest.json
```

The first sample is the age recipient preflight (its output lives in `/tmp`); the
second is the payload encryption, where payload + plaintext tar + ciphertext
coexist; the third is the later config encryption, when the payload's plain tar is
already gone. **The observed peak is exactly the 3× the model assumes**, under the
printed estimate, and would have been accepted by the old 2× formula.

### 6.3 Disk-full injection (real ENOSPC)

`tmp/disk-full-evidence.log` (not committed): a 24 MiB tmpfs, a stub database that
reports 3 MiB while `pg_dump` really writes 9 MiB (preflight estimate 17,039,360 B,
available 24,109,056 B → `safe yes`), then the disk really fills during `age`:

```
age: error: write /work/backups/.staging-VUuIrr/...tar.enc: no space left on device
exit: 1
lock:      absent
staging:   0 dir(s)
published: 0 file(s)
```

So an underestimated dump is not silently published: the run aborts, the partial
staging directory and the lock are removed, and `daily/` is untouched. This does
not make the estimate exact — it bounds the damage of the case the estimate
cannot see.

### 6.4 Refusal through the full create path

`tmp/refusal-evidence.log` (not committed): real `age`, real preflight, an
impossible reserve → `backup preflight refused`, exit 1, lock absent, 0 staging
dirs, 0 published files, and the `docker` stub logged **no call at all** — the
database is not even queried when the uploads floor cannot fit.

## 7. Not done (by scope and by blocker)

* **M10.2b — schedule.** `scripts/systemd/pos-backup.service` + `.timer` are
  templates only: nothing installs or enables them, the service has **no
  `[Install]`** section, and the 02:30 slot is provisional until **M10-01 (RPO)**
  is approved. The service no longer passes `--result-file`, so a scheduled run has
  no dependency on a repo `tmp/` directory. Provisioning audit (service account,
  docker group, `config.env`, backup root, timeout, journald, no private age
  identity on the host): `M10_BACKUP_DR.md` § 6.2. **Not tested** on a systemd
  Linux host — no such host is available here.
* **M10.2c — weekly/monthly promotion.** Design only (`M10_BACKUP_DR.md` § 7.1);
  activation waits for **M10-04** (retention and disk budget). No code written, so
  no retention value is hard-coded or claimed as approved. The § 7.1 disk-space
  clause now says promotion must add its destination copy to the estimate instead
  of assuming the create-path estimate covers it.
* The preflight reports to the script's stdout and stderr, not to the `local_backup`
  capability payload. Wiring the refusal reason into the API is deliberately left
  with M10.2b/c when a schedule exists to report on.

## 8. Remaining limitations / blockers

1. **CI:** GitHub Actions still unavailable for `yashmagar02/pos` (HTTP 403 on
   actions permissions; no check runs on the M10 commits; newest run 2026-12-10).
   Nothing here is CI validated; administrator checklist in
   `M10_CI_RECOVERY_CHECKLIST.md`.
2. **No systemd/Linux host:** the units and the "runs at 02:30" behaviour are
   unproven, and the § 6.2 provisioning table is a repository-side audit only.
3. **`age` present only in a container** (proven), not on the production host.
4. **Customer decisions open:** M10-01 (RPO/schedule), M10-02 (offsite), M10-03
   (key custody), M10-04 (retention/disk budget incl. the provisional 512 MiB
   reserve), M10-05 (drill owner).
5. **The estimate is a margin, not a proof:** 3× is a property of the current file
   lifecycle; the 25% dump margin is deliberate and measured on one small data set
   (see § 2.1). A larger, less compressible database could still fill the disk
   mid-run — § 6.3 shows that failure is contained, not prevented.

**Production verdict: unchanged — NO-GO.**
