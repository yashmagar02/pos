# M10 - Backup and Disaster Recovery: Implementation Plan

**Status:** PLAN ONLY. No backup code exists yet; nothing in this document is
implemented or tested.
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
| **No backup job, script, cron or restore script exists** | `scripts/`, `back/app/` | Nothing to restore from |
| `GET /system/capabilities` reports `local_backup: "available"` with no backup behind it | `back/app/main.py` (~line 1221) | The status document currently lies to staff and to the pilot acceptance pack |
| `remote_backup` is derived from `backup_s3_*` settings that do not exist in `settings.py` | `back/app/main.py` (~1211-1218) | Always `not_configured`; honest, but no offsite path exists |
| A destructive cron already runs daily on production (demo data reset, tenant 1) | `docs/0001-ci-cd-amvara9.md` | A wipe currently happens with no safety copy taken first |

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

```
pos-backup-<host>-<YYYYMMDDTHHMMSSZ>.tar   # pg_dump custom file + uploads/ + MANIFEST.json
pos-backup-<host>-<YYYYMMDDTHHMMSSZ>.tar.enc
pos-backup-<host>-<YYYYMMDDTHHMMSSZ>.tar.enc.sha256
```

* `MANIFEST.json` inside the archive: product version/commit, schema version,
  dump format, table row counts for a fixed list of key tables, uploads file
  count and byte size, creation time, host name. The same manifest is written as
  a **sidecar** next to the archive so status can be read without decrypting.
* **Encryption:** authenticated encryption only - `age` (preferred, single
  binary) or `gpg --symmetric --cipher-algo AES256`. `openssl enc -aes-256-cbc
  -pbkdf2` is a documented fallback, not the default, because it is unauthenticated.
* **Key custody:** recipient public key lives on the server; the private key
  never does. An operator holds it offline (and a second copy in the
  restaurant's safe / password manager). Losing the key means losing every
  backup - this is stated in the runbook, and the key is included in the drill.
* **Checksum:** SHA-256 of the encrypted archive, verified on every read, every
  upload and every drill.
* **Compression:** inside `pg_dump -Fc` and tar; no extra layer needed.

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

---

## 7. Retention and offsite copy

* Layout: `<backup_root>/daily/`, `weekly/`, `monthly/`, `pending-upload/`.
* Deletion rule: an archive is deleted only when a **newer verified** archive of
  the same tier exists. Never delete the newest verified archive of any tier.
* The last N archives are kept regardless of age, so a restaurant closed for a
  week still has history.
* **Offsite:** the same encrypted archive is copied, never re-created (one
  backup system, one format). Destination is configurable (S3-compatible
  endpoint, or an operator-mounted path). When the WAN is down the archive waits
  in `pending-upload/`; a backlog older than 3 days is a warning in the status
  endpoint and the admin UI, not a silent queue.
* **Disk-full guard:** the backup job checks free space before writing and fails
  loudly; a partial archive is deleted, never promoted.

---

## 8. Verification and the restore drill

**At write:** dump exits 0, `pg_restore --list` parses the archive, tar test
passes, checksum written, manifest sidecar written. Any failure marks the run
`failed` and leaves the previous good archive untouched.

**At rest:** weekly checksum of every retained archive.

**Monthly drill (the real proof), into a scratch database on the same host:**

1. Decrypt and checksum the newest daily archive.
2. Create a throwaway database, `pg_restore` into it.
3. Compare a fixed list of counts (orders, payments, order lines, products,
   users, audit rows) against the manifest.
4. Compare `SUM(amount)` of the payment ledger for a sampled closed day against
   that day's day-close summary.
5. Confirm the next order id / sequence is greater than the maximum in the dump
   (numbering is not reused).
6. Spot-check three upload files referenced by products/tenants actually exist.
7. Drop the scratch database, record the drill result and duration.

**Clean-host drill (quarterly, at the pilot site):** same procedure on a machine
with no prior data, plus the repo checkout, `config.env` restore, container
start and a login. This is the only drill that proves RTO.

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
| **M10.2** | Encryption (`age`/`gpg`), key setup doc, retention/pruning, sidecar manifests, disk-free guard | Archive is unreadable without the key; pruning never removes the last verified archive; a full disk fails loudly and leaves no partial archive |
| **M10.3** | Offsite queue on WAN return, backlog warnings, status fields | Airlines-mode test: stop the destination, create two archives, restore the destination, both upload; backlog warning appears after 3 days |
| **M10.4** | Automated drill script, `M10_RESTORE_RUNBOOK.md`, drill report template, one executed drill on the local stack, cron/systemd install doc | Drill restores into a scratch DB, matches manifest counts and a sampled day-close total, and is recorded with duration; the demo-reset cron refuses to run when the pre-wipe backup failed |

M10 is "done" only after M10.4 plus a **clean-host** drill at the pilot site.
Until then the roadmap row stays "in progress", not "delivered".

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
| `test_backup_status.py` | pytest, tmp dirs + fake sidecars | status tolerates missing/partial/corrupt manifests; never reports a verified archive that is absent; sanitizes names |
| `test_backup_retention.py` | pytest, tmp dirs | pruning keeps the newest verified archive per tier; refuses to delete when the new archive is unverified |
| `backup-create.sh` self-check | shell, run in CI with a scratch DB | archive parses, manifest counts > 0, checksum matches |
| `drill.sh` | manual + CI on the local stack | restore into scratch DB reproduces manifest counts and a sampled day-close total |
| Capability honesty | pytest | `local_backup` state matches the status source of truth |

No Docker-heavy CI job is added for this; the container-based restore drill is
manual evidence, like the physical acceptance runs in M9.2.1.

---

## 15. Evidence expected from M10.4

A drill report (`M10_DRILL_REPORT.md`) containing: date and host, archive name
and size, checksum, decrypt time, restore time, row-count comparison table,
sampled day-close comparison, sequence check, upload spot-checks, and the
signature of the person who ran it. Screenshots or terminal captures are
attached to the pilot acceptance pack. This plan file is the intent; the drill
report is the proof.
