# M10.4a Restore Drill Report

**Scope:** one archive, one run, measured evidence. This report proves local
restore correctness (M10.4a). It is **not** the clean-host drill (M10.4b), not a
production-readiness sign-off, and not an RTO promise.

**Drill:** `scripts/backup-restore-drill.sh` (new in this milestone)
**Runbook:** `M10_RESTORE_RUNBOOK.md`
**Executed:** 2026-12-11, exit code `0`
**Execution host:** development workstation, Windows 11 + Docker Desktop, Git Bash
(`MINGW64_NT-10.0`). Docker images are Linux; the backend and PostgreSQL under
test ran as Linux containers.

---

## 1. Archive under test

| Field | Value |
|-------|-------|
| Archive | `pos-backup-Hermione-20261211T115944Z.tar.enc` |
| Encrypted size | 150886 bytes |
| Encrypted SHA-256 | `a2f18e66eeefea90f7494c4e318feb35aa6109ce3b6c5420b129828ff2513158` |
| Payload plain SHA-256 | `91b4bd21ecf7939b2e71fe4f3dbc12b80c1c9fe689ec4ebbc95c89964adc2be6` |
| Config plain SHA-256 | `7c3c7074673bce427ce2eefb4bd3bcbd4542d408c01f0b1119d3e28752aaf0f9` |
| Created at | 2026-12-11T11:59:50Z |
| Producer commit | `587c4e54c` |
| Schema version | `20261210120000` |
| Encryption | GnuPG (operator key held outside the repository) |
| Uploads in manifest | 12 files / 78401 bytes |

The archive is byte-identical before and after the drill (SHA-256 re-checked at
the end); the drill only reads it.

---

## 2. Verification (stage A)

| Check | Result |
|-------|--------|
| Normal verification (`backup-verify.sh`) | PASS — sidecar, payload SHA-256, config artifact SHA-256 |
| Full verification (`backup-verify.sh --full`) | PASS — decrypt, plain SHA-256, payload/config tar, internal manifest vs sidecar, `pg_restore --list` |
| Key custody | operator GnuPG key outside the repository; no key material under the repo root |
| Linux file modes | **not demonstrated by this run** — host is Windows/NTFS (see §7) |

Full verification is explicitly not a restore; it only proves the archive is
intact and the dump is readable. The restore is §3.

---

## 3. Database restore (stage B)

| Item | Value |
|------|-------|
| Restore target | separate container `pos-drill-postgres-…`, image `postgres:18-alpine3.23`, server **18.7** |
| Network | own network `pos-drill-net-…`; **no host-published DB port** |
| Volume | own disposable volume `pos-drill-pgdata-…`; never `pos_pgdata` |
| Command | `pg_restore --exit-on-error --single-transaction --verbose` |
| `pg_restore` exit | `0` |
| Error lines in verbose log | `0` |
| Schema after restore | `20261210120000` = manifest |

A non-zero exit or any error line fails the drill, so the exit/error pair is the
main gate here.

---

## 4. Reconciliation (stage E)

Counts come from the same `scripts/backup-manifest-counts.sql` the backup uses.

| Table | Manifest | Restored |
|-------|---------:|---------:|
| orders | 68 | 68 |
| order_items | 133 | 133 |
| order_payments | 19 | 19 |
| products | 16 | 16 |
| users | 6 | 6 |
| reservations | 37 | 37 |
| waiting_list_entries | 4 | 4 |
| print_jobs | 0 | 0 |
| order_change_events | 0 | 0 |
| tenant_activity_events | 44 | 44 |

All ten counts match. Sequence integrity (no id would be reused):

| Table | max(id) | sequence last_value | is_called | Verdict |
|-------|--------:|--------------------:|:---------:|---------|
| order | 1387 | 1418 | t | OK |
| orderitem | 1392 | 1431 | t | OK |
| order_payment | 213 | 223 | t | OK |
| order_payment_item | 0 | 18 | t | OK |
| product | 869 | 1549 | t | OK |
| user | 2525 | 3036 | t | OK |
| reservation | 37 | 151 | t | OK |
| waiting_list_entry | 4 | 19 | t | OK |
| print_job | 0 | 529 | t | OK |
| order_change_event | 0 | 153 | t | OK |
| tenant_activity_event | 104 | 104 | t | OK |

Every sequence is at or ahead of its table's maximum id. `print_job`,
`order_change_event` and `order_payment_item` are empty but their sequences have
advanced, so post-restore inserts will not collide.

---

## 5. Uploads (stage C and G2)

* Restored count/bytes: **12 files / 78401 bytes** — exact match with the
  manifest.
* Referenced-file check: `referenced-present=0`, `referenced-missing=0`.
  **Limitation:** the development dataset has no row pointing at a file
  (`product.image_filename`, tenant logo/header, provider products and staff
  contracts are all empty), so the ≥3 *referenced* files acceptance is not met by
  this data. The 12 files present are orphans. This is printed as a limitation,
  not a pass.
