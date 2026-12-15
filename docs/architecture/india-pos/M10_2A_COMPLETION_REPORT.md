# M10.2a Completion Report — Disk-space preflight

**Date:** 2026-12-14 (IST); M10.2a.3 update 2026-12-15 (IST)
**Branch:** `india-pos-development`
**Implementation commits:** `12ce949df` (M10.2a), `3964c29c7` + `a181e818f`
(M10.2a.1), `3c6dd325f` (M10.2a.2), `069fc6df9` (M10.2a.3)
**Status:** **Implemented, locally tested** (pytest inside Docker Desktop Linux
containers, plus live runs against the running stack, one real-`age` run on a
tmpfs that was allowed to fill, a real tar measurement of a 5,000-file fixture,
and a real tar-vs-du measurement of 3,000 block-aligned files on tmpfs).
**Not Linux-runtime tested** on a systemd host, **not CI validated**, **not a
production sign-off**.

---

## 0. Correction history (M10.2a → M10.2a.1 → M10.2a.2 → M10.2a.3)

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

M10.2a.1 corrected both, and added the safety checks the review asked for. The file
lifecycle itself was **not** refactored: the duplications exist for verification
and for "plaintext is never published", and trading them away would re-open the
whole create path.

A second review of M10.2a.1 found the remaining gap: the uploads term still came
from `du -sb`, which measures file content, not the archive that is actually
written. Tar adds a 512-byte header per entry, padding per file, long-name/PAX
blocks and directory entries; thousands of tiny or empty files make the tar much
larger than `du -sb` reports. Available **inodes** were also unchecked, although
extraction recreates every uploads entry in staging. M10.2a.2 closes both, and
adds a post-capture re-check so uploads that grow after the preflight cannot
silently invalidate the estimate.

A third review of M10.2a.2 found that its post-capture `--stage-check` still used
`du -s --block-size=1` on the staged payload and assumed two copies of that
measurement covered the plaintext tar and ciphertext. That repeats the same
mistake at the second stage: tar headers and per-file padding make the archive
larger than the extracted directory on disk (on a 3,000 × 4,096-byte-file
fixture, 13,834,240 B tar vs 12,296,192 B on disk). The post-capture check also
did not re-check free inodes for the archive, checksum and configuration files
still to be created. M10.2a.3 corrects both; the initial preflight formula is
unchanged.

