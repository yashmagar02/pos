# M9.2 - Offline Queue Reliability: Gap Analysis

**Status:** pre-implementation audit
**Scope:** the browser queue (`Tier 2`) and the `POST /orders/offline-cash` sync path.
**Branch:** `india-pos-development`

This document is the audit required before changing the queue. Every item was
read from the code, not inferred from a milestone report. Each finding has an
ID that the implementation report re-uses.

---

## 1. What already exists and must be preserved

| Component | File | Property to keep |
|-----------|------|------------------|
| Authoritative store | `front/src/app/services/offline-queue-idb.ts` | IndexedDB database `pos_offline_v1`, store `order_queue` |
| Compatibility mirror | `offline-order-queue.service.ts` | `localStorage` key `pos_offline_cash_queue_v1` (read-only fallback) |
| Queue lifecycle | `front/src/app/services/offline-order-queue.service.ts` | `pending` → `syncing` → `synced` / `failed` |
| Sync endpoint | `POST /orders/offline-cash` | Authenticated, tenant-scoped, RBAC `order:update_status` + `order:mark_paid` |
| Sync service | `back/app/offline_order_service.py` | Server re-resolves products and prices |
| Ledger | `offline_order_idempotency` | `UNIQUE (tenant_id, idempotency_key)` |
| Client key | `crypto.randomUUID()` truncated to 32 chars | UUID-derived, not sequential |

Client sends `product_id` + `quantity` only. Prices are never trusted from the
browser. This must not change.

---

## 2. Findings

### Q-01 - Same idempotency key with a different payload is accepted silently

**Severity: high (data integrity)**

`create_offline_cash_order` looks up `(tenant_id, idempotency_key)` and, when
found, returns the existing order without ever comparing the request body.
`offline_order_idempotency` stores only `order_id`, `created_at`.

Consequence: if a queue record is edited (or a buggy client reuses a key), the
server replies `duplicate` and the operator believes a *different* sale was
recorded. There is no way to detect this after the fact.

Fix: store a canonical payload fingerprint; same key + different fingerprint is
an explicit `409` conflict.

### Q-02 - No device attribution

**Severity: medium (support / audit)**

No `device_id` is generated, sent, or stored. When two terminals both sync, the
ledger cannot say which terminal produced which order. `client_created_at` is
accepted by the Pydantic model but ignored by the service, so no device clock is
recorded either.

Fix: generate a random installation id once, persist it in `localStorage`,
send it, store it as *metadata* on the ledger. Server `created_at` stays
authoritative.

### Q-03 - Cross-tab sync is uncoordinated

**Severity: high (observable to staff)**

`flush()` guards re-entry with `private flushing = false`, which is per tab and
per page load. Two tabs therefore flush concurrently, each holding its own
in-memory queue copy, and each `persistQueue()` writes the **whole array**,
so one tab silently overwrites the other's state. The server deduplicates by
key, so no duplicate order is created — but the UI in one tab can show `pending`
for an order that already synced, and it will re-POST forever.

Fix: cross-tab claim (Web Locks with an IndexedDB claim fallback), per-item
read-modify-write updates instead of whole-array writes, and a
`BroadcastChannel` to make other tabs reload.

### Q-04 - Items with no tenant attribution

**Severity: high (data integrity)**

`OfflineCashQueueItem` has no `tenant_id`. If a different tenant logs in on the
same browser (shared terminal, demo switch, agency account), the existing queue
is flushed against the **new** tenant. Product ids are global integers, so a
product id from tenant A that also exists in tenant B creates a real order in
the wrong tenant with the wrong item.

Fix: stamp `tenant_id` at enqueue time; only flush items matching the current
user's tenant; leave foreign items untouched and visible.

### Q-05 - Permanent failures retried forever

**Severity: high (server load, misleading UI)**

