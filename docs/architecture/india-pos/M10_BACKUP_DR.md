# M10 - Backup and Disaster Recovery: Implementation Plan

**Status:** Partially implemented and hardened through M10.1.4.
**M10.1.1 (2026-12-11):** backup creation, verification, daily retention, honest
capability reporting and the fail-closed demo-reset guard.
**M10.1.2/M10.1.3/M10.1.4 (2026-12-14):** one shared five-artifact verifier used
by the API, pruning and CLI; complete-set retention eligibility; Linux
2750/0640 policy; canonical encrypted pre-deploy/update backups with fail-closed
Docker state detection; explicit age-recipient configuration; recorded-commit
drill. Evidence: `M10_1_1_COMPLETION_REPORT.md`, `M10_1_2_COMPLETION_REPORT.md`,
`M10_1_3_COMPLETION_REPORT.md`, `M10_1_4_COMPLETION_REPORT.md`.
A clean-host restore drill, offsite upload and weekly/monthly promotion are **not**
implemented (M10.3/M10.4b/M10.2c).
**M10.2a (2026-12-14):** disk-space preflight before lock/dump/staging, in the
canonical path, corrected in M10.2a.1 (three-copy peak), M10.2a.2 (measured
uploads archive, inode check, post-capture re-check) and M10.2a.3 (post-capture
tar-stream measurement and inode re-check); systemd unit templates prepared but
**not enabled**; weekly/monthly promotion designed, **not implemented**.
Evidence: `M10_2A_COMPLETION_REPORT.md`.
**Branch:** `india-pos-development`
**Depends on:** M7 (LAN deployment), M9 (offline queue semantics)
**Feeds:** M11 (security review), M12 (pilot packaging)
**Roadmap entry:** `IMPLEMENTATION_ROADMAP.md` § M10

---

## 1. The question M10 answers

> If this POS server's disk dies tonight, do we still have today's orders,
> payments, customers, inventory, product images and settings - and can we be
> selling again tomorrow morning?

Today the answer is **no**. That is the whole scope. Everything below is the
minimum needed to turn it into "yes, with a measured and drilled loss window".

---

## 2. Current state (verified in the repository, not assumed)

| Fact | Where | Consequence |
|------|-------|-------------|
| All business data lives in the PostgreSQL volume `pos_pgdata` | `docker-compose.yml` | Volume loss = total data loss |
| Product/provider/tenant images live in the host bind mount `./back/uploads` | `docker-compose.yml` | Disk loss = images gone even if the DB survives |
| Integration secrets (Stripe, Revolut, AEAT, TSE, SMTP) live in database columns | `back/app/models.py` | A DB dump contains live credentials; it must never leave the host unencrypted |
| `config.env` (DB password, `SECRET_KEY`, refresh key) is outside git and not backed up | repo root | A clean-host restore cannot start without it |
| **Resolved in M10.1.1:** backup creation, verification, daily retention and the reset guard exist | `scripts/backup-*.sh`, `scripts/backup-manifest.py` | Nothing to restore from only until the first scheduled run |
| **Resolved in M10.1.1:** `GET /system/capabilities` reports the real state | `back/app/main.py` (`_local_backup_status`) | `available` only with a verified archive; `unconfigured`/`stale`/`failed` otherwise |
| `remote_backup` is derived from `backup_s3_*` settings that do not exist in `settings.py` | `back/app/main.py` (~1211-1218) | Always `not_configured`; honest, but no offsite path exists |
| **Resolved in M10.1.1:** the demo-reset cron takes and verifies a backup first | `scripts/reset-demo-data-on-server.sh` | A failed backup now blocks the wipe (fail-closed, no bypass) |

**First principle for M10:** a backup that has not been restored is a hypothesis.
The deliverable is not a script, it is a *drill*.

---

## 3. Targets (proposal - needs written sign-off, see § 12)

| Target | Proposal | Why |
|--------|----------|-----|
| **RPO** (max data loss) | ≤ 24 h, with an extra run at day close | A pilot restaurant cannot afford WAL archiving complexity on day one. Day-close backup bounds the loss to the current shift, which is also the unit the shift report reconciles against |
| **RTO** (time to trade again) | ≤ 2 h on the same host, ≤ 4 h on a clean host | Restaurant opens with a paper fallback; two hours is defensible, four is the honest clean-host number |
| **Retention** | 14 daily, 8 weekly, 12 monthly | Covers "we noticed a problem a month later" without unbounded disk growth |
| **Verification** | Every archive listed and checksummed at write; one restore drill per month; restore before go-live | "Backup succeeded" must mean "restore would work" |

If the restaurant demands RPO < 1 h, the upgrade path is WAL archiving / PITR
(`archive_command` + `restore_command`), which is an explicit M10b decision, not
a silent omission. Do not promise a tighter RPO than the drill proves.

---

## 4. What is backed up (data inventory)