| Issue found in review | Correction |
|-----------------------|------------|
| Peak is three copies, not two (a.1) | `3 × dump + 2 × uploads archive + uploads on disk + 2 MiB`, with a measured peak assertion (§ 6.2) |
| Previous encrypted archive used as a "lower bound" (a.1) | Removed from the decision; the newest **verified** set is reported only |
| Uploads missing/unreadable treated as zero (a.1) | Missing dir refuses; unknown `du` refuses |
| Only `daily/` writability probed (a.1) | Staging directory (where `.staging-*` is really created) is probed; `BACKUP_STAGING_DIR` honoured by both scripts |
| `pg_database_size` called an upper bound (a.1) | Documented as a deliberate 25% margin, with live dump measurements (§ 2.1) |
| `df`/`stat`/`du`/`find` failures (a.1) | All fail closed with a specific refusal message |
| `du -sb` ignores tar headers/padding for many tiny files (a.2) | The archive representation is **measured**: `tar -C <parent> -cf - <dir> \| wc -c`, counted twice (plaintext tar + ciphertext) |
| Extraction needs inodes, not only bytes (a.2) | `df -Pi` free inodes must cover `uploads entries + 16`; unknown inode data refuses |
| Uploads can grow between preflight and capture (a.2) | Second mode `--stage-check <payload>` re-checks the real staged payload before the tar; failure publishes nothing |
| Old `du -sb` uploads floor (a.2) | Floor is `2 × uploads archive + uploads on disk + 2 MiB`, still before the DB query |
| Post-capture `--stage-check` used `du` of the staged payload, not the tar stream (a.3) | Measure the actual staged payload with the same tar binary, options and member list as `backup-create.sh` (`pg_dump.custom uploads MANIFEST.json`): `2 × staged tar + 2 MiB`; fail closed on tar failure or invalid output |
| Post-capture inodes were not re-checked (a.3) | Re-check `df -Pi` after capture: free inodes must cover the `16` archive/checksum/config/sidecar entries still to be created; unknown inode data refuses |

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
| 6 | Uploads size, archive representation and entry count known | `du -sb` (apparent, reported), `du -s --block-size=1` (extracted cost), `tar -cf - \| wc -c` (archive cost), `find \| wc -l` (entries); a missing dir is unknown, never zero | refuse `uploads directory is missing` / `cannot determine uploads size` / `cannot determine uploads disk usage` / `cannot measure the uploads archive` |
| 6b | Staging filesystem has enough free inodes | `df -Pi` on `BACKUP_STAGING_DIR` ≥ `uploads entries + 16` | refuse `insufficient free inodes` / `cannot determine free inodes (filesystem does not report them)` |
| 6c | Staged payload still fits the remaining post-capture writes | `backup-preflight.sh --stage-check <payload>` measures `tar -C <payload> -cf - pg_dump.custom uploads MANIFEST.json \| wc -c` and requires `free − reserve ≥ 2 × staged tar + 2 MiB` | refuse `staged payload no longer fits` / `cannot measure the staged payload archive` (nothing published) |
| 6d | Post-capture free inodes known and sufficient | `df -Pi` on the staging directory ≥ `16` for the payload tar, ciphertext, both checksums, config dir/env/plain tar/ciphertext/checksum and sidecar still to be created | refuse `insufficient free inodes after capture` / `cannot determine free inodes after capture (filesystem does not report them)` |
| 7 | Existing verified backups listable | `find` newest-first, verified with `backup-set.py verify`; reported only, never used for capacity | refuse `cannot list existing backups` / `cannot stat existing archive` |
| 8 | Database size known | `pg_database_size(current_database())` via `docker exec` (read-only) | refuse `cannot determine database size` |
| 9 | Reserve known | `BACKUP_MIN_FREE_BYTES`: env → `config.env` (read with `sed`, never sourced) → 512 MiB | refuse `malformed …` |

Capacity model, **no compression ratio assumed**:

```
D_est    = pg_database_size + 25%                   # deliberate margin, not a bound
U_tar    = measured `tar -cf -` stream size         # headers, padding, PAX, dirs
U_disk   = measured `du -s --block-size=1`          # what extraction really occupies
estimate = 3 × D_est + 2 × U_tar + U_disk + 2 MiB
usable   = available − reserve
safe     = usable ≥ estimate
```

Why 3: payload (`pg_dump.custom` + extracted uploads), the plaintext payload tar,
and the `age` ciphertext all exist when `age` finishes; the plain tar is removed
only afterwards. The dump is counted three times, the uploads once as extracted
files and twice inside the archives, which is exactly the lifecycle. `2 MiB`
covers `MANIFEST.json`, the sidecar, both checksum files, `config.env` plus its
plaintext tar and ciphertext, and tar end-of-archive blocks.

`U_tar` is measured, not modelled: header size depends on name length, file type
and PAX extensions, and an analytic guess is how the original 2× model went wrong.
Cost is one extra read of the uploads tree into `wc -c` — no staging file, no
Docker call, no database access. The real create path tars `uploads` from inside
`payload/` with one extra sibling member (`pg_dump.custom`, `MANIFEST.json`), which
is covered by the 2 MiB allowance.

Inodes: extraction recreates every uploads file and directory in staging, so bytes
alone do not prove the run can finish on a filesystem with few inodes left. `16`
covers the staging dir, lock dir, five published artifacts and the config staging.
A `df -Pi` that reports `-` (no inode data, e.g. a Windows/CIFS share) fails
closed rather than assuming unlimited inodes.

The check refuses in two stages:

1. **Uploads-only floor** `2 × U_tar + U_disk + 2 MiB`, before any Docker call.
   It is a strict subset of the full estimate (the dump term is ≥ 0), so it never
   refuses a run the full model would allow, and it saves the database query when
   the uploads alone cannot fit.
2. **Full estimate** with the live database size.