The 15 s timer calls `flush()` while `pendingCount() > 0`, and `pendingCount()`
counts `failed`. `flush()` accepts `failed` items. A `400 product_not_found` is
therefore re-POSTed every 15 s, for as long as the browser stays open.

Fix: automatic retry applies to `pending` only. `failed` items require an
explicit operator retry that keeps the original idempotency key.

### Q-06 - Stale `syncing` records are invisible

**Severity: medium**

A tab closed mid-sync leaves `status: 'syncing'` in IndexedDB. `pendingCount()`
excludes `syncing`, so the queue reports "nothing pending" while an unsynced
sale sits on disk. `flush()` does pick it up again, but only if something else
triggers a flush, and the header counter never showed it.

Fix: a `syncing` record older than 2 minutes is treated as recoverable; it is
counted as pending and reclaimed.

### Q-07 - IndexedDB write failures are swallowed

**Severity: high (silent loss)**

`writeOfflineQueue()` catches every error (`/* ignore quota / private mode */`).
When storage is full or blocked, the sale exists only in memory and disappears
on refresh, with no message.

Fix: propagate the error, surface a persistent, translatable banner, and never
report a queued sale as safe when it was not persisted.

### Q-08 - Legacy migration can drop unsynced records

**Severity: high (data loss)**

`migrateLegacyQueue()` treats "IndexedDB has ≥ 1 record" as "already migrated"
and **deletes** `localStorage`, even when localStorage holds additional unsynced
records.

Fix: merge by `idempotency_key`; only delete the legacy key after every record
is present in IndexedDB.

### Q-09 - Queue UI does not answer the operator's question

**Severity: medium**

The current list shows raw English status strings (`q.status`), no amount, no
counts, no oldest age, no last sync time, no retry, and no failure reason
translation. A pending offline sale is indistinguishable from a recorded one.

Fix: counts, oldest pending age, last successful sync, per-item status with
amount explicitly labelled *pending until confirmed*, retry action, and
en/hi/mr parity.

### Q-10 - Authentication expiry is treated as a generic failure

**Severity: medium**

`isRetryable()` returns false for `401`, so the item becomes `failed` with the
message "Unauthorized". Staff see a permanent-looking error for a condition that
is fixed by logging in.

Fix: a distinct `auth_required` state that pauses the queue and prompts login.

### Q-11 - Dead code

`loadFromStorage()` is never called (`loadQueueFromIdb()` does the work).
Removing it prevents someone "fixing" the wrong loader later.

---

## 3. What is deliberately **not** in M9.2

* Offline dine-in table editing and distributed editing of existing orders.
* Manual card-terminal ledger.
* Scheduled/offsite backup, SMTP delivery queue.
* GST engine or Razorpay production activation.
* New payment providers.
* Cross-device merge of the same order.

---

## 4. Proposed changes

| ID | Change | Files |
|----|--------|-------|
| Q-01 | `payload_fingerprint` column + `409 idempotency_payload_conflict` | `models.py`, `offline_order_service.py`, migration, `main.py` |
| Q-02 | `device_id` + `client_created_at` metadata on the ledger | same |
| Q-03 | Web Locks claim, per-item IndexedDB read-modify-write, `BroadcastChannel` | `offline-queue-idb.ts`, `offline-order-queue.service.ts`, new `device-id.service.ts` |
| Q-04 | `tenant_id` on every queue item, filtered flush | `offline-order-queue.service.ts` |
| Q-05 | retry policy split: automatic (pending) vs explicit (failed) | `offline-order-queue.service.ts` |
| Q-06 | stale-claim recovery window | `offline-order-queue.service.ts` |
| Q-07 | storage errors propagated + banner | `offline-queue-idb.ts`, service, UI |
| Q-08 | merge-on-migrate | `offline-queue-idb.ts` |
| Q-09 | queue dashboard | `offline-cash-sale.component.ts`, `en/hi/mr.json` |
| Q-10 | `auth_required` state | service + UI |

Schema change is additive and nullable; no row rewrite, no downtime.
