# M9.2 - Offline Queue Reliability: Acceptance Test Report

**Branch:** `india-pos-development`
**Environment:** local Docker stack (`docker compose -f docker-compose.yml -f docker-compose.dev.yml`), app on `http://127.0.0.1:4202`, Chrome headless via `puppeteer-core`, PostgreSQL in the container.
**Companion:** `M9_2_IMPLEMENTATION_REPORT.md`, `M9_2_GAP_ANALYSIS.md`

This report separates **automated evidence** from **manual evidence**. Only the
automated section was executed. No physical network, printer or tablet test was
run, so nothing below claims hardware or real-WAN acceptance.

---

## 1. Automated evidence (executed)

### 1.1 Backend

Command (in the `back` container):

```
python -m pytest tests/test_offline_cash_order.py tests/test_payment_security.py \
  tests/test_wan_payment_gating.py tests/test_public_satisfecho_delivery.py -q
```

Result: **43 passed**, 2 framework deprecation warnings.

Additional targeted run after the security fix:

```
python -m pytest tests/test_users_me_anonymous.py tests/test_payment_security.py \
  tests/test_offline_cash_order.py -q
```

Result: **22 passed**.

Coverage added by M9.1.1 (`tests/test_wan_payment_gating.py`):

| Test | Asserts |
|------|---------|
| `test_uses_allowlisted_urls_only` | only `WAN_PROBE_URLS` are requested, all `https://` |
| `test_bounded_timeout_and_unreachable` | every attempt carries a timeout ≤ 3 s; every endpoint is tried |
| `test_result_is_cached` | a second call inside the cache window does not probe again |
| `test_card_intent_not_created_when_wan_down` | `503`, Stripe never called |
| `test_crypto_intent_not_created_when_wan_down` | regression: crypto used to skip the gate; now `503`, Stripe never called |
| `test_revolut_order_not_created_when_wan_down` | `503`, Revolut never called |
| `test_card_intent_created_when_wan_up` | `200` with the intent id |
| `test_crypto_intent_created_when_wan_up` | `payment_method_types == ["crypto"]` |
| `test_no_order_paid_when_wan_down` | order unpaid, no payment leg |

Coverage added by M9.2 (`tests/test_offline_cash_order.py`):

| Test | Asserts |
|------|---------|
| `test_same_key_different_payload_returns_conflict` | `409`, message names the original order, original order still has 1 line of quantity 2, no second order |
| `test_same_key_changed_payment_intent_is_conflict` | cash → card under one key is a conflict, not a replay |
| `test_device_id_and_client_time_recorded_as_metadata` | ledger stores `device_id` and a 64-char fingerprint; a 2020 device timestamp cannot backdate the order |
| `test_device_id_is_not_an_idempotency_substitute` | two keys from one device produce two orders |

Security regression (`tests/test_users_me_anonymous.py`):

| Test | Asserts |
|------|---------|
| `test_users_me_omits_password_and_otp_secret` | authenticated `/users/me` has no `hashed_password`, no `otp_secret`, and the hash string does not appear in the body |

Live check after restarting the `back` container (session cookie from `POST /api/token`):
`GET /api/users/me` returns the user document with no `hashed_password` and no
`otp_secret` field. Before the fix the same request returned a `$2b$12$…` bcrypt
hash, which is how the leak was found.

### 1.2 Database migration

```
python -m app.migrate
```

Result: `20261210120000_offline_idempotency_payload.sql` applied; schema version
`20261210120000`. The migration is additive and ran on a populated database.

### 1.3 Capability document (live server)

`GET /system/capabilities` from inside the backend container returned a valid
document on the running stack:

```json
{"local_server":"available","wan":{"status":"reachable",...},
 "integrations":{"stripe":"not_configured","razorpay":"not_configured",
 "revolut":"not_configured","smtp":"not_configured","remote_backup":"not_configured",
 "local_backup":"available"},"offline_tier":"T0","server_time":"..."}
```

The `wan.status` value comes from the shared `wan_probe` module, the same one the
payment gates call.

### 1.4 Frontend build

```
npm run build   # inside the front container
```

Result: success. Only pre-existing warnings: initial bundle 521.50 kB (budget
500 kB) and `menu.component.scss` 43.62 kB (budget 40 kB).

### 1.5 i18n

```
node scripts/check-i18n-parity.mjs
```

Result: `OK: no orphan keys, English values non-empty, JSON valid`. A targeted
check over the `OFFLINE` namespace reports **no key missing and no key left
identical to English** in `hi` or `mr`.

### 1.6 Browser queue (Puppeteer, real IndexedDB)

```
cd front
BASE_URL=http://127.0.0.1:4202 LOGIN_EMAIL=... LOGIN_PASSWORD=... \
  node scripts/test-offline-queue.mjs
```

Result: **12/12 checks passed**.

| # | Check | What it proves |
|---|-------|----------------|
| 1 | sale landed in IndexedDB | the queue is durable, not in-memory |
| 2 | queue item has an idempotency key | a UUID-derived key ≥ 8 chars |
| 3 | item is not marked synced while the server was unreachable | no optimistic success; the POST was aborted, status stays `pending`/`syncing` |
| 4 | queue survived reload | IndexedDB survives a full page reload |
| 5 | row shows as pending after reload | the UI does not upgrade a queued sale to paid |
| 6 | queued sale visible in a second tab | same installation, shared store |
| 7 | second tab reflects the sync without a reload | `BroadcastChannel` propagation |
| 8 | item is synced after release | automatic retry after the network returns |
| 9 | idempotency key unchanged by retry | retry reuses the key |
| 10 | server order id recorded | the server confirmed the order |
| 11 | device id generated (`dev-…`) | per-installation id exists |
| 12 | device id reused after reload | it is stable, not regenerated per page load |

Test mechanics worth recording: the sync `POST` is aborted with Puppeteer request
interception, so this exercises a real network failure without stopping the
server. A second tab is opened and kept open to exercise the cross-tab lock and
the broadcast, then the block is released and the sync is observed from IndexedDB
(the authoritative store) before the DOM is checked.

---

## 2. Manual evidence (NOT executed)

The following items are part of the M9.2 scope but were **not** run. They must not
be reported as accepted.

| Item | Why it is still open |
|------|----------------------|
| Physical WAN isolation (unplug uplink, keep LAN) | No controlled network test on real hardware |
| Cash sale with the backend stopped, then restart and sync | Browser-side is automated (request interception), server-stop variant not run |
| Receipt and KOT printing while the WAN is down | Requires the printer hardware |
| Android tablet / touch discard flow | Requires the device |
| Day close after a WAN outage | Not exercised |
| CMYK/GST invoice continuation | GST activation remains blocked by CA decisions |
| macOS CI job | No macOS runner available; CI is green on Linux and Windows |

## 3. Pre-existing failures observed (not caused by this work)

`tests/test_saas_billing.py` fails 3 tests (config endpoint, webhook signature,
webhook happy path) on the untouched baseline as well; the failures reproduce with
the pre-change `models.py` restored. They are unrelated to M9.2.

## 4. Verdict

M9.2 is **code-complete and automated-test-clean** for the browser queue, the
sync conflict rules, the payment WAN gate and the queue UI. It is **not**
hardware-validated and **not** WAN-isolation-validated, and GST/Razorpay remain
inactive by design.