A third check runs *after* capture: `--stage-check` measures the staged
payload's actual tar stream with the same tar binary, options and member list as
`backup-create.sh` step 4
(`tar -C "$PAYLOAD_DIR" -cf - pg_dump.custom uploads MANIFEST.json | wc -c`),
requires `free − reserve ≥ 2 × staged tar + 2 MiB`, and re-checks free inodes
for the archive, checksum, configuration and sidecar entries still to be created
(`STAGE_INODE_ALLOWANCE = 16`). Unknown capacity, unknown inodes, tar failure or
an empty/non-numeric tar measurement all refuse. Uploads are not an immutable
snapshot — the app keeps writing while the backup runs — so the post-capture
check validates the actually captured staged payload instead of assuming the
source tree remained unchanged. If it fails, nothing is published and the staged
files are removed.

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
preflight: uploads          <bytes> B apparent, <bytes> B on disk, <n> entries, archive <bytes> B
preflight: inodes           <free> free, <needed> needed
preflight: estimated        <bytes> B (3 x dump + 2 x uploads archive + uploads on disk + 2097152 B)
preflight: reserve          <bytes> B (<source>)
preflight: newest verified  <name> (<bytes> B, left untouched) | none
preflight: safe             yes|no
preflight: OK
```

The floor path prints `estimated        at least <bytes> B (uploads only,
database size not queried)`. The stage check prints `staged payload` (`B on
disk`), `staged archive` (`B`), `remaining need`, `available`, `inodes`
(`<free> free, 16 needed`), `reserve`, `safe`. On refusal:
`PREFLIGHT REFUSED: <reason>` on stderr plus "No dump was started, no lock taken,
no backup published, no pruning done." (or, after capture, "No archive was
published and no pruning was done; the staged files are removed."), exit 1.

## 3. Integration point

`scripts/backup-create.sh` → `scripts/backup-preflight.sh` (before `mkdir
"$LOCK_DIR"` and before `pg_dump`), then the same script again as
`--stage-check` immediately before the payload tar; `scripts/deploy-backup.sh` and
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
* Modified (M10.2a.2): `scripts/backup-preflight.sh` (measured uploads archive,
  `du -sB1` extracted cost, entry count, inode preflight, `--stage-check` mode,
  new output lines), `scripts/backup-create.sh` (`run_preflight()` helper, stage
  check before the payload tar, header docs),
  `back/tests/test_backup_scripts.py` (disk-usage peak sampling, 10 new tests),
  and the M10 docs listed above.
* Modified (M10.2a.3): `scripts/backup-preflight.sh` (post-capture
  `--stage-check` now measures the actual staged payload tar stream with the same
  tar options/member list as `backup-create.sh`, computes `2 × staged tar + 2
  MiB`, re-checks free inodes with `STAGE_INODE_ALLOWANCE = 16`, fails closed on
  tar/inode unknown and prints the new stage/inode lines),
  `back/tests/test_backup_scripts.py` (11 new tests; Docker stub gained an
  optional uploads-mutation hook for the real tree-growth regression), and the
  M10 docs listed above. `scripts/backup-create.sh` is unchanged.

## 5. Tests

Command (repo root):

```bash
docker run --rm -e POS_REPO_ROOT=/repo -v "$PWD:/repo:ro" -w /repo/back \
  pos-back:latest python -m pytest tests/test_backup_status.py tests/test_backup_scripts.py -q
