# India POS - Offline Architecture

**Status:** M9.1 delivered (WAN-independent core + payment gating); M9.2 delivered (browser queue reliability)
**Companion:** `M9_2_GAP_ANALYSIS.md`, `M9_2_IMPLEMENTATION_REPORT.md`, `M9_2_ACCEPTANCE_TEST_REPORT.md`, `DEPLOYMENT_ARCHITECTURE.md`, `SYSTEM_ARCHITECTURE.md`, `PAYMENT_ARCHITECTURE.md`, `adr/ADR-0004-offline-scope.md`

---

## 1. Two different problems, often confused

| Problem | What fails | What must keep working | Current support |
|---------|------------|------------------------|-----------------|
| **WAN outage on a LAN deployment** | Internet link, Razorpay, Revolut, Stripe, remote backup, email | Billing, KOT, settlement, GST invoice, printing, day close | Server-side WAN gate + capability document (M9.1); proven by backend tests, not by a physical WAN-isolation run |
| **Local server unreachable** | The backend itself | Takeaway cash sale, then sync | IndexedDB queue with cross-tab safety and a staff dashboard (M9.2) |

The commercial promise is the first problem. The second is a degraded fallback.

```mermaid
flowchart TB
  subgraph A [Normal]
    BA[Terminal] -->|LAN HTTP| SA[Local server]
    SA --> PA[(Postgres)]
    SA -. optional .-> WAN[WAN services]
  end
  subgraph B [WAN down]
    BB[Terminal] -->|LAN HTTP| SB[Local server]
    SB --> PB[(Postgres)]
    SB -. blocked .-> WANB[Razorpay and remote backup]
  end
  subgraph C [Server down]
    BC[Terminal] --> IDB[(IndexedDB queue)]
    IDB -->|when server returns| SC[Local server]
  end
```

---

## 2. Current implementation (verified)

| Component | File | Behavior |
|-----------|------|----------|
| Connectivity signal | `front/src/app/services/connectivity.service.ts` | Browser online state, server `/health` probe, and the server capability document (WAN + providers) |
| Queue | `front/src/app/services/offline-order-queue.service.ts` | Durable IndexedDB queue, tenant-stamped, cross-tab safe, per-item status |
| Queue store | `front/src/app/services/offline-queue-idb.ts` | Atomic per-item read-modify-write; throws on failure instead of losing a sale |
| Shared DB opener | `front/src/app/services/offline-idb.ts` | One database `pos_offline_v1` at version 2 with both stores |
| Menu cache | `front/src/app/services/offline-menu-idb.ts` | Store `menu_cache`, key `staff_menu`, tenant id, 2 hour staleness |
| Device id | `front/src/app/services/device-id.service.ts` | Random per-installation id, metadata only |
| Service worker | `front/src/app/services/offline-service-worker.service.ts` | Shell caching |
| Offline sale UI | `front/src/app/orders/offline-cash-sale.component.ts` | Takeaway cash or deferred card, plus the queue dashboard |
| Sync endpoint | `POST /orders/offline-cash` | `back/app/main.py` |
| Sync logic | `back/app/offline_order_service.py` | Server resolves products and prices, creates order, idempotent with payload fingerprint |
| Idempotency ledger | `offline_order_idempotency` | Unique `(tenant_id, idempotency_key)`; `payload_fingerprint`, `device_id`, `client_created_at` |
| WAN detector | `back/app/wan_probe.py` | One allowlisted HTTPS probe, 3 s per endpoint, 10 s cache |
| Payment intent | `cash` or `card` | `card` means unpaid deferred, no card data stored |

### 2.1 Verified properties that are good and must be preserved

1. **The client sends product ids and quantities, not prices.** The server resolves prices from the catalog, so a stale menu cache cannot change the amount charged.
2. **Idempotency is enforced in the database.** A duplicate sync returns the existing order, and an orphaned key is an error, not a silent duplicate.
3. **A replayed key with different contents is rejected.** The ledger stores a SHA-256 payload fingerprint; same key plus different sale returns `409 idempotency_payload_conflict` instead of silently accepting it (M9.2).
4. **No card data is stored offline.** Deferred card creates an unpaid order with a note.
5. **Cash sync writes a payment leg**, so the ledger is consistent with online settlement.
6. **Tenant scoping is checked** on the table and product resolution, and every queue item is stamped with its tenant at enqueue time.
7. **A sale that could not be persisted is not reported as safe.** IndexedDB write failures surface a translated banner and the queue is not claimed to be durable.