* Three restored files fetched back through the started backend, bytes compared:

  | Path | HTTP | Bytes |
  |------|:----:|:-----:|
  | `/uploads/1/products/0a46468d-….jpeg` | 200 | identical |
  | `/uploads/1/products/107f0da3-….jpeg` | 200 | identical |
  | `/uploads/1/products/25bb8015-….jpeg` | 200 | identical |

---

## 6. Runtime config and application startup (stages D, G, F)

**Config (D).** `config.env` decrypted from the config artifact, plain SHA-256
matched, tar contains `config.env`, no plaintext `config.env` under the backup
root. A sanitized copy is written for the drill: database pointed at the scratch
`db:5432`, `PRODUCTION=false`, `ROOT_PATH` empty, Redis/API/WS URLs empty, and all
SMTP/EMAIL/STRIPE/SAAS_STRIPE/TWILIO/META/LIVEKIT/FISCAL/TSE/PRODUCT_VISION/
LOYALTY/printer keys dropped. Outbound integrations are then neutralised **in the
scratch database only** (tenant SMTP columns null, reminder/owner-digest flags
false, queued newsletter/digest campaigns paused, scheduled social posts drafted)
because several workers tick immediately at startup.

**Startup (G).** Backend `pos-back:latest` started with the repository `back/`
mounted read-only (so the code is the effective HEAD `587c4e54c`), the restored
uploads mount, the sanitized config, and the scratch database; bound to
`127.0.0.1:<random>` only.

| Check | Result |
|-------|--------|
| `GET /health` | 200 `{"status":"ok"}` |
| `GET /health/db` | 200, `database: connected`, `schema_version: 20261210120000` |
| Migration on startup | no-op; schema stays `20261210120000` |
| `GET /public/tenants/1/menu` | 200, 2 categories / 10 products |
| Restored uploads over HTTP | 3 × 200, bytes identical (§5) |
| Login (`POST /token`) | 200, session cookie kept in the scratch dir, never printed |

**Financial (F).** Newest closed day with payments, tenant 1:

| Day | Payment ledger (SQL) | `/reports/sales` (`by_payment_method_daily`) | Method | Verdict |
|-----|---------------------:|--------------------------------------------:|--------|---------|
| 2026-12-10 | 26000 cents | 26000 cents | cash | PASS |

The ledger sum and the application's own report use identical predicates
(paid/completed orders, deleted and voided rows excluded). Caveat: the product has
no stored day-close/Z-report table, so the app report is the authoritative
aggregate; the drill documents that rather than implying a second independent
record.

---

## 7. Linux file-permission evidence

The drill host is Windows/NTFS, so the restore run printed
`NOT Linux … file-mode acceptance is not demonstrated by this run` and claimed
nothing about modes. To produce real evidence, the **actual**
`scripts/backup-create.sh` was run inside `pos-back:latest` on a Linux Docker
volume, with `docker`/`gpg` stubbed so no database or key was touched (permission
evidence, not restore evidence):

```
700 root:root /backups
700 root:root /backups/daily
600 root:root /backups/daily/<base>.config.enc
600 root:root /backups/daily/<base>.config.enc.sha256
600 root:root /backups/daily/<base>.manifest.json
600 root:root /backups/daily/<base>.tar.enc
600 root:root /backups/daily/<base>.tar.enc.sha256
```

Normal verification passed on that Linux filesystem, and a read attempt as
`uid 65534` was **denied** (`0600` owner-only). The operator key was not present
on that filesystem and is not in the repository.

---

## 8. Timings

Measured for this run (development workstation, warm images). Reported, not
promised against the RTO targets in `M10_BACKUP_DR.md` §3 (≤ 2 h same host,
≤ 4 h clean host).

| Stage | Time |
|-------|-----:|
| Preflight (resolve + normal + full verification + custody/mode checks) | 13.528 s |
| Decrypt payload | 0.632 s |
| Database restore (`pg_restore`) | 6.292 s |
| Uploads count/bytes/refs | 0.609 s |
| Config decrypt + sanitize + DB neutralisation | 2.358 s |
| App startup to ready | 20.732 s |
| **Total** | **68.348 s** |

Even the startup number is dominated by cold container/app import time, not data
size; the development dataset is small, so these timings do not extrapolate to a
restaurant-sized database. M10.4b must re-measure on real volume and a clean host.

---

## 9. Cleanup and isolation

After the run:

* no `pos-drill-*` containers, volumes or networks remain,
* no `/tmp/pos-restore-drill-*` plaintext work dirs remain,
* the POS stack (`pos-back`, `pos-front`, `pos-postgres`, …) is still up and was
  never touched,
* the source archive SHA-256 is unchanged.

