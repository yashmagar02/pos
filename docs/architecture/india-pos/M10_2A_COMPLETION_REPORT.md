# M10.2a Completion Report — Disk-space preflight

**Date:** 2026-12-14 (IST)
**Branch:** `india-pos-development`
**Implementation commit:** `12ce949df` — *feat: refuse unsafe backups with a
disk-space preflight (M10.2a)*
**Status:** **Implemented, locally tested** (tests + live failure injection inside
Docker Desktop Linux containers on Windows 11). **Not Linux-runtime tested** on a
systemd host, **not CI validated**, **not a production sign-off**.

---

## 1. Scope

M10.2a only: a backup must not start when it cannot finish safely, and must never
put the last recoverable copy at risk. M10.2b (schedule) and M10.2c (promotion)
are **not** implemented — see § 7.

## 2. What the preflight does

`scripts/backup-preflight.sh`, called by `scripts/backup-create.sh` **after** the
age-recipient preflight and **before** the `.lock`, `pg_dump`, any staging file
and any Docker call other than a read-only size query. Every path that creates a
backup ends in `backup-create.sh`, so deploy, update and future scheduled runs
inherit it (§ 3).

| # | Check | Implementation | On doubt |
|---|-------|----------------|----------|
| 1 | Destination exists / can be created | `mkdir -p "$DAILY_DIR"` | refuse `cannot create backup destination` |
| 2 | Destination writable by this operator | probe file created and removed | refuse `not writable` |
| 3 | Available bytes known | `df -Pk` on staging and destination, `min()` of both | refuse `cannot determine free space` |
| 4 | Staging and destination on one filesystem | `stat -c %d` equality | refuse `different filesystems` |
| 5 | Existing verified backups safe | newest **verified** set found newest-first with `backup-set.py verify` | refuse if `find`/`stat` fail; unverified leftovers are ignored, kept, and warned about |
| 6 | Database size known | `pg_database_size(current_database())` via `docker exec` (read-only) | refuse `cannot determine database size` |
| 7 | Reserve known | `BACKUP_MIN_FREE_BYTES`: env → `config.env` (read with `sed`, never sourced) → 512 MiB | refuse `malformed …` |

Estimate — conservative, **no compression ratio assumed**:

```
estimate = 2 × (database bytes + uploads bytes) + 1 MiB
usable   = available bytes − reserve
safe     = usable ≥ estimate
```

Factor 2: the plaintext payload tar (staging) and the encrypted archive
(`daily/`) coexist. The live database size is the upper bound for the
uncompressed dump staging; 1 MiB covers the separately encrypted `config.env`.
The check is two-staged: a cheap lower bound (newest verified archive + uploads)
refuses before any Docker call, then the real database size refines it.

Operator output (stdout, no secrets, keys or identities):

```
preflight: backup root      <root>
preflight: staging fs dev   <dev> (destination <dev>)
preflight: available        <bytes> B
preflight: estimated        <bytes> B (database … + uploads …, x2 peak, + 1 MiB config)
preflight: reserve          <bytes> B (<source>)
preflight: newest verified  <name> (<bytes> B, left untouched) | none
preflight: safe             yes|no
preflight: OK
```

On refusal: `PREFLIGHT REFUSED: <reason>` on stderr plus
"No dump was started, no lock taken, no backup published, no pruning done.", exit 1.

## 3. Integration point

`scripts/backup-create.sh` → `scripts/backup-preflight.sh` (before `mkdir
"$LOCK_DIR"` and before `pg_dump`); `scripts/deploy-backup.sh` and
`scripts/update-backup.sh` both call `backup-create.sh`, so pre-deploy, update
and any future timer run cannot bypass it. Two static tests assert the ordering
and both callers (`test_backup_create_runs_preflight_before_the_lock`,
`test_update_and_deploy_paths_reach_the_preflight`).

## 4. Files

* New: `scripts/backup-preflight.sh` (executable in git: `100755`),
  `scripts/systemd/pos-backup.service`, `scripts/systemd/pos-backup.timer`,
  this report.
* Modified: `scripts/backup-create.sh` (preflight call), `back/tests/test_backup_scripts.py`,
  `config.env.local.example` (`BACKUP_MIN_FREE_BYTES`),
  `M10_BACKUP_DR.md` (§ 1, § 6.1, § 6.2, § 7.1, § 10), `M10_DEVELOPMENT_READINESS_REPORT.md`
  (§ 6, § 6.1, § 7), `IMPLEMENTATION_ROADMAP.md`, `PENDING_DECISIONS.md`.

## 5. Tests

Command (repo root):

```bash
docker run --rm -e POS_REPO_ROOT=/repo -v "$PWD:/repo:ro" -w /repo/back \
  pos-back:latest python -m pytest tests/test_backup_status.py tests/test_backup_scripts.py -q
```