| Item | Source | Method | Restore target |
|------|--------|--------|----------------|
| Database (schema + rows, including payment ledger, orders, audit, print jobs, settings) | `pos-postgres` container | `pg_dump -Fc` streamed to the host | new/empty database |
| Uploads (tenant logo/header, product images, provider product images) | `./back/uploads` | `tar` of the directory (same archive) | same path |
| Runtime config (`config.env` or the generated equivalent) | host | encrypted separately, same key, different archive | repo root / install dir |
| Schema version | `schema_version` table | restored with the dump; checked after restore | - |
| **Not** backed up: browser IndexedDB queues | staff device | out of scope | day-close reconciliation + M9-ACC-02 procedure |
| **Not** backed up: Docker images / code | registry + git | re-pulled/re-cloned, not data | `scripts/deploy-*.sh` |

Note: staff passwords are bcrypt hashes and integration secrets are plaintext
columns in that dump. Encryption is therefore mandatory, not optional.

---

## 5. Archive format, encryption, integrity

Implemented layout (one run writes five files, all under `daily/`):

```
pos-backup-<host>-<YYYYMMDDTHHMMSSZ>.tar.enc          # pg_dump custom + uploads/ + MANIFEST.json
pos-backup-<host>-<YYYYMMDDTHHMMSSZ>.tar.enc.sha256   # sha256 of the encrypted payload
pos-backup-<host>-<YYYYMMDDTHHMMSSZ>.config.enc       # tar of config.env, encrypted separately
pos-backup-<host>-<YYYYMMDDTHHMMSSZ>.config.enc.sha256
pos-backup-<host>-<YYYYMMDDTHHMMSSZ>.manifest.json    # external sidecar, published last
```

* `MANIFEST.json` **inside** the payload: `backup_version: 2`, creation time,
  host name, commit, `schema_version`, `pg_dump_format`, `payload_members`,
  uploads `file_count`/`byte_size`, and `counts` for `order`, `orderitem`,
  `order_payment`, `product`, `user`, `reservation`, `waiting_list_entry`,
  `print_job`, `order_change_event`, `tenant_activity_event`. Counts are whole
  database counts (never filtered to tenant 1) and are produced by
  `scripts/backup-manifest-counts.sql`; a SQL error aborts the run.
* The internal manifest **never contains a hash of its own archive** (that is
  circular and could never verify). All hashes live in the external sidecar:
  `payload{file,sha256,plain_sha256,byte_size,encryption}` and the same block
  for `config`, plus `created_at`/`hostname`/`commit`/`schema_version`/`counts`
  copied from the internal manifest. `scripts/backup-manifest.py compare` checks
  the two agree.
* **Encryption:** `age` or GnuPG only. No OpenSSL fallback and no unencrypted
  archive exists in the code path at all. If the method or recipient is
  unavailable the run fails **before** publishing anything.
  `BACKUP_ENCRYPTION=auto|age|gpg`. The age recipient is resolved in this order
  (first set wins) and read with `sed`, never by sourcing the config:
  `BACKUP_AGE_RECIPIENT_FILE` → `AGE_PUBLIC_KEY` (environment) →
  `AGE_PUBLIC_KEY` in `config.env` → the legacy `<backup_root>/age-recipient.txt`.
  A malformed `age1...` value aborts. `AGE_PUBLIC_KEY` in `config.env` is the
  documented contract; GnuPG uses `BACKUP_GPG_RECIPIENT`.
