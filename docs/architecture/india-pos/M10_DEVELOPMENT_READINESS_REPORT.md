# M10 Development-Readiness Report

**Date:** 2026-12-14 (IST)
**Branch:** `india-pos-development`
**Head at time of first publication:** `3c099eead94bae9aaddc81238ad95e6fbb095bfd`
**Corrective patch:** the commit that adds §8 (see §1)
**Freeze:** 2026-12-16
**Scope:** M10.1.x backup/restore hardening, M10 documentation reconciliation
and an honest readiness statement. **M10.2, M10.3 and M10.4b are out of scope**
and were not implemented.

Status vocabulary used here: *Implemented*, *Locally tested*, *Linux runtime
tested*, *CI validated*, *Simulated*, *Not tested*, *Blocked*. No item in this
report is *CI validated*, and nothing here is a production sign-off.

---

## 1. Commits

| Commit | Subject | Contents |
|--------|---------|----------|
| `c402aa0d4` | M10.1.2: complete backup-set integrity and Linux access hardening | shared five-artifact verifier, complete-set retention, `2750`/`0640` policy, encrypted pre-deploy backup, recorded-commit drill, timing reconciliation |
| `062028e06` | M10.1.3: harden backup paths and Linux access | `update-local.sh` canonical path, stopped-container/volume detection, Linux UID acceptance test |
| `be118221d` | M10.1.4: harden backup recipient, docker state and update path | age recipient contract, explicit Docker state model, `--result-file`, `scripts/update-backup.sh`, legacy SQL reporting |
| `6f5180052` | docs: reconcile M10 implementation and acceptance status | the three completion reports, DR/runbook/roadmap/decisions, CI recovery checklist, first version of this report |
| *this commit* | fix: harden the update-backup contract and preflight the age recipient | stdout/stderr contract of `scripts/update-backup.sh`, real-age recipient preflight, 4 regression tests, this report |

All of them are pushed on `india-pos-development`. No history was rewritten and
no published commit amended.

---

## 2. What changed (plain terms)

1. **One definition of a valid backup.** `back/app/backup_set.py` decides what a
   complete set is (payload, payload checksum, encrypted config, config
   checksum, manifest). The API status, the pruning step and the CLI all use it,
   so they can no longer disagree.
2. **Retention only counts real backups.** Pruning deletes only complete,
   verified sets, never the newest one, and never runs after a failed creation.
3. **Deploy and update cannot start without a verified backup.** Both create the
   same canonical encrypted set. If the database state is not positively
   `RUNNING` (or positively `ABSENT` for a virgin install), the deploy aborts.
4. **Encryption cannot silently disappear.** `AGE_PUBLIC_KEY` in `config.env` is
   the documented recipient and is read with `sed`, never sourced. A missing key
   fails before any dump, and a malformed one is rejected by a **real age
   preflight** before the lock, the dump or any Docker call. The plaintext-SQL
   fallback is gone.
5. **Linux access is enforced, not assumed.** Backups are `2750` directories and
   `0640` artifacts owned by the operator with the backend group; the backend
   user can read but not write, and the private key is not under the backup root.
6. **The update path reports the exact archive.** `scripts/update-backup.sh` +
   `--result-file` remove the "newest file by mtime" guess and the malformed
   compose flags. Its stdout is exactly the archive path; child progress goes to
   stderr, so the deploy record gets one clean `backup=<path>` line.

---

## 3. Security and data-integrity findings fixed

| ID | Severity | Finding | Fix |
|----|----------|---------|-----|
| A | P1 | Config advertised `AGE_PUBLIC_KEY`, code ignored it → a "configured" install could fail to encrypt | config key authoritative, precedence documented, malformed value aborts |
| B | P1 | Failed `docker compose ps`/`volume ls` could be read as an empty database → deploy without backup | explicit `RUNNING`/`EXISTING_STOPPED`/`EXISTING_VOLUME`/`ABSENT`/`UNKNOWN`; any error aborts |
| C | P1 | `update-local.sh` created plaintext `.sql`, assumed `backups/daily`, guessed the archive | canonical encrypted step, exact path, legacy dumps reported not deleted |
| D | P1 | Linux access evidenced by mode bits only | runtime test with the real backend UID on a Linux volume and against the live service |
| E | P2 | Drill built the backend from the current checkout, not the archived commit; timings did not reconcile | detached worktree at the recorded commit; categorised timings with reconciliation |
| F | P1 | `update-backup.sh` let child progress reach stdout, so `BACKUP_FILE` and the deploy record could hold log lines plus the path | child stdout redirected to stderr; stdout is one validated absolute path; regression test with a progress-emitting stub |
| G | P1 | age recipient was validated only by `^age1[0-9a-z]+$`, which cannot prove the bech32 checksum; a bad key could fail after the dump started | real age preflight on a throwaway input before the lock/dump/Docker; temp cleaned on success, failure and interrupt; recipient masked in messages |