**84 passed, 3 skipped** (twice, 95.96 s and 74.81 s). Baseline before M10.2a was
72 passed, 3 skipped; the 3 skips are the git-worktree tests (no `git` in the
container) and were already skipped. No existing test was weakened; one test was
re-specified after the fix described in § 5.1.

New tests (12): sufficient space; insufficient space refuses **before any Docker
call**; unusable destination; unknown `df`; unknown database size; cross-filesystem
staging; unverified leftover ignored and kept; refusal leaves no lock, staging dir,
probe or artifact; refusal leaves the existing verified set byte-for-byte intact;
successful preflight keeps the five-artifact flow; preflight precedes lock and dump
(static); deploy/update reach the canonical path (static).

Other checks: `bash -n` clean on 10 scripts (`backup-preflight`, `backup-create`,
`update-backup`, `deploy-backup`, `backup-verify`, `backup-permissions`,
`backup-restore-drill`, `update-local`, `install-local`, `deploy-amvara9`);
`python -m py_compile tests/test_backup_scripts.py` clean; `docker compose …
config --quiet` clean for base, dev and prod overlays.

The full backend suite was **not** re-run: this change touches shell scripts and
tests only, no Python application code. Its last result (870 passed, 8 failed, 19
skipped, failures classified in `M10_DEVELOPMENT_READINESS_REPORT.md` § 4.2)
stands.

### 5.1 One behaviour corrected during the run

The first version refused when the *newest archive overall* was not a complete
set. That broke the existing retention contract, which deliberately seeds an
unverified newest archive: retention never counts or deletes unverified files.
The preflight now walks archives newest→oldest and protects the newest **verified**
set, ignoring (and keeping) unverified leftovers with a warning. The test that
had asserted the old behaviour was replaced by
`test_preflight_ignores_unverified_leftovers_and_keeps_them`.

## 6. Failure-injection evidence (live stack, no stubs)

`tmp/m102a-preflight-evidence.log` (not committed), real `df`, `stat`, `du`,
`docker exec`:

| Case | Injected condition | Result |
|------|--------------------|--------|
| A | Normal live stack | `available 26201141248 B`, `estimated 48878170 B` (database 23836351 B + uploads 78446 B), `reserve 536870912 B`, `safe yes`, exit 0 |
| B | `BACKUP_MIN_FREE_BYTES=999999999999999` | exit 1, `PREFLIGHT REFUSED: insufficient free space …`, printed before any Docker call; only the empty destination directory left, no file, no lock |
| C | `POSTGRES_CONTAINER=no-such-container` | exit 1, `cannot determine database size (docker/psql unavailable)` — fails closed on unknown capacity |
| D | tmpfs staging vs bind-mount destination inside `pos-back:latest` | exit 1, `staging (/tmpshm) and destination (/bind/backups/daily) are on different filesystems` |
| E | Real `backups/daily/*.tar.enc` hashes before/after every refused run | unchanged |

## 7. Not done (by scope and by blocker)

* **M10.2b — schedule.** `scripts/systemd/pos-backup.service` + `.timer` are
  templates only: nothing installs or enables them, the service has **no
  `[Install]`** section, and the 02:30 slot is provisional until **M10-01 (RPO)**
  is approved. Install/remove/diagnosis steps: `M10_BACKUP_DR.md` § 6.2.
  **Not tested** on a systemd Linux host — no such host is available here.
* **M10.2c — weekly/monthly promotion.** Design only (`M10_BACKUP_DR.md` § 7.1);
  activation waits for **M10-04** (retention and disk budget). No code written,
  so no retention value is hard-coded or claimed as approved.
* The preflight reports to the script's stdout and stderr, not to the `local_backup`
  capability payload. Wiring the refusal reason into the API is deliberately left
  with M10.2b/c when a schedule exists to report on.

## 8. Remaining limitations / blockers

1. **CI:** GitHub Actions still unavailable for `yashmagar02/pos` (HTTP 403 on
   actions permissions; newest run 2026-12-10). Nothing here is CI validated;
   administrator checklist in `M10_CI_RECOVERY_CHECKLIST.md`.
2. **No systemd/Linux host:** the units and the "runs at 02:30" behaviour are
   unproven. Container + real-filesystem evidence only.
3. **`age` present only in a container** (proven previously), not on the
   production host.
4. **Customer decisions open:** M10-01 (RPO/schedule), M10-02 (offsite), M10-03
   (key custody), M10-04 (retention/disk budget incl. the provisional 512 MiB
   reserve), M10-05 (drill owner).
5. **Estimate is a bound, not a measurement:** factor 2 and "database size =
   dump size" are deliberately conservative; no compression ratio is assumed. A
   future measurement could lower the reserve, never raise the risk.

**Production verdict: unchanged — NO-GO.**
