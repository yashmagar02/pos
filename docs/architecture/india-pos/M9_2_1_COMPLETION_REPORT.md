# M9.2.1 - Completion Report

**Branch:** `india-pos-development`
**Baseline:** `6b6efbdcf` (M9.2 delivered)
**Type:** hardening and acceptance, no new product features.
**Companions:** `M9_2_1_API_SECURITY_AUDIT.md`,
`M9_2_1_PAYMENT_IDEMPOTENCY_REPORT.md`, `M9_2_1_FIELD_ACCEPTANCE_REPORT.md`.

---

## 1. What was asked and what is done

| Phase | Deliverable | State |
|-------|-------------|-------|
| 1 | API response security audit over the whole surface, explicit allowlisting, regression tests | **Done** - 1 new leak class found and fixed, 8 tests |
| 2 | Stripe idempotency review: retries stable, attempts distinct, split/crypto/amount safe | **Done** - 2 real collision cases found and fixed, 8 tests |
| 3 | Physical WAN-outage acceptance (login, orders, cash, split, KOT, receipt, KDS, inventory, reports, online methods off, recovery) | **PENDING** - needs restaurant LAN and hardware; procedure written, nothing claimed |
| 4 | Server-down and browser-storage recovery, duplicate submission, auth expiry | **Done (automated)** - 19/19 and 8/8 browser checks, plus one documented behavior |
| 5 | Payment and operational audit (ledger, duplicate settlement, failed sync, device attribution, tenant isolation, print queue, numbering) | **Done** - reviewed and covered by tests; see section 4 |
| 6 | This report set + roadmap and pending-decision updates | **Done** |

---

## 2. Code changes

| Change | File | Why |
|--------|------|-----|
| `_mask_tenant_secrets()` helper; all six tenant-dumping handlers call it | `back/app/main.py` | F-2 in the audit: logo/header endpoints returned fiscal, TSE and clock-QR secret material unmasked; the masking was copy-pasted five times and had drifted |
| Stripe key now `pi-{order}-{amount}-{split_meta}-{leg_count}-{line_set_ref}-{rail}`; new `_split_attempt_ref()` | `back/app/main.py` | two guests splitting the same amount, and a repeat of the same amount after a void, both reused the first PaymentIntent |
| `OFFLINE.QUEUE_STORAGE_WARNING` + queue-panel note | `front/src/app/orders/offline-cash-sale.component.ts`, `front/public/i18n/{en,hi,mr}.json` | staff must be warned in the place where the pending sales are visible |
| `test_api_response_secrets.py`, `test_payment_idempotency.py` | `back/tests/` | permanent regression for both audits |
| `test-offline-queue-server-down.mjs`, `test-offline-queue-storage-loss.mjs` | `front/scripts/` | Phase 4 evidence, reproducible |

No migration, no dependency change, no GST/Razorpay activation, no change to
payment confirmation rules.

---

## 3. Evidence (automated, executed in this environment)

| Run | Result |
|-----|--------|
| 13 backend test files (security, idempotency, WAN gate, payment security, offline cash, settings/tenant regressions) | **76 passed** |
| `test_print_jobs.py` + `test_security_tenant_idor_orders.py` | **23 passed, 1 skipped** |
| `front/scripts/test-offline-queue.mjs` (M9.2 regression) | **12/12** |
| `front/scripts/test-offline-queue-server-down.mjs` | **19/19** |
| `front/scripts/test-offline-queue-storage-loss.mjs` | **8/8** |
| Frontend production build | success (pre-existing budget/CommonJS warnings only) |
| i18n parity | OK incl. the new key in en/hi/mr |
| One-off crawl of 72 parameterless GET routes as owner | 0 leaks, 0 errors |

### CI (GitHub Actions, `india-pos-development`)

| Job | Result |
|-----|--------|
| Backend tests + migrations (PostgreSQL), 824+ tests | PASS |
| Frontend production build | PASS |
| Print agent image + RAQM/Devanagari | PASS |
| Compose configuration validation | PASS |
| Translation key parity | PASS |
| Windows repo checks | PASS |
| macOS repo checks | CANCELLED - the job started, executed no step and was cancelled by the runner environment after ~15 min (no macOS runner available for this account). Same state as the M9.2 baseline; not a code failure and not counted as passed. |

A pre-existing flaky backend assertion was fixed while chasing the first red run:
`test_local_config_generation.py` compared substrings, so a generated
`REFRESH_SECRET_KEY` that happened to start with `x` looked like the placeholder
`SECRET_KEY=x`. It now compares whole lines.

The same 6-pass / macOS-cancelled result was reproduced by the docs-only follow-up
push (`49e5e64d0`), which changes no code - so the cancellation is the runner, not
this milestone. Later documentation-only commits (M10 plan) do not change this
result.

M10.1 implementation push (`003d667eb`) also produced 6-pass / macOS-cancelled,
confirming the backend tests (now 87 including 9 new backup-status tests) all pass.