No credential, key or PII was written to the repository, the backup root or any
task document. A pre-commit secret scan already guards staged secrets.

---

## 4. Verification evidence

### 4.1 Local tests

| Check | Command | Result |
|-------|---------|--------|
| Backup suites | `pytest tests/test_backup_status.py tests/test_backup_scripts.py -q` (in `pos-back`) | **72 passed, 3 skipped** |
| Skips | git-worktree tests | no `git` binary in the container (host-only checks) |
| Syntax | `bash -n` on 8 touched scripts | clean |
| Python | `py_compile` on the test module | clean |
| Compose | `docker compose … config --quiet` (dev, local, prod overlays) | 0 / 0 / 0 |

### 4.2 Full backend suite (live dev container)

`docker exec -w /app pos-back python -m pytest tests -q --tb=line`
→ **870 passed, 8 failed, 19 skipped** in 559 s.

Failure classification (investigated, not waved away):

| Failures | Cause | Status |
|----------|-------|--------|
| 3 × `test_saas_billing.py` | `/saas` router is not registered when `PRODUCT_EDITION=india`; CI registers it (default edition) | environment-dependent, pre-existing |
| 3 × `test_feature_digest.py` | same gate: `/platform` feature-digest router is India-disabled (`back/app/main.py:883`) | environment-dependent, pre-existing |
| `test_customer_accounts.py::test_register_login_me_orders` | passes alone (7/7 file), fails only in the long full run | order/state-dependent |
| `test_tenant_mcp.py::test_rate_limit_429` | `Retry-After` was `55` vs expected `30`; passes alone (10/10 file); shared Redis window in the live container | order/state-dependent |

No failure is in code touched by M10.1.2–M10.1.4. These tests were **not**
modified or skipped, and the CI gate remains the authority for them.

### 4.3 Frontend production build

`docker exec -w /app pos-front npm run build` → **success**, 176 prerendered
routes, bundle in 99.25 s. Warnings only (pre-existing budget overruns and a
CommonJS `dijkstrajs` notice).

### 4.4 Linux runtime evidence

* Docker-volume run: `2750 0:1000` directories, `0640 0:1000` artifacts,
  `verify_set` complete, status `available`, create/delete denied, private key
  `PermissionError`, corrupt config → `failed`.
* Live Compose service: `uid=1000 gid=1000`, `/backups` read-only, all five
  artifacts readable, `verify_set` complete, status `stale` (correct — newest
  set is from 2026-12-11), create/delete denied, no identity file under
  `/backups`.
* Deploy state probe: live stack classified `RUNNING`, then failed closed at
  encryption because the dev config has no recipient; no plaintext SQL written.

Environment caveat: these are Docker Desktop **Linux containers** on Windows 11,
not an Ubuntu host. POSIX modes come from a Docker volume; the live service uses
a Windows bind mount where modes are emulated.

### 4.5 Real age validation (corrective patch)

The independent review's finding was correct for the pre-patch code: the
`^age1[0-9a-z]+$` shape check cannot verify a bech32 checksum, so a malformed
recipient could survive until the real `age` call — after the dump had started.

The corrective patch runs a **real age preflight** before the lock, the dump and
any Docker call: a throwaway input is encrypted with the configured recipient.
Executed with `age 1.2.1` in an `alpine:3.20` container against the repository
scripts, a real keypair from `age-keygen`, and a stubbed `docker` that logs every
call (`tmp/real-age-smoke.sh`, git-ignored):