### 2.2 Verified limitations

| Limitation | Consequence |
|------------|-------------|
| Takeaway only | Dine-in tables cannot be settled offline in the browser path |
| No offline invoice | Numbering and GST issuance require the server |
| No offline KOT | Kitchen ticket printing requires the server queue |
| 2 hour menu staleness | A product removed or repriced may still appear offline |
| No split bill | One cash amount per queued sale |
| Browser storage can be cleared | Data loss if the device is wiped before sync |
| Browser queue is per installation, not per device identity | `device_id` is attribution metadata, not authentication |

These limitations are acceptable **only** if the LAN server is the normal path. They are not acceptable as the offline story for a LAN deployment.

---

## 3. Target offline architecture

### 3.1 Capability tiers

| Tier | Definition | Requirement |
|------|------------|-------------|
| T0 | Full function | Server and WAN reachable |
| T1 | LAN degraded | Server reachable, WAN down |
| T2 | Server unreachable | Only browser queue |
| T3 | Terminal offline and server offline | Nothing works; manual paper fallback |

The product must be explicit about the tier it is in.

### 3.2 Tier 1: LAN degraded (the core promise)

| Capability | Behavior |
|------------|----------|
| Login | Works; JWT issued by local server |
| Order taking | Works |
| KOT printing | Works through server to LAN printer |
| Settlement cash | Works |
| Settlement card terminal | Works if terminal is standalone; recorded manually |
| Settlement UPI or online | Disabled with a clear message |
| GST invoice | Works, local numbering |
| Receipt printing | Works |
| Split bill | Works |
| Inventory deduction | Works |
| Day close | Works; provider settlement reconciliation deferred |
| Backup | Queued to local disk; offsite deferred |
| Email invoice | Disabled; queued or printed |
| Reports | Works from local data |

Implementation requirements:

1. The UI must detect **WAN reachability separately from server reachability**. `connectivity.service.ts` combines the browser online state, a backend `/health` probe, and the capability document. The browser state alone is never treated as proof that the WAN is up.
2. The server exposes a capability document, `GET /system/capabilities`, listing which payment methods and integrations are currently usable. It reports `local_server`, `wan.status`, per-provider integration state, and the offline tier. The UI caches it and refreshes on reconnect.
3. **One WAN detector.** `back/app/wan_probe.py` probes allowlisted HTTPS DNS-over-HTTPS endpoints with a 3 s timeout per endpoint and caches the result for 10 s. The capability endpoint and the payment paths call the same function, so the status document and the payment gate cannot disagree. There is no user-supplied probe URL.
4. Provider calls are never attempted when the WAN probe fails. `create_payment_intent` (card **and** crypto) and `create_revolut_order` return `503` before any external call. Verification calls (`PaymentIntent.retrieve`, `_revolut_retrieve_order`) are deliberately not gated: they must never mark an order paid on an assumption.
5. Stripe intents carry a deterministic `idempotency_key` (`pi-{order}-{amount}-{split}-{crypto|card}`), so a double click or a retried request cannot create a second intent.
6. Remote backup and email are queued with bounded retry and visible status (not in M9.2).
7. No core billing action depends on an external HTTP call.

### 3.3 Tier 2: server unreachable

Keep the existing browser queue, harden it:

| Change | Reason | State |
|--------|--------|-------|
| Support dine-in table orders, not only takeaway | A terminal may lose the server while a table is open | Not in M9.2 (deferred) |
| Show pending queue count and oldest age | Staff must know what is unsynced | M9.2 |
| Warn when browser storage refuses the write | Prevent silent loss | M9.2 |
| Include a device identifier in the queue record | Support and audit attribution | M9.2 (`device_id`, metadata only) |
| Per-item sync outcome with retry and translated reason | Staff must know what failed | M9.2 |
| Cross-tab safety | Two tabs must not claim the same item | M9.2 (Web Locks + BroadcastChannel) |
| Tenant stamp on every item | A shared terminal must never sync another tenant's sale | M9.2 |
| Server re-resolves prices and rejects unknown products | Already true; keep and surface the error | M9.2 (error text shown) |

Queue lifecycle (M9.2):