Scratch resources are removed on success **and** on failure by an `EXIT` trap;
failure prints recent backend/postgres log lines with password/token/secret
values masked, then cleans up.

---

## 10. Local test results

* `bash -n` on `backup-restore-drill.sh`, `backup-create.sh`, `backup-verify.sh`:
  clean.
* `docker compose --env-file config.env.example -f docker-compose.yml -f docker-compose.dev.yml config --quiet`: clean.
* `GET http://127.0.0.1:4202/` → 200.
* `./scripts/backup-restore-drill.sh --help` prints the isolation boundary.
* Backend pytest in `pos-back`, `test_backup_scripts.py` + `test_backup_status.py`:
  **33 passed**. Four new tests cover drill help, empty backup root, tampered
  archive (must fail before Docker), and missing private key (must fail before
  Docker).

These results are **local only**. They are not CI.

**CI status: unavailable.** GitHub Actions is disabled for `yashmagar02/pos`
(`HTTP 422: Actions has been disabled for this repository`; the account has
`admin:false`), so no workflow run backs this milestone. Enabling CI needs
repository-admin access or an alternative CI provider; until then this report is
explicitly local evidence.

---

## 11. Limitations and remaining risks

1. **No referenced upload file in the dataset** — the ≥3 referenced-file check is
   satisfied only by the three-file HTTP byte comparison, not by rows pointing at
   files. Re-run on a dataset with product images/tenant logos to close it.
2. **No independent day-close record** — financial reconciliation is ledger vs the
   app's own `/reports/sales`. A stored Z-report would make it truly two-source.
3. **Windows host** — Linux file modes and Linux restore behaviour were evidenced
   separately (§7); the drill run itself was not on Linux.
4. **Same-host, warm-image restore** — not a clean host (M10.4b), so RTO on a
   fresh machine with no checkout/images/config is still unmeasured.
5. **Small dataset** — timings do not scale; re-measure with restaurant volume.
6. **Single archive** — one archive proved; monthly drill cadence and multiple
   retention tiers (M10.2) are not yet automated.
7. **CI disabled** — no automated regression gate runs on push.

None of this authorises production. Production stays blocked until the clean-host
recovery (M10.4b) and automated regression gates are demonstrated.

---

## 12. What changed to make this possible

* `scripts/backup-restore-drill.sh` — the drill (stages A–G, fail-closed, cleanup
  trap, timings, permission gate on Linux, financial comparison).
* `scripts/backup-create.sh` — one-line fix so the uploads export works in Git
  Bash (`MSYS_NO_PATHCONV=1` on the `docker exec … tar` command only; a global
  export broke Windows Python path handling).
* `back/tests/test_backup_scripts.py` — four drill tests plus a `curl` stub.
* `M10_RESTORE_RUNBOOK.md`, this report, and re-scoped M10.2/M10.3/M10.4 in
  `M10_BACKUP_DR.md`, the roadmap and `PENDING_DECISIONS.md`.

---

## 13. Correction and follow-up (added 2026-12-14, after M10.1.2–M10.1.4)

The §1–§12 report above is a historical record of the **2026-12-11** run and is
kept unchanged. Later review found defects in the drill itself and the backup
schema; this section records the corrections without rewriting that run.

| Item | 2026-12-11 run (historical) | After M10.1.2–M10.1.4 |
|------|-----------------------------|------------------------|
| Backend source for stage G | current `back/` bind-mounted read-only, which need not match the archive | backend image **built from a detached worktree at the commit recorded in the archive**; the drill fails if that commit is unavailable |
| Measured total | 68.348 s **did not reconcile** with its stage list (44.151 s listed) | timings categorised as `preflight`, `source-build`, `provisioning`, `decrypt`, `db-restore`, `uploads`, `config`, `startup`, `other` with a reconciliation line; the 2026-12-14 re-run totals `90.657 s` = `76.439 s` categories + `14.218 s` other |
| Linux file modes | §7 evidence used `0700`/`0600` and was host-level | policy is `2750` dirs (setgid) / `0640` artifacts, group = backend GID; re-verified with the real service identity `1000:1000` on a Linux volume and against the live Compose service |
| Archive verification | ad-hoc checksum checks | one shared five-artifact rule (`back/app/backup_set.py`) used by API status, pruning and CLI |

The re-run (2026-12-14) used the same archive
(`pos-backup-Hermione-20261211T115944Z.tar.enc`, sha256 `a2f18e66…13158`), recorded
commit `587c4e54cbffb99219d050e9f832fbb55f5533a7`, built image
`pos-drill-back:587c4e54cbff` (`sha256:9b386d95…`), restored 10/10 counts, 11/11
sequences, `/health` 200, and three identical upload fetches. Evidence:
`M10_1_2_COMPLETION_REPORT.md` §5.

This remains **local restore evidence only**. M10.4b (clean host) is still
outstanding, and CI is still unavailable, so this is not production readiness.
