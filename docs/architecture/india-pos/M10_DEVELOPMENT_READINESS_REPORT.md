# M10 Development-Readiness Report

**Date:** 2026-12-14 (IST)
**Branch:** `india-pos-development`
**Head at time of report:** `6f5180052e867265a262ffaac6999bb31d9ece37`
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
| `6f5180052` | docs: reconcile M10 implementation and acceptance status | this report, the three completion reports, DR/runbook/roadmap/decisions, CI recovery checklist |

All four are pushed; local `HEAD` equals `origin/india-pos-development`. No
history was rewritten, no published commit amended.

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
   the documented recipient and is read with `sed`, never sourced. A missing or
   malformed key fails before any dump. The plaintext-SQL fallback is gone.
5. **Linux access is enforced, not assumed.** Backups are `2750` directories and
   `0640` artifacts owned by the operator with the backend group; the backend
   user can read but not write, and the private key is not under the backup root.
6. **The update path reports the exact archive.** `scripts/update-backup.sh` +
   `--result-file` remove the "newest file by mtime" guess and the malformed
   compose flags.

---

## 3. Security and data-integrity findings fixed

| ID | Severity | Finding | Fix |
|----|----------|---------|-----|
| A | P1 | Config advertised `AGE_PUBLIC_KEY`, code ignored it → a "configured" install could fail to encrypt | config key authoritative, precedence documented, malformed value aborts |
| B | P1 | Failed `docker compose ps`/`volume ls` could be read as an empty database → deploy without backup | explicit `RUNNING`/`EXISTING_STOPPED`/`EXISTING_VOLUME`/`ABSENT`/`UNKNOWN`; any error aborts |
| C | P1 | `update-local.sh` created plaintext `.sql`, assumed `backups/daily`, guessed the archive | canonical encrypted step, exact path, legacy dumps reported not deleted |
| D | P1 | Linux access evidenced by mode bits only | runtime test with the real backend UID on a Linux volume and against the live service |
| E | P2 | Drill built the backend from the current checkout, not the archived commit; timings did not reconcile | detached worktree at the recorded commit; categorised timings with reconciliation |

No credential, key or PII was written to the repository, the backup root or any
task document. A pre-commit secret scan already guards staged secrets.

---

## 4. Verification evidence

### 4.1 Local tests

| Check | Command | Result |
|-------|---------|--------|
| Backup suites | `pytest tests/test_backup_status.py tests/test_backup_scripts.py -q` (in `pos-back`) | **68 passed, 3 skipped** |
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

### 4.5 Not tested

* **Real `age` encryption run.** No `age`, `gpg` or `docker` binary exists in
  `pos-back:latest`, `backend-api:latest` or `pos-drill-back:587c4e54cbff`.
  Age selection is covered by tests with an `age` stub. *Simulated, not
  runtime tested.*
* Clean-host restore (M10.4b).
* Any automated CI run for the four commits.

---

## 5. CI: blocked, with an administrator checklist

GitHub Actions is unavailable for `yashmagar02/pos`:

```
GET /repos/yashmagar02/pos/actions/permissions → HTTP 403
gh run list --repo yashmagar02/pos --limit 3  → newest run 2026-12-10
```

No run exists for `c402aa0d4`, `062028e06`, `be118221d` or `6f5180052`. The
account does not hold repository administration, so this cannot be enabled from
here. **Do not read local runs as CI validation.** Required actions are listed in
`M10_CI_RECOVERY_CHECKLIST.md` (enable Actions, minimal workflow permission,
branch protection requiring `India POS CI`).

---

## 6. Not implemented (by instruction)

| Item | State | Why it matters |
|------|-------|----------------|
| M10.2 disk preflight, systemd timer, weekly/monthly promotion | **Not implemented** | Without a schedule, backups are manual-only; without promotion there is no month-scale history |
| M10.3 offsite copy / WAN-return | **Not implemented** | A single disk still holds both the data and its backups |
| M10.4b clean-host drill | **Not implemented** | The only restore evidence is same-host, warm-image |

Retention values **14 daily / 8 weekly / 12 monthly remain provisional** pending
customer decision M10-04.

### 6.1 M10.2 plan and dependencies (planning only)

1. `scripts/backup-preflight.sh`: free-space and writability check on the backup
   root; refuse to start (and surface the reason in `local_backup`/capabilities)
   below a configurable floor.
2. `systemd/pos-backup.service` + `.timer`: daily run of `backup-create.sh`,
   `OnFailure` to a journal/log hook; installer enables it.
3. Promotion: after a verified daily run, copy the newest verified set into
   `weekly/` (ISO week key) and `monthly/` (YYYY-MM), with the same
   complete-set rule and the same policy script.
4. Retain 14/8/12 **only after** M10-04 is decided; make the numbers one config
   value, not three literals.
5. Dependencies: customer decision M10-04, Linux host (systemd present),
   `age` installed, CI restored so the new scripts are gated.

---

## 7. Production go/no-go

**Verdict: NO-GO for production on 2026-12-16 as a backup/DR sign-off.**

Blocking items:

1. CI gate unavailable (Section 5).
2. M10.2 scheduling/promotion not implemented.
3. M10.3 offsite copy not implemented.
4. M10.4b clean-host restore not performed.
5. Real `age` encryption run never executed on a host with `age`.
6. Customer decisions M10-01..05 open (RPO promise, offsite location, retention,
   key custody, drill cadence).
7. GST/CA decisions (GST-01..04, 08) and physical hardware acceptance remain open
   from other milestones.

Development readiness: the M10.1.x hardening is implemented and locally tested,
the documentation matches the code, and the remaining work is scoped and
sequenced. What is missing is not more code in M10.1 — it is the environment
(CI, a Linux host, a real key) and the customer decisions.