Not executed, and therefore not claimed: physical WAN isolation, printer output,
KDS, tablet, real Stripe test-mode keys, macOS/Linux clean-host installs.

---

## 4. Phase 5 - payment and operational audit

| Question | Finding |
|----------|---------|
| Ledger consistency | A payment leg is appended (`record_payment`) and the order is marked paid only when active legs cover the balance; a voided leg stops counting. Confirmed by `test_offline_cash_order.py` and the payment-security suite. |
| Duplicate cash settlement | Two paths: offline cash sync (idempotency key + payload fingerprint, `409` on a changed payload) and staff manual payment (already-paid guard). Proven live in the server-down script (two identical POSTs, one order id) and by `test_same_key_different_payload_returns_conflict`. |
| Failed synchronization recovery | `pending` retries automatically every 15 s when the server is reachable; a stale `syncing` claim older than 120 s is retried; `failed` needs the operator's Retry button; `auth_required` parks the item and never burns retries. All four paths exercised except the stale-claim timer, which is unit-tested behavior, not a field run. |
| Device attribution | `device_id` (install-scoped) and a server-side timestamp are recorded on the ledger; a device clock cannot backdate an order (`test_device_id_and_client_time_recorded_as_metadata`). `device_id` is not an idempotency substitute (`test_device_id_is_not_an_idempotency_substitute`). |
| Tenant isolation | Order tenant comes from `current_user.tenant_id`, never from the request body; `test_tenant_isolation` and the IDOR suite pass. |
| Print queue recovery | `POST /print-jobs/{id}/retry` requeues only `failed`/`cancelled` jobs, refuses to re-send a printed job, and returns `409` if another open job already exists for the same order/printer/role - so a retry cannot duplicate a KOT. Jobs are tenant-scoped (`test_print_jobs.py`). |
| Invoice / order numbering | Order ids are allocated by the database at sync time, so a queued sale gets its number when it reaches the server, in arrival order - not the device clock. An idempotent replay returns the original id and does not consume a second number. No GST invoice numbering is active (GST-01..04, -08 still blocked). |
| GST | Untouched. No rate, series or production invoice claim was changed. |

---

## 5. Open items

| Item | State | Where tracked |
|------|-------|---------------|
| Physical WAN-outage acceptance | **Pending** - procedure in `M9_2_1_FIELD_ACCEPTANCE_REPORT.md` section 4 | `PENDING_DECISIONS.md` M9-ACC-01 |
| Printer, cash drawer, KDS, tablet hardware acceptance | **Pending** | HW-01, HW-02, XP-03 |
| Staff SOP for browser data clearing | **Pending** - product decision on whether the queue needs a second copy | M9-ACC-02 |
| Reload during a server outage sends staff to `/login` | Documented behavior, not a defect for the current claim | `M9_2_1_FIELD_ACCEPTANCE_REPORT.md` section 5 |
| Dict-returning handlers are probe-covered, not statically proven | Residual risk | API audit section 6 |
| Stripe test-mode run with real keys | Pending pre-pilot checklist | Payment report section 6 |
| 3 pre-existing failures in `tests/test_saas_billing.py` | Unrelated to M9.2.1, untouched tree | pre-existing |

---

## 6. Next: M10 backup and disaster recovery (plan, not implementation)

The question M10 answers is the one a restaurant actually asks: *if the POS
server's disk dies tomorrow, do we still have today's orders, customers,
inventory and money?*

Planned scope, in this order:

1. **Automated local backup** - nightly `pg_dump` (custom format) plus the
   `back/uploads/` tree, written to a rotating local directory, encrypted with a
   key held outside the database, and recorded in a small metadata table (run id,
   size, checksum, status). No new API surface beyond a status/trigger endpoint.
2. **Offsite queue** - when the WAN is available, upload the encrypted archive to
   the configured destination; when it is not, keep a bounded queue and upload on
   the next WAN return. No second backup system: the same archive is copied, not
   re-created.
3. **Retention** - configurable daily/weekly/monthly counts with a documented
   minimum, deletion only after a newer verified backup exists.
4. **Integrity verification** - checksum at write time, `pg_restore --list` at
   read time, and a periodic restore into a scratch database that must produce the
   expected row counts and the day-close totals for a sampled shift.
5. **Restore drill** - a written, timed procedure that restores into a clean host
   and proves: orders and payments match the day-close summary, order numbering
   continues without reuse, uploads resolve, and staff can log in.
6. **Recovery runbook** - failed disk, corrupted database, stolen terminal, and
   "server is up but the data is wrong"; each with a decision point and an owner.
7. **Documentation** - `M10_BACKUP_DR.md`, `M10_RESTORE_RUNBOOK.md`, and updates to
   `DEPLOYMENT_ARCHITECTURE.md` and `PENDING_DECISIONS.md`.

Explicit non-goals for M10: no cloud dependency requirement, no backup that needs
the internet to restore, no silent "best effort" backup status - a backup that did
not verify is reported as failed.

M10 starts from a written plan and a restore drill on the local stack before any
production claim.
