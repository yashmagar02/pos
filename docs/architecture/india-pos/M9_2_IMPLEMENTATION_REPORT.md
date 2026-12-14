# M9.2 - Offline Queue Reliability: Implementation Report

**Branch:** `india-pos-development`
**Baseline:** M9.1 (`81e6a66d4`) plus the M9.1.1 corrective patch
**Companions:** `M9_2_GAP_ANALYSIS.md` (findings Q-01..Q-11), `M9_2_ACCEPTANCE_TEST_REPORT.md`, `OFFLINE_ARCHITECTURE.md`

This report describes what was built, what was verified automatically, and what
was **not** verified. Anything not listed under "Verification" is unproven.

---

## 1. Commits

| Commit | Content |
|--------|---------|
| `6e02e3ac8` | **M9.1.1 (separate corrective patch):** crypto `PaymentIntent` is WAN-gated; one shared allowlisted WAN probe; Stripe idempotency key |
| `6a39155cb` | **M9.2 backend:** payload fingerprint, device attribution, `409` conflict mapping, gap analysis |
| `eceed55bf` | **M9.2 frontend:** durable queue, shared IndexedDB opener, cross-tab safety, queue dashboard, en/hi/mr |
| `820d2bb46` | **Security fix found while testing:** `GET /users/me` no longer serializes `hashed_password` |

No dependency upgrades. No AGPL-3.0 attribution change. GST and Razorpay remain
inactive (`GST-01/02/03/04/08` still blocked).

---

## 2. M9.1.1 - payment safety patch

**Problem.** `create_payment_intent` skipped the WAN probe for `method=crypto`,
then called `stripe.PaymentIntent.create` anyway. Stripe.js only *confirms* a
PaymentIntent client-side; the intent is created server-side, so crypto needed
the same gate as card.

**Fix.**

- New `back/app/wan_probe.py`: the single WAN detector.
  - Allowlisted DNS-over-HTTPS endpoints only (`dns.google`, `cloudflare-dns.com`).
    No user-supplied URL, so no SSRF surface.
  - 3 s timeout per endpoint, 10 s cached result (a dark WAN cannot hang a request
    twice in a row).
- `GET /system/capabilities`, `create_payment_intent` and `create_revolut_order`
  all call `wan_probe.wan_reachable()`. The status document and the payment gates
  cannot disagree.
- Gate covers card **and** crypto; `create_revolut_order` uses the same call.
- Verification calls (`stripe.PaymentIntent.retrieve`, `_revolut_retrieve_order`)
  are deliberately **not** gated: a blocked verification must not be skipped,
  because only verification may mark an order paid.
- Deterministic Stripe idempotency key
  `pi-{order_id}-{charge_cents}-{split_meta}-{crypto|card}` so a double click or
  a client retry cannot create a second intent.
- A blocked intent returns `503` and leaves the order unpaid: no payment leg, no
  `paid_at`, no optimistic success.
- Removed the function-scope `from app.settings import settings` (already imported
  at module level) and the duplicated inline probes.

---

## 3. M9.2 backend

### 3.1 Schema (additive, nullable)

`back/migrations/20261210120000_offline_idempotency_payload.sql`:

```sql
ALTER TABLE offline_order_idempotency
    ADD COLUMN IF NOT EXISTS payload_fingerprint VARCHAR(64),
    ADD COLUMN IF NOT EXISTS device_id VARCHAR(64),
    ADD COLUMN IF NOT EXISTS client_created_at TIMESTAMPTZ;
```

No row rewrite, no downtime, no backfill. Existing rows keep the pre-M9.2 replay
behaviour, which is documented in code as a `shortcut:` comment because a
fingerprint cannot be reconstructed after the fact.

### 3.2 Payload fingerprint (Q-01)

`offline_order_service.payload_fingerprint()` hashes a canonical JSON document
with `table_id`, `payment_intent`, `customer_name`, `notes`, and the sorted
`(product_id, quantity, notes)` lines. Prices are excluded because the client
never sends them.

Outcome:

- same key, same fingerprint → `duplicate`, original order returned;
- same key, different fingerprint → `idempotency_payload_conflict` → HTTP `409`
  with the original order id in the message;
- the original order and its lines are never modified.

### 3.3 Device attribution (Q-02)

`device_id` and `client_created_at` are accepted on `OfflineCashOrderCreate` and
stored on the ledger as metadata. Server `created_at` remains authoritative; a
device clock set to 2020 cannot backdate an order (asserted in tests). The device
id is never an idempotency substitute: two sales from one device need two keys.

---

## 4. M9.2 frontend

### 4.1 Store

- **New `offline-idb.ts`** owns the database: `pos_offline_v1`, version 2, stores
  `menu_cache` and `order_queue`. Previously both modules opened version 1 and
  each created only its own store, so whichever loaded first won and the queue
  store was missing — every queue write failed and only the `localStorage` mirror
  held the sale. Version 2 upgrades old databases and creates both stores.