```

**115 passed, 3 skipped** (197.89 s in the final M10.2a.3 run). M10.2a.2 was
104 passed / 3 skipped, M10.2a.1 94 / 3, M10.2a 84 / 3. The 3 skips are the
git-worktree tests (no `git` in the container) and were already skipped. No
existing test was weakened.

New tests (11) for M10.2a.3:

| Test | What it proves |
|------|----------------|
| `test_stage_check_measures_tar_stream_not_du_for_block_aligned_files` | 2,000 staged payload files of 4,096 B where tar > `du -sB1`; stage check prints the measured tar size and `2 × tar + 2 MiB` need |
| `test_stage_check_refuses_boundary_where_old_du_formula_would_pass` | Disk byte boundary where `2 × staged du + 2 MiB` fits but `2 × staged tar + 2 MiB` does not: refuses; old formula would have passed |
| `test_stage_check_fails_closed_when_staged_tar_measurement_fails` | Failing staged-payload tar: refusal `cannot measure the staged payload archive` |
| `test_stage_check_fails_closed_when_staged_tar_measurement_is_empty` | tar exit 0 with no stream (0 bytes): same refusal |
| `test_stage_check_fails_closed_when_staged_tar_size_is_not_numeric` | Non-numeric measurement result: same refusal |
| `test_stage_check_succeeds_with_sufficient_bytes_and_inodes` | Sufficient byte and inode capacity (16 free, 16 needed): exit 0, exact model lines, payload intact |
| `test_create_stage_check_detects_real_uploads_growth_from_docker_capture` | Docker/tar fixture mutates the real uploads tree during copy (3,000 × 4,096 B); old du formula fits 27 MiB, corrected stage check refuses; no lock, no staging, seeded verified set byte-for-byte unchanged |
| `test_create_refuses_when_staged_payload_tar_measurement_fails` | Staged-payload tar failure through `backup-create.sh`: refusal after capture; no lock, no staging, seeded set byte-for-byte unchanged |
| `test_create_refuses_after_capture_when_inodes_are_low_or_unknown` (2 cases: `15` and `-`) | Initial inode preflight passes, post-capture inode check refuses at 15 free (< 16) and on unknown `-`; no lock, no staging, seeded set byte-for-byte unchanged |
| `test_successful_backup_publishes_and_verifies_all_five_artifacts` | Successful stage check through create: all five artifacts produced and normal + full verification pass |

New tests (10) for M10.2a.2:

| Test | What it proves |
|------|----------------|
| `test_preflight_help_prints_the_whole_header` | `--help` prints the whole documented model and env block (a blank comment line had truncated it) |
| `test_preflight_counts_archive_overhead_for_many_tiny_files` | 2,000 one-byte files: printed estimate uses the measured tar stream, and tar is more than `du -sb` + 2,000 × 512 B; the a.1 formula is strictly smaller |
| `test_preflight_reports_the_entry_count_it_checked_for_inodes` | Nested, empty and empty-directory entries are counted and reported; tar exceeds the sum of file sizes |
| `test_preflight_estimate_covers_a_many_tiny_files_peak` | 1,500 tiny files + dump: real staging peak ≤ estimate, and the published set still verifies |
| `test_preflight_estimate_covers_a_mixed_large_and_small_tree` | 2 MiB file + 300 tiny files + dump: estimate ≥ measured model, peak ≤ estimate |
| `test_preflight_refuses_when_free_inodes_are_insufficient` | 10 free inodes vs 40 entries: refusal, no staging dir |
| `test_preflight_fails_closed_when_inode_count_is_unknown` | `df -Pi` reporting `-`: refusal `cannot determine free inodes` |
| `test_preflight_fails_closed_when_the_archive_cannot_be_measured` | Failing `tar`: refusal `cannot measure the uploads archive` |
| `test_create_refuses_when_the_payload_outgrows_the_preflight` | Disk shrinks after the preflight: `--stage-check` refuses, no lock, no staging, seeded set byte-for-byte unchanged |
| `test_create_write_failure_publishes_nothing_and_keeps_the_verified_set` | ENOSPC during the tar: no lock, no staging, seeded verified set byte-for-byte unchanged |

New tests (10) for M10.2a.1:

| Test | What it proves |
|------|----------------|
| `test_preflight_refuses_a_large_database_before_the_dump` | No previous archive, huge database: refusal, `pg_database_size` queried, `pg_dump` never called, no lock, no archive |
| `test_preflight_does_not_trust_a_small_previous_archive` | A 4 KiB "archive" present, database huge: still refuses; the archive is left in place |
| `test_preflight_estimates_three_coexisting_copies_plus_allowance` | Printed estimate equals `3 × D_est + 2 × tar + du -sB1 + 2 MiB` exactly (updated by a.2) |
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

### 6.1 Live preflight against the running stack (M10.2a.1; formula superseded)

`tmp/m102a-preflight-evidence.log` (not committed), real `df`, `stat`, `du`,
`docker exec`, no stubs. These numbers were produced by the **a.1** formula; a.2
changes the uploads term and adds the inode line, so the absolute `estimated`
value here is historical, not current. The refusal behaviour in cases C and D is
unchanged and re-exercised in § 6.3/§ 6.4.

| Case | Condition | Result |
|------|-----------|--------|
| A | Normal stack | `available 22,644,748,288 B`, `database 23,836,351 B`, `dump estimate 29,795,438 B`, `uploads 78,446 B`, `estimated 91,718,804 B`, `reserve 536,870,912 B`, `safe yes`, exit 0 |
| B | 4 KiB file named like an old archive | Used only for reporting (`warning: existing archives fail verification`); `estimated` **unchanged** at 91,718,804 B — the old formula would have taken its size as a bound |
| C | `BACKUP_MIN_FREE_BYTES=999999999999999` | exit 1, `insufficient free space`, no lock, no staging, no artifact |
| D | `BACKUP_UPLOADS_DIR` missing | exit 1, `uploads directory is missing`, no lock, no staging, no artifact |

Case C actually hits the **uploads-only floor** path (`estimated at least
2,332,490 B (uploads only, database size not queried)` under the a.1 formula), i.e.
the cheapest refusal happens without touching the database.

### 6.2 Peak measurement with the real `age` binary

`tmp/peak-evidence.sh` (alpine 3.20 + `age`, not committed) runs the real
`backup-create.sh` with a stubbed `docker` that produces an 8 MiB dump and 4 MiB of
uploads, and wraps `age` so the staging directory is measured right after each
encryption finishes:

```
database used for the estimate : 8388608 B
uploads (measured archive)    : 4198400 B (4 MiB content)
staging samples after age runs : 8192 37814272 25255936 B
observed staging peak         : 37814272 B
preflight estimate (a.2)      : 46157824 B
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
reports 1 MiB while `pg_dump` really writes 30 MiB (preflight estimate 9,187,328 B,
available 24,109,056 B → `safe yes`), so the disk really fills while the payload is
created:

```
[1/7] pg_dump
cat: write error: No space left on device
exit: 1
lock:      absent
staging:   0 dir(s)
published: 0 file(s)
```

So an underestimated dump is not silently published: the run aborts, the partial
staging directory and the lock are removed, and `daily/` is untouched. This does
not make the estimate exact — it bounds the damage of the case the estimate
cannot see. The tar/ciphertext ENOSPC path is covered deterministically by
`test_create_write_failure_publishes_nothing_and_keeps_the_verified_set`.

### 6.4 Refusal through the full create path

`tmp/refusal-evidence.log` (not committed): real `age`, real preflight, an
impossible reserve → `backup preflight refused`, exit 1, lock absent, 0 staging
dirs, 0 published files, and the `docker` stub logged **no call at all** — the
database is not even queried when the uploads floor cannot fit. The floor in this
run is `3,694,592 B` (2 × 1,054,720 B archive + 1,048,576 B on disk + 2 MiB).

### 6.5 Measured small-file evidence (why `du -sb` was not enough)

`tmp/tiny-evidence.sh` / `.log` (not committed), real `du` and GNU tar 1.35 on a
fixture with 5,000 one-byte files, one empty file and one empty directory:

| Measure | Result |
|---------|--------|
| Entries (`find -mindepth 1`) | 5,003 |
| `du -sb` (apparent content) | 5,000 B |
| `du -s --block-size=1` (what extraction occupies) | 6,430,720 B |
| `tar -C . -cf - uploads \| wc -c` (archive) | 5,130,240 B |
| Tar overhead above apparent | 5,125,240 B (≈ 1,025 B per file) |
| New estimate for a 2 MiB database | **26,652,672 B** |
| M10.2a.1 formula for the same fixture | 9,976,472 B |
| Difference | +16,676,200 B that a.1 did not reserve |

### 6.6 Real create run on a small-file tree, with the real `age`

`tmp/peak-tiny-evidence.sh` / `.log` (not committed): the real
`backup-create.sh`, real GNU tar and real `age`, a 2 MiB dump and 3,000 one-byte
files plus an empty file and an empty directory, with the staging directory
measured (block usage) after each encryption:

```
uploads apparent            : 3000 B
uploads archive             : 3082240 B
staged payload              : 14524416 B          (M10.2a.2 stage-check output)
observed staging peak       : 24907776 B
preflight estimate (a.2)    : 28499968 B
M10.2a.1 formula would allow:  9970472 B
peak <= new estimate        : yes
peak >  old estimate        : yes
```

The five-artifact set was published and verified. The peak is 2.5× the a.1
allowance, and still below the a.2 estimate, because the tiny-file archive cost
(headers and per-file padding, counted twice) is now measured rather than assumed.