| Check | Result |
|-------|--------|
| Valid generated recipient → full `backup-create.sh` run | exit 0, `encrypted: age`, real 10440-byte `age-encryption.org` ciphertext |
| Payload decrypts with the generated identity | PASS, 6 tar entries incl. `pg_dump.custom`, `MANIFEST.json`, uploads |
| Generated config artifact decrypts | PASS |
| Recipient with one lowercase char flipped (shape-valid, bad checksum) | exit 1 **before any Docker call**; docker log empty; no lock, no archive |
| age's rejection reason surfaced, recipient masked | `age: error: malformed recipient "age1…": invalid checksum` |
| Temp preflight directory removed on success and failure | PASS |

Still **not** tested: age on the production target host (the alpine container is
not the restaurant server), clean-host restore (M10.4b), CI.

### 4.6 Not tested

* Clean-host restore (M10.4b).
* Any automated CI run for any M10 commit.
* `age` on a real Linux host / the production target (container evidence only).

### 4.7 Peak-storage measurement, uploads archive and disk-full injection (M10.2a.3)

The capacity model is `3 × dump estimate + 2 × measured uploads archive + uploads
on disk + 2 MiB`; the post-capture check measures the actual staged payload tar
stream and re-checks free inodes. It is not accepted on arithmetic alone:

| Evidence | Result |
|----------|--------|
| Real `backup-create.sh` + real `age`, 8 MiB dump + 4 MiB uploads, staging measured after each encryption | peak **37,814,272 B** = 3.0 × (D + U); a.2 estimate 46,157,824 B covers it; the old 2× formula allowed only 26,214,400 B |
| Real `pg_dump` measurement against the live stack | dump is 0.019 × `pg_database_size` compressed, 0.023 × uncompressed, against a 1.25 × margin |
| 5,000 one-byte files + empty file/dir, real GNU tar 1.35 | `du -sb` 5,000 B, `du -sB1` 6,430,720 B, tar **5,130,240 B**; a.2 estimate 26,652,672 B vs a.1 9,976,472 B |
| Real create run on 3,000 one-byte files + 2 MiB dump, real `age` | staged payload 14,524,416 B, peak **24,907,776 B** ≤ estimate 28,499,968 B; a.1 allowance was 9,970,472 B; five-artifact set published and verified |
| Real ENOSPC: 24 MiB tmpfs, database reports 1 MiB but `pg_dump` writes 30 MiB | preflight `safe yes`, then `cat: write error: No space left on device`, exit 1, **no lock, no staging, nothing published** |
| Disk shrinks after the preflight (stub `df`), seeded verified set present | `--stage-check` refuses before the tar; no lock, no staging, seeded set byte-for-byte unchanged |
| Real block-aligned fixture: 3,000 × 4,096 B files, GNU tar 1.35 on tmpfs | `du -s --block-size=1` 12,296,192 B vs tar **13,834,240 B**; corrected post-capture need **29,765,632 B** vs old du formula 26,689,536 B; real stage-check `inodes 994212 free, 16 needed`, `safe yes` |
| Real uploads growth through Docker/tar fixture (3,000 × 4,096 B files added before copy, 27 MiB staging boundary) | old du formula fits, corrected tar formula refuses; no lock, no staging, seeded verified set byte-for-byte unchanged |
| Post-capture inodes after a passing preflight (15 free; `-` unknown) | both refuse (`insufficient free inodes after capture` / `cannot determine free inodes after capture`); no lock, no staging, seeded set unchanged |
| Impossible reserve through the full create path | refused before any Docker call: no lock, no staging, no artifact, `docker` never invoked |
| Inode check on a Windows/CIFS mount (`df -Pi` = `-`) | refused `cannot determine free inodes` (fail closed); Linux containers report real numbers |

Scripts: `tmp/peak-evidence.sh`, `tmp/peak-tiny-evidence.sh`,
`tmp/tiny-evidence.sh`, `tmp/disk-full-evidence.sh`, `tmp/refusal-evidence.sh`,
`tmp/dump-size-evidence.sh`, `tmp/m102a3-evidence.sh` (all git-ignored). Details
in `M10_2A_COMPLETION_REPORT.md` § 6.

---

## 5. CI: blocked, with an administrator checklist

GitHub Actions is unavailable for `yashmagar02/pos`:

```
GET /repos/yashmagar02/pos/actions/permissions → HTTP 403
gh run list --repo yashmagar02/pos --limit 3  → newest run 2026-12-10
```

No run exists for `c402aa0d4`, `062028e06`, `be118221d`, `6f5180052`, `1fe1df9e9`,
`12ce949df` or `fa835c510`. Rechecked on 2026-12-14: the three workflows are
listed `active` and `india-pos-ci.yml` still triggers on a push to
`india-pos-development`, so the trigger is not the cause — the gate is disabled
or restricted at repository level. The account holds `push`/`triage` but not
`admin` (`gh api repos/yashmagar02/pos --jq .permissions`), so this cannot be
enabled from here. **Do not read local runs as CI validation.** Required actions
are listed in `M10_CI_RECOVERY_CHECKLIST.md` (enable Actions, minimal workflow
permission, branch protection requiring `India POS CI`).

---

## 6. Not implemented (by instruction)

| Item | State | Why it matters |
|------|-------|----------------|
| M10.2a disk preflight | **Implemented, locally tested** (2026-12-14; corrected in M10.2a.1, M10.2a.2 and M10.2a.3, `M10_2A_COMPLETION_REPORT.md`) | A run that cannot fit now fails before the lock and the dump; see § 6.1 |
| M10.2b systemd schedule | **Assets prepared, not enabled, not tested** | Backups are still manual/deploy-triggered; activation waits for M10-01 |
| M10.2c weekly/monthly promotion | **Designed, not implemented** | No month-scale history until M10-04 approves retention and disk budget |
| M10.3 offsite copy / WAN-return | **Not implemented** | A single disk still holds both the data and its backups |
| M10.4b clean-host drill | **Not implemented** | The only restore evidence is same-host, warm-image |

Retention values **14 daily / 8 weekly / 12 monthly remain provisional** pending
customer decision M10-04. The M10.2a preflight reserve default (512 MiB) is the
same kind of provisional value: it is configurable, not a customer-approved
budget.

### 6.1 M10.2 status and remaining dependencies

1. **M10.2a — done, locally tested; capacity model corrected in M10.2a.1,
   M10.2a.2 and M10.2a.3.** `scripts/backup-preflight.sh` is called by
   `scripts/backup-create.sh` before the lock, the dump, staging and any Docker
   call other than a read-only `pg_database_size()`, and again as `--stage-check`
   before the payload tar. Fail-closed on unknown capacity, permissions,
   filesystem or inodes. The initial peak is
   `3 × (pg_database_size + 25%) + 2 × measured uploads archive + uploads on disk
   + 2 MiB` because the staged payload, the plaintext tar and the age ciphertext
   coexist; the dump margin is deliberate, not a proven bound. The uploads archive
   is measured with a real `tar` stream, not inferred from `du -sb`, which misses
   per-entry headers and padding. An uploads-only floor (a strict subset of the
   full estimate) refuses before the database is queried, and the staging
   filesystem must have `uploads entries + 16` free inodes. After capture,
   `--stage-check` measures the actually staged payload's tar stream with the
   same tar binary, options and member list as `backup-create.sh`
   (`pg_dump.custom uploads MANIFEST.json`), requires `2 × staged tar + 2 MiB`
   for the plaintext tar and ciphertext, and re-checks free inodes against `16`
   for the archive/checksum/config/sidecar files still to be created; unknown
   tar or inode data refuses. Uploads are not claimed to be an immutable
   snapshot: the stage check validates the captured payload. The newest verified
   set is reported, never used as a capacity bound. Reserve from
   `BACKUP_MIN_FREE_BYTES` (env → `config.env` → 512 MiB). Report is `staging fs
   dev`/`available`/`database`/`uploads`/`inodes`/`estimated`/`reserve`/`newest
   verified`/`safe`; the stage check reports `staged payload`/`staged
   archive`/`remaining need`/`available`/`inodes`/`reserve`/`safe`. Full contract
   and failure evidence: `M10_BACKUP_DR.md` § 6.1 and
   `M10_2A_COMPLETION_REPORT.md`.
