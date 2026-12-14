# M9.2.1 - Field Acceptance Report

**Branch:** `india-pos-development`
**Environment used for executed tests:** local Docker stack
(`docker compose -f docker-compose.yml -f docker-compose.dev.yml`), app on
`http://127.0.0.1:4202`, PostgreSQL 18 in a container, Chrome via `puppeteer-core`
(headless), Windows host.
**Companion:** `M9_2_1_API_SECURITY_AUDIT.md`, `M9_2_1_PAYMENT_IDEMPOTENCY_REPORT.md`,
`M9_2_1_COMPLETION_REPORT.md`.

This report separates three things that are easy to blur:

1. **automated evidence** - executed here, reproducible, listed with commands;
2. **physical acceptance** - needs a restaurant LAN, a real internet cut, printers,
   a tablet and a KDS screen; **NOT executed here**;
3. **known behavior found while testing** - documented, not hidden.

No physical printer, KDS, tablet or WAN-isolation claim is made in this document.

---

## 1. Executed: local server down, queue durability, recovery

Script: `front/scripts/test-offline-queue-server-down.mjs` (new in M9.2.1).
It stops the real `pos-back` container (a refused connection, not an aborted
request), and always restarts it in `finally`.

```
cd front
LOGIN_EMAIL=... LOGIN_PASSWORD=... node scripts/test-offline-queue-server-down.mjs
```

Result: **19/19 checks passed**.

| Step | Check | Result |
|------|-------|--------|
| 1 | Orders page loads with a cached product list | PASS |
| 2 | Backend stopped, `/api/health` unreachable | PASS |
| 3 | Sale queued while the server is down; has an idempotency key | PASS |
| 3 | Sale is durable in IndexedDB, status `pending`, no server order id | PASS |
| 4 | Page reload lands on `/login` (see section 5) | PASS |
| 4 | Queued sale survives the reload, still not `synced` | PASS |
| 5 | Backend restarted, health 200 | PASS |
| 6 | Sale syncs automatically, same key, server order id recorded | PASS |
| 7 | Duplicate submission (same key + payload, posted twice) returns the original order (200/200, same id) | PASS |
| 8 | Expired session parks the sale as `auth_required`, not `synced` | PASS |
| 8 | Retry after re-login syncs it, key unchanged | PASS |

## 2. Executed: browser site data cleared before synchronization

Script: `front/scripts/test-offline-queue-storage-loss.mjs` (new in M9.2.1).
Clears IndexedDB + localStorage through CDP, exactly what Chrome's "Clear site
data" does to the queue.

```
cd front
LOGIN_EMAIL=... LOGIN_PASSWORD=... node scripts/test-offline-queue-storage-loss.mjs
```

Result: **8/8 checks passed**.

| Check | Result |
|-------|--------|
| Sale queued while the sync endpoint is blocked, status `pending` | PASS |
| Storage warning is rendered in the queue panel | PASS |
| IndexedDB queue is empty immediately after the clear | PASS |
| Queue is still empty after reload; no row rendered | PASS |
| The UI never shows the lost sale's reference (no false "saved") | PASS |
| A second reload does not resurrect it | PASS |

Conclusion: clearing browser data **destroys unsynchronized sales**. The product
warns staff, and it does not claim recovery. Only an operator-held copy (a printed
receipt, a server order id, the day-close log) can resolve such a sale afterwards -
which is why the warning is in the queue panel and not in a help page.

## 3. Executed: regression set for the changes in this milestone

```
python -m pytest tests/test_api_response_secrets.py tests/test_payment_idempotency.py \
  tests/test_wan_payment_gating.py tests/test_payment_security.py \
  tests/test_offline_cash_order.py tests/test_settings_defaults.py \
  tests/test_tenant_logo_svg.py tests/test_tenant_ui_modules.py \
  tests/test_tenant_currency.py tests/test_tenant_smtp_test_email.py \
  tests/test_public_tenants_list.py tests/test_user_password_update.py \
  tests/test_users_me_anonymous.py -q
```

**76 passed.** Plus:

| Check | Result |
|-------|--------|
| M9.2 queue regression `front/scripts/test-offline-queue.mjs` | 12/12 PASS |
| Frontend production build (`npm run build` in `front`) | success, only the pre-existing `menu.component.scss` budget and `dijkstrajs` CommonJS warnings |
| i18n parity `node scripts/check-i18n-parity.mjs` | OK (en/hi/mr include `OFFLINE.QUEUE_STORAGE_WARNING`) |
| Live `GET /tenant/settings` and `GET /users/me` (owner session) | no bcrypt hash, no `hashed_password`, secrets masked |

---

## 4. NOT executed: physical WAN-outage acceptance (Phase 3)

**Status: PENDING.** There is no restaurant LAN, no controllable internet cut and
no printer/KDS hardware in this environment. Nothing below is claimed as passed.