- `offline-queue-idb.ts`: atomic per-item `appendQueueItem` / `updateQueueItem` /
  `removeQueueItems` instead of whole-array writes, so two tabs cannot overwrite
  each other's state. Writes throw on failure instead of being swallowed (Q-07).
- Migration merges legacy `localStorage` records by idempotency key and only
  deletes the legacy key once every record is in IndexedDB (Q-08). The old key
  `pos_offline_cash_queue_v1` is read-only for migration; the live mirror uses a
  new key so migrate/delete churn cannot fight it.
- A record with no idempotency key at all is dropped (it can never sync); a record
  that exists but is incomplete is kept as `failed` with `invalid_payload` so it
  stays visible (Q-11 dead loader removed).

### 4.2 Queue service

| Concern | Implementation |
|---------|----------------|
| Tenancy (Q-04) | `tenant_id` stamped at enqueue; flush sends only items whose owner tenant matches the logged-in user's tenant; pre-M9.2 items fall back to the cached menu tenant, never to "whoever is logged in" |
| Cross-tab (Q-03) | Web Locks (`pos_offline_queue_sync`, `ifAvailable`) + `BroadcastChannel` (`pos_offline_queue`) + per-item read-modify-write |
| Retry policy (Q-05) | Automatic for `pending` only; `failed` and `auth_required` need an explicit operator retry that keeps the same key |
| Stale claims (Q-06) | A `syncing` claim older than 120 s is reclaimed; the 15 s timer evaluates due-ness against the current clock instead of a memoized count |
| Storage failure (Q-07) | `storageError` signal drives a translated banner; a sale is never reported as safe when the write failed |
| Auth expiry (Q-10) | `401/403` → `auth_required`, queue pauses and asks for a login |
| Network/5xx | Stays `pending`, retried on the timer and on the browser `online` event |
| Other 4xx | `failed` with the server message, one bad record does not block the rest |
| History | Last 5 synced items kept for 1 h so staff can see the outcome |

### 4.3 Queue dashboard (Q-09)

`offline-cash-sale.component.ts` on `/staff/orders`:

- counts: total, pending, syncing, failed, auth-required; oldest pending age; last
  successful sync;
- per item: short reference, device-time creation, cash/card, amount **labelled
  "pending until the server confirms"** until synced, status, order id, translated
  failure reason, retry and discard;
- discard needs two taps (touch terminals, no native dialog);
- pending sales are never rendered as completed paid orders.

### 4.4 i18n

35 `OFFLINE.*` keys added to `en`, `hi`, `mr`; the previously untranslated
`OFFLINE.*` keys in hi/mr were translated too. No `OFFLINE` key is missing or
left identical to English in either locale (checked by a script, see the
acceptance report).

---

## 5. Verification (automated)

| Check | Command | Result |
|-------|---------|--------|
| Backend payment + offline suites | `pytest tests/test_offline_cash_order.py tests/test_payment_security.py tests/test_wan_payment_gating.py tests/test_public_satisfecho_delivery.py -q` | 43 passed |
| M9.1.1 alone (earlier run) | `pytest tests/test_wan_payment_gating.py tests/test_payment_security.py tests/test_public_satisfecho_delivery.py -q` | 35 passed |
| User serialization + offline + payments | `pytest tests/test_users_me_anonymous.py tests/test_payment_security.py tests/test_offline_cash_order.py -q` | 22 passed |
| Migration | `python -m app.migrate` | applied, schema version `20261210120000` |
| Capability document | live `GET /system/capabilities` | valid document, `offline_tier: T0`, providers `not_configured` |
| Frontend build | `npm run build` in the `front` container | success; only pre-existing budget warnings (initial 521.50 kB, `menu.component.scss` 43.62 kB) |
| i18n parity | `node scripts/check-i18n-parity.mjs` | OK, no orphan keys |
| Browser queue | `front/scripts/test-offline-queue.mjs` | 12/12 checks |

`tests/test_saas_billing.py` has 3 failures (config and webhook routes) that
reproduce on the pre-change tree; they are unrelated to this work.

## 6. Not verified - do not treat as done

- **No physical WAN-isolation run.** No network namespace or unplugged-uplink
  exercise was performed on the target hardware.
- **No printer or tablet acceptance.** Receipt/KOT printing and Android terminal
  behaviour under LAN conditions were not exercised here.
- **Safari/Web Locks fallback.** The fallback path (server dedupe only) is
  documented as a `shortcut:` comment and is not exercised; Chrome is the
  supported terminal.
- **macOS CI runner unavailable**, so CI is green on Linux and Windows only.

## 7. Known risks and deferred work

| Risk | Note |
|------|------|
| Browser storage cleared before sync | Unchanged: the queue lives in the browser profile |
| Two terminals, same real-world sale | Remaining protection is a distinct key plus day-close reconciliation |
| Legacy ledger rows have no fingerprint | A payload change under an old key is still accepted; backfill impossible |
| Dine-in offline ordering | Not supported; queue is takeaway only |
| Queued email, backup, provider outage handling | Deferred to M9.3 / M10 |