2. **M10.2b — assets only.** `scripts/systemd/pos-backup.service` and
   `scripts/systemd/pos-backup.timer` exist as templates; **no script installs or
   enables them** and the service has no `[Install]` section, so it can never be
   boot-run. The service no longer passes `--result-file`, so the run does not
   depend on a repo `tmp/` the service account may not own. Install/remove/
   diagnosis steps and the provisioning audit (service account, docker socket,
   `config.env`, backup-root/uploads ownership, timeout, journald, no private age
   identity on this host) are in `M10_BACKUP_DR.md` § 6.2. The 02:30 slot and the
   derived RPO are provisional until M10-01 is signed.
3. **M10.2c — design only.** The promotion contract (eligibility by the shared
   five-artifact verifier, atomic publish with the manifest last, destination
   re-verification, source never deleted by promotion, same/cross-filesystem
   handling, never prune the newest verified set, explicit retention values) is
   recorded in `M10_BACKUP_DR.md` § 7.1. Promotion must extend the capacity
   estimate with its own destination copy; no promotion code exists.
4. **Dependencies:** customer decision M10-04 (retention/disk budget) and M10-01
   (RPO) for M10.2b/c; a real systemd Linux host for M10.2b acceptance; `age`
   installed on that host; CI restored so new scripts are gated.

---

## 7. Production go/no-go

**Verdict: NO-GO for production on 2026-12-16 as a backup/DR sign-off.**

Blocking items:

1. CI gate unavailable (Section 5).
2. M10.2b scheduling not enabled (M10-01 pending) and M10.2c promotion not
   implemented (M10-04 pending); M10.2a alone does not provide scheduled backups
   or month-scale history.
3. M10.3 offsite copy not implemented.
4. M10.4b clean-host restore not performed.
5. `age` has been exercised only in a container, not on the production target host.
6. Customer decisions M10-01..05 open (RPO promise, offsite location, retention,
   key custody, drill cadence).
7. GST/CA decisions (GST-01..04, 08) and physical hardware acceptance remain open
   from other milestones.

Development readiness: the M10.1.x hardening is implemented and locally tested,
the documentation matches the code, and the remaining work is scoped and
sequenced. What is missing is not more code in M10.1 — it is the environment
(CI, a Linux host, a real key) and the customer decisions.

---

## 8. Acceptance corrections after independent review

An independent review of `3c099eead` found two integration defects that the
earlier tests did not catch. Both are fixed in *this commit*; this section records
them so the previous claims can be read in the right order.

| # | Defect | Correction | Evidence |
|---|--------|------------|----------|
| 1 | `update-local.sh` captured `scripts/update-backup.sh` stdout, but `deploy-backup.sh` printed progress there too, so `BACKUP_FILE` (and the `backup=` line in `last-deploy.txt`) could contain log lines. The old test stub was silent, so it never reproduced. | The child's stdout is redirected to stderr. `update-backup.sh` now prints exactly one line and rejects a non-absolute or multi-line archive path. | New stub emits realistic progress; asserts `stdout == "<archive>\n"`, progress present on stderr, and a failure path emits no archive. |
| 2 | Age recipients were checked with `^age1[0-9a-z]+$`, which cannot verify the bech32 checksum, so a malformed key could survive until after the dump began. | A real `age` preflight encrypts a throwaway input with the configured recipient before the lock, the dump and any Docker call. Temp files are removed on success, failure and interrupt; age's message is passed through with the recipient masked. | Real `age 1.2.1` (alpine 3.20) + `age-keygen`: valid recipient encrypts and decrypts; one-character-corrupted recipient exits 1 with an empty docker log and no lock or archive. |

Files changed by the correction: `scripts/update-backup.sh`,
`scripts/backup-create.sh`, `back/tests/test_backup_scripts.py`, and this
report. `update-local.sh` is unchanged: it captures stdout as before, which is
now clean by contract.

Tests after the correction: **72 passed, 3 skipped** (git-worktree tests; no git
in the container), `bash -n` clean on the touched scripts, `python -m py_compile`
clean. The full backend suite was not re-run for a patch that touches no Python
application code; its last result stands in §4.2.

Remaining limitation, stated plainly: the preflight proves the *recipient* is
valid, and the container run proves age encryption/decryption works for this
script. It does not prove the production host has age installed or a matching
identity — that is part of M10.3/M10.4b acceptance.