### Required setup

* Pilot site with the POS server on the restaurant LAN, one staff terminal, KOT
  printer, receipt printer, one tablet, one KDS display.
* A way to cut the WAN that leaves the LAN intact: unplug the router's WAN/uplink
  cable, or block the uplink at the firewall. **Do not** disable the LAN switch or
  the server's NIC.
* A phone with mobile data for a clock, and this checklist printed on paper.

### Procedure (record each row, screenshot the UI, photograph the paper output)

| # | Step | Expected |
|---|------|----------|
| 0 | With WAN up: log in, open `/staff/orders`, confirm the capability badge `online` | badge ok, products cached (the cache refreshes on each orders visit) |
| 1 | Cut WAN. Wait 15 s, refresh the capability document | state becomes `wan_degraded`, not `server_unreachable` |
| 2 | Staff login with a fresh browser session while WAN is down | login succeeds (auth is LAN-local) |
| 3 | Create a dine-in order on a table | order is created, appears in the list |
| 4 | Create a take-away order | created |
| 5 | Cash settlement of the dine-in order | order marked paid, leg recorded, receipt prints |
| 6 | Split cash settlement (two partial legs) | both legs recorded, order paid only when covered, receipt shows both |
| 7 | KOT generation and physical print | ticket prints on the KOT printer with the right station |
| 8 | Receipt generation and physical print | legible Devanagari, correct totals |
| 9 | KDS display updates | ticket appears/clears within the normal interval |
| 10 | Inventory impact (if stock tracking is on) | deduction matches the sold lines |
| 11 | Reports and day close for the shift | totals match the paper receipts; day close completes |
| 12 | Try card / crypto / Revolut checkout | provider options are unavailable, server returns 503, no intent is created |
| 13 | Restore WAN, wait for the next capability refresh | badge returns to `online`; a later card payment works |
| 14 | Restart the browser while WAN is still down and there is a pending offline sale | see section 5 - expect `/login`, queue intact |

### What counts as evidence

Screenshots of each UI state, photographs of the printed KOT and receipt, the
day-close summary, and the `pos-back` log lines for the shift (no provider calls
in the WAN-down window). Store them with the pilot acceptance pack; this file is
the procedure, not the evidence.

---

## 5. Known behavior found while testing (documented, not a defect left silent)

**Reloading the browser while the local server is down sends staff to `/login`.**

The session identity (`GET /users/me`) lives in memory only, so after a reload the
app has no cached user and `authGuard` redirects to `/login`. Consequences:

* queued sales are **not lost** - IndexedDB is authoritative and they sync after
  the server returns (proven in section 1);
* but staff cannot see or add offline sales until the server is reachable again,
  because the queue panel needs an authenticated session.

This is acceptable for the current claim ("billing survives WAN loss while the LAN
server is reachable"): a server outage is a different, shorter-lived failure. It is
listed here because an operator will hit it if they restart the browser during a
server outage, and the runbook must say so rather than promise offline operation
without a server.

If the pilot needs "keep selling while the server is down and the page reloads", a
cached-identity fallback plus a read-only queue view is an M9.3/M10 design
decision, not something to bolt on here.

---

## 6. NOT executed: everything that needs hardware

| Item | Why it is pending | Owner |
|------|-------------------|-------|
| KOT / receipt physical print during WAN cut | no printer attached to this environment | pilot site |
| Devanagari raster legibility on thermal paper | same | pilot site |
| Cash drawer kick on cash settlement | same | pilot site |
| KDS screen update latency | no KDS display | pilot site |
| Tablet/phone on the LAN (second device) | no second device | pilot site |
| Docker Desktop auto-start after a host reboot | needs the actual POS host | installer |
| Real WAN-cut capability timing (how long the badge takes to flip) | needs a controllable uplink | pilot site |

See `PRINTER_HARDWARE_ACCEPTANCE_CHECKLIST.md` and `PENDING_DECISIONS.md`
(HW-01, HW-02, XP-03, M9-ACC-01).

---

## 7. Re-running this report

```
# backend
docker compose --env-file config.env.example -f docker-compose.yml \
  -f docker-compose.dev.yml exec -T back python -m pytest <files above> -q

# browser (from front/)
LOGIN_EMAIL=... LOGIN_PASSWORD=... node scripts/test-offline-queue.mjs
LOGIN_EMAIL=... LOGIN_PASSWORD=... node scripts/test-offline-queue-server-down.mjs
LOGIN_EMAIL=... LOGIN_PASSWORD=... node scripts/test-offline-queue-storage-loss.mjs
```

`test-offline-queue-server-down.mjs` stops and restarts `pos-back`; do not run it
against a shared or production stack. `OFFLINE_TEST_SKIP_DOCKER=1` runs the queue
and reload checks only.