* **Key custody:** the recipient public key lives on the server; the private key
  never does. `scripts/backup-verify.sh --full` reads
  `BACKUP_AGE_IDENTITY_FILE` (default `$HOME/.pos-backup/age-identity.txt`,
  outside the repository and the backup root). The operator holds the private
  key offline (and a second copy in the restaurant's safe / password manager).
  Losing the key means losing every backup - this is stated in the runbook, and
  the key is included in the drill.
* **Verification:** the complete-set rule is defined once in
  `back/app/backup_set.py` (stdlib only, no decryption, incremental hashing) and
  used by the API status, the pruning step and `scripts/backup-set.py`. A set is
  complete only when all five artifacts exist and agree: payload, payload
  `.sha256`, encrypted config, config `.sha256`, and the sidecar manifest.
* **Checksum:** SHA-256 of each encrypted artifact in its `.sha256` file and in
  the sidecar, verified before any decryption. `plain_sha256` binds the
  decrypted tar, so a swapped archive with a matching outer file cannot pass.
* **Compression:** inside `pg_dump -Fc` and tar; no extra layer needed.
* **Publication:** everything is staged under `<backup_root>/.staging-*` with
  `umask 077`, moved into `daily/` with same-filesystem `mv`, and the sidecar is
  moved last - a sidecar therefore means a complete set. Failures leave the
  previous good archive untouched.
* **Concurrency:** an atomic `mkdir <backup_root>/.lock` serialises runs (no
  `flock` dependency; Git Bash lacks it). A crashed run leaves the lock behind
  and the next run refuses with the exact command to clear it.

### 5.1 Host path, container path, keys

| Item | Value |
|------|-------|
| Host backup root | `<repo>/backups` (git-ignored). Linux policy: operator-owned, group = backend GID (`DOCKER_GID`), directories `2750` setgid, artifacts `0640`. Applied by `install-local.sh`, `scripts/backup-create.sh`, `scripts/deploy-backup.sh` and `scripts/update-backup.sh` via `scripts/backup-permissions.sh`; staging stays `0700` |
| Container path | `/backups`, mounted **read-only** from `./backups` on the `back` service |
| API env | `BACKUP_ROOT=/backups` |
| Creation | host only (`scripts/backup-create.sh`), never from an HTTP request |
| Public key / recipient | `AGE_PUBLIC_KEY` in `config.env` (or `BACKUP_AGE_RECIPIENT_FILE` / legacy `<backup_root>/age-recipient.txt`), or `BACKUP_GPG_RECIPIENT` |
| Private key | operator-side only: `BACKUP_AGE_IDENTITY_FILE` (default `$HOME/.pos-backup/age-identity.txt`, outside the repository and the backup root) or a gpg secret key |
| Runtime config source | `BACKUP_CONFIG_FILE` (default `<repo>/config.env`); missing file fails the run |

### 5.1 Host path, container path, keys

The API container cannot write backups, cannot read the private key, and only
needs the sidecar + archive bytes to answer `local_backup`. This was exercised
with the real service identity (`1000:1000`) on a Linux filesystem
(`M10_1_2_COMPLETION_REPORT.md` §4) and against the live Compose service.

The demo-reset guard (`scripts/reset-demo-data-on-server.sh`) uses normal
verification by default (no key on the server); `BACKUP_GUARD_FULL=1` makes it
decrypt as well, which requires the operator key to be present for that job.

---

## 6. Scheduling and ordering

| When | What | Notes |
|------|------|-------|
| Nightly 02:00 (host local) | Full backup + verify | Same pattern as the existing daily demo-reset cron |
| On day close | Full backup + verify | Bounds RPO to the shift the staff just closed |
| Before any destructive operation | Full backup, must succeed first | **Especially the existing demo-data reset cron: it must not run if the preceding backup failed** |
| Weekly (Sunday) | Verify every retained archive + promote one to `weekly/` | catches silent corruption/truncation |
| Monthly | Restore drill into a scratch database | see § 8 |
| Every WAN return with a pending upload | Upload the queued encrypted archive | reuses `back/wan_probe.py`, no second detector |

Mechanism: a single idempotent shell script (`scripts/backup-create.sh` +
`scripts/backup-verify.sh`) run by host cron/systemd timer, using
`docker exec pos-postgres pg_dump` so the client version always matches the
server (PostgreSQL 18) and no extra image is built. No long-running HTTP task.

**Pre-deploy/update path (M10.1.2/M10.1.4).** `scripts/deploy-backup.sh` (used by
`scripts/deploy-amvara9.sh` and `scripts/update-backup.sh` from
`update-local.sh`) classifies the database state as `RUNNING`,
`EXISTING_STOPPED`, `EXISTING_VOLUME`, `ABSENT` or `UNKNOWN`. Only `RUNNING`
creates a verified set; `EXISTING_STOPPED`/`EXISTING_VOLUME` abort; only `ABSENT`
(after Docker/Compose positively answered) allows the virgin-install path; any
Docker error, invalid Compose config or ambiguous output is `UNKNOWN` and aborts.
There is no plaintext SQL fallback anywhere.

### 6.1 Disk-space preflight (M10.2a.3 — implemented, locally tested)

`scripts/backup-preflight.sh` runs inside `scripts/backup-create.sh` **before the
lock, before `pg_dump`, before any staging file or Docker call other than a
read-only size query**, and again as `--stage-check` right before the payload tar,
so every path that creates a backup (deploy, update, schedule) inherits it. It
refuses — exit 1, message on stderr, nothing written — when:

| Check | How | Refusal |
|-------|-----|---------|
| Destination creatable and writable | `mkdir -p` + a probe file that is removed | `cannot create backup destination` / `not writable` |
| Staging directory exists and is writable | `BACKUP_STAGING_DIR` must exist; a probe file is written there | `staging directory does not exist` / `staging directory is not writable` |
| Free space known | `df -Pk` on staging and destination | `cannot determine free space` |
| Same filesystem | `stat -c %d` on both | `different filesystems` |
| Uploads measurable | `du -sb` (apparent, reported), `du -s --block-size=1` (extracted cost), `tar -C <parent> -cf - <dir> \| wc -c` (archive cost), `find \| wc -l` (entries); missing dir = unknown, never zero | `uploads directory is missing` / `cannot determine uploads size` / `cannot determine uploads disk usage` / `cannot measure the uploads archive` |
| Free inodes known and sufficient | `df -Pi` on the staging filesystem ≥ `uploads entries + 16` | `cannot determine free inodes (filesystem does not report them)` / `insufficient free inodes` |
| Existing archives listable | `find` over `daily/`; the newest **verified** set is reported, never used for capacity | `cannot list existing backups` |
| Database size known | `pg_database_size(current_database())` via `docker exec`, read-only | `cannot determine database size` |
| Reserve known | `BACKUP_MIN_FREE_BYTES` (env → config file → 512 MiB) | `malformed BACKUP_MIN_FREE_BYTES` |
| Payload still fits after capture | `--stage-check <payload>`: same tar binary/options/member list as `backup-create.sh` (`tar -C <payload> -cf - pg_dump.custom uploads MANIFEST.json \| wc -c`), then `free − reserve ≥ 2 × staged tar + 2 MiB`; 16 free inodes still required for the archive/checksum/config/sidecar files still to be created | `staged payload no longer fits` / `cannot measure the staged payload archive` (nothing published, staged files removed) |
| Post-capture inodes known and sufficient | `df -Pi` on the staging directory after capture ≥ `16` for the payload tar, ciphertext, both checksums, config dir/env/plain tar/ciphertext/checksum and sidecar | `cannot determine free inodes after capture (filesystem does not report them)` / `insufficient free inodes after capture` |

**Peak storage of the current implementation.** `backup-create.sh` keeps these
files in one staging directory (`BACKUP_STAGING_DIR`, default the backup root)
on the same filesystem as the destination:

| Stage | Files present in staging |
|-------|--------------------------|
| after `pg_dump` + uploads | `payload/pg_dump.custom` + extracted `payload/uploads` = D + U<sub>disk</sub> |
| after `tar` | + `<archive>.plain.tar` = D + U<sub>tar</sub> |
| during `age` | + `<archive>.tar.enc` being written = D + U<sub>tar</sub> |
| after `rm` of the plain tar | payload + ciphertext, then config staged and encrypted |

The three copies are all present when `age` finishes. The dump appears three times;
the uploads appear once as extracted files and twice inside the archives:

```
D_est    = pg_database_size + 25% margin
U_tar    = measured tar stream size (headers, padding, PAX, directory entries)
U_disk   = measured `du -s --block-size=1` of the uploads tree
estimate = 3 x D_est + 2 x U_tar + U_disk + 2 MiB
usable   = available bytes - reserve
safe     = usable >= estimate
```

* `D_est`: `pg_database_size()` is the on-disk database footprint. `pg_dump -Fc`
  compresses, so in practice the dump is far smaller (live measurement:
  23,836,351 B database → 461,557 B compressed, 543,233 B with `-Z 0`). The 25%
  margin covers per-object headers, catalogs and poorly compressible data. It is
  a **deliberate margin, not a proven mathematical upper bound**.
* `U_tar` **is measured, not modelled.** `du -sb` reports file content, but the
  archive also carries a 512-byte header per entry, padding per file, long-name/
  PAX blocks and directory entries. On a 5,000-file, one-byte fixture `du -sb`
  reported 5,000 B while the tar was 5,130,240 B (§ 6.1 evidence in
  `M10_2A_COMPLETION_REPORT.md`). Cost: one extra read of the uploads tree into
  `wc -c`, no staging file and no Docker call.
* `U_disk`: what the extracted copy really occupies (block-rounded), i.e. what
  staging pays.
* `2 MiB`: `MANIFEST.json`, the sidecar, checksums, `config.env` plus its
  plaintext tar and ciphertext, and tar end-of-archive blocks.
* **Inodes:** extraction recreates every uploads entry, so `df -Pi` free inodes
  must cover `uploads entries + 16` (staging dir, lock dir, five published
  artifacts, config staging). A filesystem that reports no inode data (`-`, e.g.
  a Windows/CIFS share) fails closed.
* **No compression ratio is assumed anywhere.**

Three-stage refusal, in this order:

1. **Uploads-only floor** `2 x U_tar + U_disk + 2 MiB`, before any Docker call. It
   is a strict subset of the full estimate (the dump term is ≥ 0), so it never
   refuses a run the full model would allow, and it saves the database query when
   the uploads alone cannot fit.
2. **Full estimate** with the live database size.
3. **Post-capture re-check** after the uploads are extracted: the actually
   captured staged payload's tar stream is measured with the same tar binary,
   options and member list as `backup-create.sh`, and must leave room for
   `2 × staged tar + 2 MiB`; free inodes must also cover the 16 archive,
   checksum, configuration and sidecar entries still to be created. Unknown
   tar or inode results refuse. Uploads are not an immutable snapshot, so the
   captured payload is validated rather than assuming the source tree stayed
   unchanged; on failure the staged files are removed and nothing is published.

The previous formulas were `2 x (D + U) + 1 MiB` (M10.2a: understated the peak by
one copy) and `3 x (D_est + du -sb U) + 2 MiB` (M10.2a.1: ignored tar overhead and
inodes); the previous post-capture check used `2 x du -sB1 staged payload + 2
MiB` (M10.2a.2: ignored tar headers at the second stage). The M10.2a.1 formula
also used the newest encrypted archive as an early lower bound, which is not a
bound: `age` output is smaller than the plaintext tar, and the archive of an
older database says nothing about the next dump. The newest verified set is now
only reported.

Output (stdout) is `backup root`, `staging fs dev`, `available`, `database`,
`uploads` (apparent / on disk / entries / archive), `inodes`, `estimated`,
`reserve`, `newest verified`, `safe yes|no`; it prints no secret, key or identity
material. The stage check prints `staged payload` (B on disk), `staged archive`,
`remaining need`, `available`, `inodes` (free and needed), `reserve`, `safe`.

A refused run leaves **no lock, no staging dir, no artifact, no pruning** and does
not touch the newest verified archive. Changing the reserve is a config change
(`BACKUP_MIN_FREE_BYTES` in `config.env`), documented in
`config.env.local.example`.

Evidence (see `M10_2A_COMPLETION_REPORT.md` § 6): the peak the real
`backup-create.sh` + real `age` reached on a measured run is 3.0 x (D + U), below
the printed estimate and above what the old 2x formula allowed; on a 3,000-file
tiny-file tree the peak was 24,907,776 B against a 28,499,968 B estimate and a
9,970,472 B a.1 allowance; a real ENOSPC and a shrunk-disk re-check both leave no
lock, no staging and nothing published. On a real 3,000-file, 4,096-byte-block
fixture on tmpfs with GNU tar 1.35, `du -s --block-size=1` was 12,296,192 B
while the tar stream was 13,834,240 B: the old post-capture `du` formula needed
26,689,536 B, the corrected tar-stream formula needs 29,765,632 B, and a real
stage-check reported 994,212 free inodes against 16 needed (`safe yes`).

### 6.2 systemd schedule (M10.2b — assets prepared, NOT enabled)

`scripts/systemd/pos-backup.service` (Type=oneshot) and
`scripts/systemd/pos-backup.timer` (02:30 host-local, `RandomizedDelaySec=600`,
`Persistent=true`) exist as templates. **Nothing in this repository installs or
enables them**, there is no installer script to run by accident, and the
schedule time is provisional: it must match the RPO the customer approves as
M10-01. Retention numbers stay provisional until M10-04.

Duplicate runs: `backup-create.sh` takes the atomic `.lock` directory, so an
overlapping timer/manual/deploy run is refused rather than queued. No `flock`
dependency is added.

Install (operator, on the Linux host, after M10-01/M10-04 are approved):

```bash
sed -e "s|__POS_REPO__|$PWD|g" -e "s|__POS_BACKUP_USER__|pos-backup|g" \
  scripts/systemd/pos-backup.service > /etc/systemd/system/pos-backup.service
install -m 0644 scripts/systemd/pos-backup.timer /etc/systemd/system/pos-backup.timer
systemctl daemon-reload
systemctl enable --now pos-backup.timer    # the service has no [Install]: never boot-run
```

Diagnosis and observability: `systemctl list-timers pos-backup.timer`,
`systemctl status pos-backup.service`, `systemctl --failed`,
`journalctl -u pos-backup.service -n 100 --no-pager` (stdout/stderr are journal
only, so no log file has to be rotated), plus the existing `backup-status`
API/admin card for staleness. The unit passes no `--result-file`: the result of a
scheduled run is the verified five-file set in `backups/daily/` and the journal.

Remove: `systemctl disable --now pos-backup.timer` then delete both unit files
and `systemctl daemon-reload`. `/etc/default` is not used.

**Provisioning audit (what the service account needs before enable — M10.2b).**
Checked in the repository; to be executed and recorded on the real host:

| Requirement | Why | How to verify |
|-------------|-----|---------------|
| `pos-backup` user/group exists, no login shell needed | `User=` | `id pos-backup` |
| Member of the `docker` group (or equivalent socket access) | `docker exec` for `pg_database_size`, `pg_dump`, `pg_restore --list`, uploads `tar` | `sudo -u pos-backup docker ps` |
| Read access to `config.env` (`AGE_PUBLIC_KEY`, `BACKUP_*`) | recipient + reserve | `sudo -u pos-backup test -r <repo>/config.env` |
| Read access to `back/uploads` | payload source | `sudo -u pos-backup du -sb <repo>/back/uploads` |
| Owns/`rwx` on the backup root **and** the staging dir | lock, `.staging-*`, `daily/` | `sudo -u pos-backup touch <backup_root>/.probe` |
| WorkingDirectory readable by the account | relative `scripts/…` paths are not used, but the repo tree is read | `sudo -u pos-backup test -r <repo>/scripts/backup-create.sh` |
| No `--result-file` needed | avoid a dependency on a repo `tmp/` the account may not own | unit has none |
| `TimeoutStartSec=2h` covers a large dump on slow storage | oneshot killed otherwise | review against real dump time |
| `Requires=/After=docker.service` present | database must be up | `systemctl cat pos-backup.service` |
| Journald retains the run | `journalctl` evidence | `journalctl -u pos-backup.service` after the first manual run |
| **No private age identity on this host** | compromise of the backup host must not decrypt backups | `grep -R "AGE-SECRET-KEY" <repo>` returns nothing; identity lives off-host (M10-03) |

The service account must be operationally provisioned and one run executed
**manually** (`sudo systemctl start pos-backup.service`) with its journal reviewed
before the timer is enabled. `pos-backup.timer` stays disabled until M10-01 is
approved and a real systemd host exists.

**Not tested:** systemd execution of these units (no systemd Linux host available;
Docker Desktop Linux containers only) — *Not tested*, no runtime acceptance claimed.
The same applies to the provisioning table above: it is a repository-side audit,
not a host acceptance.


---

## 7. Retention and offsite copy

* Layout: `<backup_root>/daily/`, `weekly/`, `monthly/`, `pending-upload/`.
* **Implemented (M10.1.2):** daily tier only, keep 14 (`BACKUP_RETENTION_DAILY`).
  Pruning lists by modification time and only counts/removes **complete verified
  sets** (the shared `backup_set.verify_set` rule: all five artifacts present and
  consistent). It never removes the newest verified set, and a failed new run
  never reaches pruning. Checksum-only eligibility is obsolete.
* Deletion rule: an archive is deleted only when a **newer verified** archive of
  the same tier exists. Never delete the newest verified archive of any tier.
* The last N archives are kept regardless of age, so a restaurant closed for a
  week still has history.
* **Offsite:** the same encrypted archive is copied, never re-created (one
  backup system, one format). Destination is configurable (S3-compatible
  endpoint, or an operator-mounted path). When the WAN is down the archive waits
  in `pending-upload/`; a backlog older than 3 days is a warning in the status
  endpoint and the admin UI, not a silent queue.
* **Disk-full guard (M10.2a.3, implemented):** `scripts/backup-preflight.sh` (§ 6.1)
  refuses a run that cannot fit before the lock and the dump, checks free inodes
  for the extracted uploads, and re-checks the staged payload's actual tar stream
  and post-capture free inodes before the payload tar; the last verified archive
  is never at risk from an out-of-space run.

### 7.1 Weekly/monthly promotion design (M10.2c — designed, not implemented)

Not built yet; the contract below is what M10.2c must implement, using the same
shared verifier as retention (`back/app/backup_set.py`) and the CLI wrapper
`scripts/backup-set.py verify`. Retention numbers stay provisional until M10-04.

1. **Eligibility:** only a set that `verify_set` calls complete (all five
   artifacts, checksums consistent, sidecar describes the archive) may be
   promoted. An incomplete or unverified set is reported, never copied.
2. **Selection:** the newest eligible daily set of the ISO week/month that has no
   `weekly/`/`monthly/` successor yet. Idempotent: re-running the same day
   promotes nothing twice.
3. **Atomic publish:** copy the five artifacts into the tier directory under a
   temporary base name, verify the **destination** with `backup-set.py verify`,
   then publish the sidecar/manifest last and rename into the final base name.
   A half-copied set never carries a valid manifest, so it is never counted.
4. **Source preservation:** the daily copy is deleted only by normal daily
   retention, never because a promotion was attempted; a failed promotion leaves
   the daily set untouched.
5. **Same vs cross filesystem:** `stat -c %d` on source and destination. Same
   device: rename/copy into `.staging-*` then rename. Different device: copy,
   `fsync`-equivalent flush via `sync` on the staged files, verify, then rename —
   no partial set is ever renamed into place.
6. **Never prune the newest verified set of any tier**, including under a
   misconfigured retention value.
7. **Configuration:** `BACKUP_RETENTION_WEEKLY`, `BACKUP_RETENTION_MONTHLY`
   (defaults 8/12), explicit and documented; activation requires M10-04.
8. **Disk space:** promotion must extend the M10.2a preflight estimate with the
   destination copy it writes (the current estimate covers the create path only,
   where staging and destination are the same filesystem).

---

## 8. Verification and the restore drill

**At write:** dump exits 0, `pg_restore --list` parses the archive, tar test
passes, checksum written, manifest sidecar written. Any failure marks the run
`failed` and leaves the previous good archive untouched.

**`backup-verify.sh --full` is not a restore.** It verifies the encrypted
checksum first, then decrypts, matches `payload.plain_sha256`, tests both tars,
compares the internal manifest with the sidecar and runs `pg_restore --list`.
The restore itself is the drill below (M10.4); the help text and output say so.

**At rest:** periodic checksum of every retained archive (M10.2).

**Monthly drill (the real proof), into a scratch database on the same host.**
This is implemented as `scripts/backup-restore-drill.sh` (M10.4a) and executed
once; `M10_RESTORE_RUNBOOK.md` is the procedure and `M10_DRILL_REPORT.md` holds
the measured result. The drill:

1. Verifies the newest daily archive normally and with `--full`.
2. Starts a **separate** PostgreSQL 18 container on its own network/volume
   (no host-published database port), decrypts and `pg_restore`s into it with
   `--exit-on-error --single-transaction`, and compares the restored schema
   version with the manifest. It never restores over `pos-postgres`.
3. Compares the ten `backup-manifest-counts.sql` counts against the manifest.
4. Compares `SUM(amount_cents)` of the payment ledger for the newest closed day
   against the application's own `GET /reports/sales` payment totals, using
   identical predicates. There is no stored day-close table, so the app report is
   the single authoritative aggregate; the runbook says so.
5. Confirms every checked sequence is at or ahead of its table's maximum id
   (numbering is not reused).
6. Restores uploads, matches count/bytes, and fetches three restored files back
   through the started backend, comparing bytes. Referenced-file presence is
   checked, and reported as a limitation when the dataset references none.
7. Builds the backend from a **detached worktree at the commit recorded in the
   archive** (`scripts/git-worktree-at-commit.sh`, fails if that commit is
   unavailable), starts it against the restored DB and uploads, checks
   `/health`, `/health/db`, a public read-only endpoint and an authenticated
   login, and confirms startup did not change the schema.
8. Records per-stage timings (`preflight`, `source-build`, `provisioning`,
   `decrypt`, `db-restore`, `uploads`, `config`, `startup`, `other`, `total`)
   with a reconciliation line (categories + other = total), removes all scratch
   resources and plaintext, and re-checks the source archive hash.

**Clean-host drill (quarterly, at the pilot site) — M10.4b:** the same procedure
on a machine with no prior data, plus the repo checkout, `config.env` restore,
container start and a login. This is the only drill that proves RTO.

A drill that fails is a **finding**, not a retry-until-green event. A backup
that did not verify is reported as failed - never as "best effort".

---

## 9. Minimal API and UI surface

| Surface | Content | Why minimal |
|---------|---------|-------------|
| `GET /system/backup/status` (owner permission) | last attempt (time, result, reason), last verified archive (time, size, age), counts per tier, offsite backlog count/oldest, disk free | Read-only, no secrets, no paths outside a sanitized name |
| `GET /system/capabilities` fix | `local_backup` must reflect the status endpoint (e.g. `available` only when a verified archive exists, else `unconfigured`/`stale`), `remote_backup` stays `not_configured` until a destination is configured | Stops the document lying to staff and acceptance packs |
| Admin UI | small status card on the system/settings screen: last backup age, offsite state, "restore procedure" link | One card, no restore button in the browser |
| **Not built** | HTTP trigger endpoint, browser restore, multi-tenant backup browsing | Long tasks do not belong in a request; restore is an operator action |

Status reads the sidecar files, not a new table - **no migration in M10**.

---

## 10. Phased delivery

| Phase | Deliverable | Acceptance |
|-------|-------------|------------|
| **M10.1** | `scripts/backup-create.sh` (dump + uploads + manifest + checksum, no encryption yet), `scripts/backup-verify.sh`, status endpoint, capability honesty fix | Two consecutive runs produce two parseable archives; verify fails on a truncated file; capabilities never claim a backup that does not exist |
| **M10.1.1** | Correctness and safety patch: path visibility (`./backups:/backups:ro` + `BACKUP_ROOT`), real schema counts, age/gpg-only encryption with separately encrypted config, non-circular sidecar hashes, cwd-independent verification, incremental status hashing, fail-closed demo-reset guard, real tests | Two runs verify normal + full from any cwd; tampered/truncated/missing-sidecar archives rejected; no plaintext config in the backup root; reset blocked on any backup failure |
| **M10.1.2** | Shared five-artifact verifier (`back/app/backup_set.py`) used by API status, pruning and CLI; complete-set retention eligibility; Linux `2750`/`0640` policy library; canonical encrypted pre-deploy backup; recorded-commit drill with timing reconciliation | Missing/corrupt artifact → `failed`; pruning never deletes the newest verified set; backend UID can read but not write; deploy never writes plaintext SQL |
| **M10.1.3** | `update-local.sh` moved to the canonical encrypted path (no plaintext fallback); Docker state detection includes stopped containers and data volumes; Linux UID acceptance test | Update aborts before checkout on any backup failure; ambiguous DB state fails closed |
| **M10.1.4** | `AGE_PUBLIC_KEY` in `config.env` is the authoritative recipient; explicit `UNKNOWN` Docker state model; exact archive path returned by `--result-file`; `scripts/update-backup.sh`; non-Linux/host runtime acceptance against the live Compose service | Malformed/missing key fails before work; every Docker error aborts; no legacy SQL is ever created |
| **M10.2** | Disk-space preflight and safe full-disk behaviour (refuse a run that cannot fit, no partial archive), backup schedule/timer install doc, weekly and monthly retention promotion with verification | A run that cannot fit fails loudly and leaves the last good archive; scheduled runs are installed and observable; promotion keeps the newest verified archive per tier |
| ↳ **M10.2a** | `scripts/backup-preflight.sh` in the canonical create path; reserve configurable via `BACKUP_MIN_FREE_BYTES`; measured uploads archive + on-disk cost; inode preflight; post-capture `--stage-check` measuring the staged tar stream and re-checking inodes; fail-closed on unknown capacity/permissions/filesystem/inodes | **Implemented, locally tested** (115 passed / 3 skipped; live failure injection, measured tiny-file/block-aligned tar and peak) — see `M10_2A_COMPLETION_REPORT.md` |
| ↳ **M10.2b** | `scripts/systemd/pos-backup.service` + `.timer` templates, install/remove/diagnosis docs | **Assets prepared, not enabled, not tested** — blocked on M10-01 (RPO) and a systemd Linux host |
| ↳ **M10.2c** | Weekly/monthly promotion contract (§ 7.1) | **Designed, not implemented** — blocked on M10-04 (retention/disk budget) |
| **M10.3** | Offsite destination, WAN-return upload queue, backlog-age warnings, status/API/admin visibility | Airlines-mode test: stop the destination, create two archives, restore it, both upload; backlog warning appears after the threshold |
| **M10.4a** | `scripts/backup-restore-drill.sh`, `M10_RESTORE_RUNBOOK.md`, one executed drill on the local stack, measured timings and Linux permission evidence — **delivered** (see `M10_DRILL_REPORT.md`) | Drill restores into a scratch DB, matches manifest counts and a closed-day total, starts the backend, and is recorded with duration |
| **M10.4b** | Clean-host drill at the pilot site: fresh checkout, images, config, login, measured RTO | Same evidence on a machine with no prior data |

M10 is "done" only after M10.4b plus the automated regression gates. Until then
the roadmap row stays "in progress", not "delivered". M10.4a proves local restore
correctness only; it is not production readiness.

---

## 11. Non-goals (explicit)

* No cloud dependency: restore must work with no internet.
* No PITR/WAL by default (documented upgrade path only).
* No browser-side backup of `pos_offline_v1` queues.
* No backup stored only on the same physical disk.
* No silent "best effort" results, no auto-retry that hides a failure.
* No new Python dependency for encryption; no new Docker image for `pg_dump`.
* No restore feature in the admin UI.
* No change to GST/Razorpay behaviour or money semantics.

---

## 12. Risks

| Risk | Severity | Mitigation |
|------|----------|------------|
| Encryption key lost or held only on the server | Critical (unrecoverable) | Two offline copies, key custody in the runbook, key tested in every drill |
| Backups silently failing for weeks | High | Status card + stale threshold + weekly verify + failed run never overwrites the last good archive |
| Dump contains live integration secrets | High | AEAD encryption, key off-server, archive never in git or a support bundle |
| Backup window overlaps trading and slows the till | Medium | Nightly + day-close schedule, `pg_dump` on a read-only snapshot, accept a short write slowdown |
| Offsite backlog grows while the WAN is down | Medium | Bounded queue, age warning, local retention independent of upload |
| Restore drill never actually run | High | Drill is the phase acceptance, not an optional extra |
| Demo-reset cron wipes data before a backup exists | High | Ordering rule + guard in the cron wrapper |
| Restored host runs old code against a new schema | Medium | Manifest records commit and schema version; deploy script runs migrations before start |

---

## 13. Open decisions (to record in `PENDING_DECISIONS.md`)

| ID | Decision | Owner |
|----|----------|-------|
| M10-01 | Accept RPO ≤ 24 h + day-close, or require PITR (< 1 h) | Restaurant + product owner |
| M10-02 | Offsite destination (S3-compatible endpoint, operator NAS, or none for pilot) and who holds the credentials | Restaurant |
| M10-03 | Backup key custody: who holds the private key, how it is rotated, what happens on staff turnover | Restaurant + product owner |
| M10-04 | Minimum retention (proposal 14/8/12) and the disk budget it implies | Restaurant |
| M10-05 | Who runs the monthly drill and signs the drill report | Restaurant + dev team |

---

## 14. Test plan (what M10 will prove automatically)

| Test | Type | Asserts |
|------|------|---------|
| `test_backup_status.py` | pytest, tmp dirs + fake sidecars | status tolerates missing/partial/corrupt manifests; `available` requires the complete five-artifact set; never reports a verified archive that is absent; sanitizes names |
| `test_backup_scripts.py` (retention matrix) | pytest + bash stubs | pruning counts only complete verified sets, keeps the newest verified set, and skips pruning after a failed run |
| `test_backup_scripts.py` (deploy matrix) | pytest + Docker/Compose stubs | RUNNING creates and verifies; STOPPED/VOLUME abort; daemon/config/`ps`/`ps -a`/volume errors and ambiguous output are UNKNOWN and abort; virgin only on positive ABSENT |
| `test_backup_scripts.py` (age config) | pytest + age stub | `AGE_PUBLIC_KEY` in the config selects age; missing or malformed recipient fails before work; legacy recipient file still works |
| `backup-create.sh` self-check | shell, run in CI with a scratch DB | archive parses, manifest counts > 0, checksum matches |
| `backup-restore-drill.sh` | manual on the local stack; fail-closed cases in `test_backup_scripts.py` | restore into a scratch DB reproduces manifest counts and a closed-day total; refuses to start Docker on a bad archive, checksum or missing key |
| Capability honesty | pytest | `local_backup` state matches the status source of truth |

No Docker-heavy CI job is added for this; the container-based restore drill is
manual evidence, like the physical acceptance runs in M9.2.1.

---

## 15. Evidence expected from M10.4

**M10.4a (delivered):** `M10_DRILL_REPORT.md` records date and host, the exact
archive name/size/SHA-256, decrypt time, restore time, the row-count comparison
table, the closed-day financial comparison, the sequence check, upload
spot-checks, startup health, Linux permission evidence and the measured timings.
This plan file is the intent; that report is the proof for local restore.

**M10.4b (outstanding):** the same evidence from a clean host with no prior
checkout, images or config, plus the measured RTO. Screenshots or terminal
captures are attached to the pilot acceptance pack. Production stays blocked
until M10.4b and the automated regression gates are demonstrated.