The staged-payload guard itself was exercised end-to-end by the `--stage-check`
run inside the disk-full case above, and deterministically by
`test_create_refuses_when_the_payload_outgrows_the_preflight` (disk shrinks after
the preflight → refusal, no lock, no staging, seeded set unchanged).

### 6.7 Inodes on this workstation

Git Bash on Windows reports `df -Pi` inode columns as `-` (`C: - - - - /c`), so the
initial inode check **refuses** a preflight run from the Windows checkout:
`cannot determine free inodes (filesystem does not report them)`. That is the
intended fail-closed behaviour — the backup host is Linux, where `df -Pi` reports
real numbers (the container runs in § 6.5/6.6 printed e.g. `66379916 free, 3020
needed`). The post-capture inode check has the same fail-closed behaviour for
unknown data and refuses when fewer than 16 free inodes remain; tested via
`test_create_refuses_after_capture_when_inodes_are_low_or_unknown` (15 free and
`-`). It is recorded here so nobody reads the Windows refusal as a regression.

### 6.8 Real tar-vs-du measurement on block-aligned files (M10.2a.3)

`tmp/m102a3-evidence.sh` / `.log` (not committed) ran inside `pos-back:latest`
with `/work` mounted as a 256 MiB **tmpfs**. Environment and fixture:

```
kernel: Linux 6.18.58.1-microsoft-standard-WSL2 x86_64
tar: tar (GNU tar) 1.35
filesystem: tmpfs (statfs type: tmpfs) on /work, 262144 1K-blocks
files: 3000 × 4096-byte files under uploads/blocks + pg_dump.custom + MANIFEST.json
```

| Measure | Result |
|---------|--------|
| `du -sb payload` (apparent) | 12,288,539 B |
| `du -s --block-size=1 payload` (on disk) | 12,296,192 B |
| `tar -C payload -cf - pg_dump.custom uploads MANIFEST.json \| wc -c` | **13,834,240 B** |
| Old (`du`-based) remaining need `2 × du + 2 MiB` | 26,689,536 B |
| Corrected remaining need `2 × tar + 2 MiB` | **29,765,632 B** |
| Understated by the old post-capture formula | 3,076,096 B |
| Real stage-check on that payload | `staged payload 12296192 B on disk`, `staged archive 13834240 B`, `remaining need 29765632 B`, `available 256139264 B`, `inodes 994212 free, 16 needed`, `reserve 0 B`, `safe yes`, exit 0 |

The post-capture inode check in that real run saw 994,212 free inodes against
16 needed. Before capture, the preflight checks `df -Pi` free inodes against
`uploads entries + 16` (`uploads entries` + staging dir, lock dir, five published
files and config staging); after capture it checks `df -Pi` free inodes against
16 for the archive, ciphertext, checksums, config files and sidecar still to be
created. Both refuse on unknown (`-`) or insufficient inode counts.

Block-aligned files cannot hide behind per-file padding: the gap comes from the
512-byte header per file (3,000 × 512 = 1,536,000 B) plus directory/file entries
and end blocks. Regression tests use the same 4,096-byte many-file shape, the
old-pass/new-refuse df boundary, and real uploads tree growth through the
Docker/tar fixture.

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
6. **Uploads are not an immutable snapshot.** The initial preflight's uploads
   measurements (`du -sb`, `du -sB1`, `find`, `tar`) are separate passes over a
   directory the running app still writes to, so they agree only approximately
   and can each see a different tree. The post-capture `--stage-check` no longer
   assumes the source tree stayed unchanged: it measures the tar stream of the
   actually captured staged payload with the same tar options/member list that
   `backup-create.sh` uses for the archive. That validates the captured payload,
   not an immutable snapshot of the source uploads; files written by the app
   after extraction are not in this run's payload. The 2 MiB allowance and the
   measured archive size remain a guard, not a snapshot guarantee.
7. **Inode checks are Linux-only in practice.** `df -Pi` on a Windows/CIFS mount
   reports `-`, so both the preflight and the post-capture stage check refuse
   there (§ 6.7). The initial needed count is `uploads entries + 16` (extraction
   plus backup working files); the post-capture needed count is `16` (archive,
   ciphertext, checksums, config files and sidecar still to be created). Neither
   covers other processes' inode use on the same filesystem during the run.

**Production verdict: unchanged — NO-GO.**