```
pending --claim--> syncing --ok--> synced
   ^                  |--network/5xx--> pending (auto retry, 15 s timer)
   |                  |--401/403--> auth_required (pause; operator logs in)
   |                  |--4xx validation--> failed (operator retry or discard)
   +---- explicit operator retry (keeps the original idempotency key) ----+
```

- Automatic retry applies to `pending` only, plus a `syncing` claim older than 120 s (tab crash recovery).
- A `failed` or `auth_required` item is never retried automatically and never deleted automatically.
- Retry never changes the idempotency key, so the server still deduplicates.

Tier 2 is a fallback. It must not be marketed as the offline guarantee.

### 3.4 Tier 3: both down

No software guarantee. The runbook provides a paper pad with pre-printed bill numbers and a manual reconciliation procedure. This is honest and matches how restaurants actually operate.

---

## 4. Synchronization model

### 4.1 No field-level merge

Orders are created on one device and synced once. There is no distributed editing of the same order across devices while offline. This avoids conflict resolution entirely.

Rule: an order that exists on the server can only be modified while the device is online. Offline devices may create new orders, not edit existing ones.

### 4.2 Sync protocol

```mermaid
sequenceDiagram
  participant Dev as Terminal
  participant Q as Local queue
  participant API as Server
  participant Led as Idempotency ledger

  Dev->>Q: enqueue sale with key and tenant id
  Note over Q: claim item, 15 s timer retries pending
  Q->>API: POST /orders/offline-cash (key, device id, device time)
  API->>Led: lookup (tenant, key)
  alt key exists, same fingerprint
    Led-->>API: existing order
    API-->>Q: duplicate plus order id
  else key exists, different fingerprint
    Led-->>API: existing order
    API-->>Q: 409 idempotency_payload_conflict
  else new
    API->>API: resolve products and prices
    API->>API: create order and payment leg
    API->>Led: insert key, order id, fingerprint
    API-->>Q: created plus order id
  end
  Q->>Dev: mark synced or show the failure reason
```

### 4.3 Ordering and time

- Queued items carry the device timestamp for display only.
- The server sets `created_at`, `business_date`, and invoice time.
- A device with a wrong clock cannot corrupt reports.
- Queue drains oldest first.

### 4.4 Failure handling

| Error | Response |
|-------|----------|
| Network failure | Stay `pending`; retried by the 15 s queue timer and on the browser `online` event |
| 5xx | Stay `pending`; retried like a network failure |
| 4xx validation | `failed`; explicit operator retry or discard, never automatic |
| Unknown product | `failed` with the server message; operator retries after fixing the catalog |
| Duplicate (same key, same payload) | Treated as success, existing order shown |
| Same key, different payload | `409` conflict: the item is `failed` with an explicit message; never auto-accepted |
| Auth expired | `auth_required`: queue pauses and the UI asks for a login |
| Tenant mismatch | `failed` with `tenant_mismatch`; the item is left for the owning tenant, not sent |
| Storage write failed | Banner; the sale is not claimed to be safe |

---

## 5. Numbering and fiscal integrity offline

| Concern | Design |
|---------|--------|
| Invoice number | Allocated by the local server at issuance; never by the browser |
| Offline browser sale | No invoice until sync; then issued normally |
| Deferred card | Unpaid, so no invoice until captured |
| Restore | Numbering restored with data; integrity check on start |
| Duplicate sync | One order, one invoice |

There is no client-side invoice numbering. This is deliberate: a browser cannot be trusted to allocate a legal sequence.

---

## 6. Menu and price cache

| Aspect | Design |
|--------|--------|
| Scope | Active products, categories, modifiers, tax profiles, printer routing |
| Storage | IndexedDB, tenant-scoped |
| Staleness | 2 hours currently; configurable |
| Refresh | On login, on reconnect, on demand, and after any catalog change event |
| Price authority | Server on sync; cached price is display only |
| Tax authority | Server on sync |
| Removed product | Sync rejects the line with a clear error |

The cache must include GST profile data for correct display, but the server recomputes tax on sync.

---

## 7. Device and identity

| Concern | Design |
|---------|--------|
| Device identity | `device_registration` with stable device id and role (planned). The browser queue uses a random per-installation `device_id` sent to the ledger as metadata (M9.2); it is not an authentication factor and never replaces the idempotency key |
| Offline login | Not supported. A user must have logged in at least once on the device; the JWT refresh window governs how long the session survives |
| Token lifetime | Short access token, refresh rotation; offline queue pauses when refresh fails |
| Shared terminal | Staff switch user while online; queue is attributed to the user who created it |
| Device loss | Owner can deactivate the device; queued unsynced data is lost, which is documented |

---

## 8. Testable requirements

Each requirement is written so it can become an automated or scripted test.

| ID | Requirement | Test |
|----|-------------|------|
| OF-01 | With WAN blocked and LAN up, a dine-in order can be created, fired, settled in cash, invoiced, and printed | Scripted chaos test with network namespace blocking egress |
| OF-02 | With WAN blocked, UPI and online card options are disabled in the UI within 10 seconds of detection | UI test with stubbed probe |
| OF-03 | With WAN blocked, no request to Razorpay is attempted | Proxy log assertion |
| OF-04 | With WAN blocked, day close completes and totals match settled orders | Integration test |
| OF-05 | With the server stopped, a takeaway cash sale queues and survives a browser restart | Puppeteer test with server stopped |
| OF-06 | Restarting the server and restoring connectivity syncs the queue exactly once | Integration test with duplicate POST |
| OF-07 | A queued sale with an unknown product fails visibly and does not create a partial order | Integration test |
| OF-08 | Two terminals queue sales with distinct keys and both sync | Integration test |
| OF-09 | Server clock is authoritative; a device with a skewed clock does not alter `business_date` | Integration test with manipulated client time |
| OF-10 | Queue drains in order and reports per-item outcome | Unit plus UI test |
| OF-11 | Restore from backup preserves invoice numbering continuity | Restore drill plus integrity check |
| OF-12 | Capability document reflects WAN state and provider health | API test |
| OF-13 | With the WAN down, no Stripe (card or crypto) and no Revolut order is created | `back/tests/test_wan_payment_gating.py` |
| OF-14 | A queued sale survives a reload and is visible in a second tab of the same installation | `front/scripts/test-offline-queue.mjs` |
| OF-15 | Same key with a different payload is rejected with `409`; the original order is unchanged | `back/tests/test_offline_cash_order.py` |
| OF-16 | A permanent validation error is not retried automatically and requires an explicit retry | Queue code path; verified by review and by OF-14's pending-only auto retry |

---

## 9. Observability

| Signal | Where |
|--------|-------|
| Current tier | Header badge in staff UI |
| Pending queue count, oldest age, last sync | Offline sale card on `/staff/orders` (M9.2) |
| Per-item status, amount marked pending, failure reason | Same card; retry and discard per item |
| Last backup success | Dashboard |
| Provider reachability | Capability document and diagnostics page |
| Clock drift | Warning at login and day close |

Staff must never wonder whether a sale is recorded. The UI answers that question directly.

---

## 10. Risks

| Risk | Severity | Mitigation |
|------|----------|------------|
| Browser storage cleared before sync | High | Staff warning in the queue panel (M9.2.1); sync aggressively; day-close reconciliation; proven destructive by `test-offline-queue-storage-loss.mjs`. No recovery is promised - the operator procedure is in `docs/0063-offline-capable-client.md`. Second-copy policy is open decision M9-ACC-02 |
| Two terminals create duplicate real-world sales | Medium | Distinct keys, staff training, day-close reconciliation |
| Stale menu shows removed item | Medium | Short staleness, server rejection with clear message |
| Server disk full during offline period | High | Disk alerts, log rotation, backup pruning |
| Local server clock drift | Medium | NTP, drift warning, monotonic sequence |
| Staff assume online payment worked offline | High | Server-side WAN gate on every provider call (M9.1); explicit disabled state; a blocked intent leaves the order unpaid |
| Power loss mid-transaction | Medium | PostgreSQL durability, UPS |
| Backup not verified | High | Weekly automated restore check |

---

## 11. Open offline questions

| ID | Question | Blocks |
|----|----------|--------|
| OQ-01 | Is the browser queue needed at all in Model A, or should terminals fail closed when the server is down? | Tier 2 scope |
| OQ-02 | Should dine-in offline ordering be supported, given table state conflicts? | Tier 2 expansion |
| OQ-03 | What is the maximum acceptable queue age before the UI blocks new offline sales? | Policy |
| OQ-04 | Is a local Wi-Fi access point allowed for terminals, or must they be wired? | Deployment |
| OQ-05 | Who is authorized to force-sync or discard a stuck queue item? | Permissions |
