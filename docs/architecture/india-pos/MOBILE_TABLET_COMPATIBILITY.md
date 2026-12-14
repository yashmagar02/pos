# India POS - Mobile and Tablet Compatibility Assessment

**Branch:** `india-pos-development`
**Scope:** staff POS workflows on tablets/phones, guest-facing screens, kitchen
display, PWA installation, reconnect/session recovery.
**Evidence labels:** see `CROSS_PLATFORM_COMPATIBILITY.md`.
**No physical tablet or phone was available.** Layout findings below come from
code inspection (viewport meta, CSS breakpoints, SVG pointer handling) plus the
desktop runtime acceptance; device-width measurements are listed as **not
measured** where applicable.

---

## 1. What the client is

- One Angular SPA over HTTPS. All routes are the same application; the only
  "mobile app" is a browser tab or a home-screen shortcut.
- `front/src/index.html` declares `width=device-width, initial-scale=1`.
- A service worker (`front/public/sw-offline-cache.js`) caches the app shell
  network-first and never caches `/api/`. Offline cash orders are queued in
  IndexedDB and flushed on the `online` event
  (`OfflineOrderQueueService`, `docs/0063-offline-capable-client.md`).
- **No web app manifest and no icon set**, so Chrome does not show "Install";
  iOS users can only "Add to Home Screen" without icon/splash metadata.

---

## 2. Workflow-by-workflow assessment

Legend: **Good** = touch-first / simple layout; **Usable** = works but dense;
**Desktop-oriented** = likely painful on a phone (not proven); **Not mobile** =
requires hardware or layout that cannot reasonably work on a phone.

| Workflow | Route | Tablet | Phone | Reason |
|----------|-------|--------|-------|--------|
| Staff login / password reset | `/login`, `/reset-password` | Good | Good | Simple form |
| Owner registration (first run) | `/register` | Good | Usable | Multi-field form; do once on a desktop |
| Dashboard | `/dashboard` | Usable | Desktop-oriented | KPI cards + tables, only 1 breakpoint |
| Tables floor plan | `/tables`, `/tables/canvas` | Good | Usable | SVG canvas with pointer events and `touch-action: none`; drag/drop editing is desktop-oriented |
| Order entry | `/orders` | Good | Usable | 9 touch-sized targets, 1 breakpoint; long product lists scroll |
| Waiter floor (read-only) | `/waiter` | Good | Usable | Dedicated read-only plan with pointer handling; built for a tablet carried by staff |
| Kitchen display | `/kitchen`, `/bar` | Good | Usable | Full-screen ticket columns, 3 touch-sized actions; a wall screen is the intended use |
| Split bill / payments | order detail | Usable | Desktop-oriented | Dense numeric UI; needs a deliberate phone pass |
| Reservations / waitlist | `/reservations`, `/waitlist/:tenantId` | Usable | Usable | Form + list; public waitlist is phone-friendly |
| Reports / exports | `/reports` | Desktop-oriented | Not mobile | Wide tables and Excel export; no breakpoints |
| Settings (printing, tenants, users, tax) | `/settings` | Desktop-oriented | Not mobile | 21 breakpoints exist but the screens are dense admin forms; configure once on a desktop |
| Products / catalog | `/products`, `/catalog` | Usable | Desktop-oriented | Grid + image upload; no breakpoints |
| Public menu (guest) | `/menu/:token`, `/public-menu/:tenantId` | Good | Good | Guest-facing by design |
| Booking (guest) | `/book/:tenantId` | Good | Good | Guest-facing by design |
| Customer portal | `/customer` | Good | Good | Guest-facing by design |
| Courier portal | `/courier` | Good | Good | Meant for phones in the field |
| Provider portal | `/provider` | Usable | Desktop-oriented | Catalogue management |

Rules used above:

- **Not mobile** is only assigned where the screen is an administrative table
  (reports) or needs hardware (printing setup). Everything else is assumed
  workable until measured.
- No screen was redesigned. This document records the current state.

---

## 3. Touch and layout facts (code inspection)

| Fact | Location |
|------|----------|
| `touch-action: none` + pointer events for the floor plan | `tables/waiter-floor.component.ts`, `tables/tables-canvas.component.ts` |
| Touch-sized controls in order editing (`min-height` ~44 px) | `orders/orders.component.ts` (9 matches) |
| Kitchen/bar ticket actions sized for touch | `kitchen-display/kitchen-display.component.ts` (3 matches) |
| Dense admin screens with many breakpoints | `settings/settings.component.ts` (21 `@media`) |
| Screens with **no** breakpoints at all | `products`, `reports`, `menu`, `book`, `public-menu`, `kitchen-display` |
| Offline app shell | `front/public/sw-offline-cache.js` |
| Offline cash queue + menu cache | `OfflineOrderQueueService` (IndexedDB) |

**Limitation:** the app is largely table/grid based. Without device-width
measurement, horizontal overflow on a 360-390 px phone screen is likely on
admin screens. Treat phone support for reports/settings as unsupported until a
measurement exists.

---

## 4. PWA installation

| Platform | Current state |
|----------|---------------|
| Android Chrome | Opens as a normal tab; no install prompt (no manifest). "Add to Home screen" creates a bookmark shortcut. |
| iOS/iPadOS Safari | "Add to Home Screen" works; no icon metadata, no splash screen. |
| Desktop Chrome/Edge | Install not offered; a normal shortcut works. |

The offline shell still functions in a browser tab. A real PWA install is a
small, separate task: add `manifest.webmanifest`, icons, and a service-worker
`fetch` handler for the manifest. It is **not done** and not claimed.

---

## 5. Network reconnection and session recovery

| Scenario | Behaviour | Evidence |
|----------|-----------|----------|
| LAN drops while a screen is open | Service worker serves the cached app shell; API calls fail; offline cash queue accepts orders | Unit-tested / simulated (`docs/0063-offline-capable-client.md`) |
| Connection returns | `online` event flushes queued cash orders | Unit-tested / simulated |
| Session expires / token refresh | Standard token refresh; a failed refresh returns to login | Verified on Windows (login + authenticated routes) |
| Server reboots (tablet stays on) | Tablets reconnect when the server is back; no data loss in PostgreSQL | **Verified on Windows** (host reboot recovery) |
| Device sleeps mid-order | Screen state is client-side only; unsaved form data is lost | Not tested |
| Same user on two tablets | Last write wins for editable order state; no conflict merge | Not tested |

**No offline queue exists for card payments or printing.** Printing requires the
LAN server and the print agent. Do not promise offline card payments or offline
receipt printing.

---

## 6. What cannot reasonably work on mobile

| Item | Why |
|------|-----|
| Hosting the server | PostgreSQL/Redis/FastAPI/HAProxy need a real host (see cross-platform matrix) |
| Reports and Excel exports | Wide tables; designed for a desktop |
| Settings / printer configuration | Dense admin forms; configure once on a desktop |
| Floor-plan editing (drag/resize tables) | Pointer-heavy canvas; read-only `/waiter` is the mobile view |
| Receipt/kitchen printing from the phone | Printing is server-side via the print agent; phones cannot reach the printer directly |
| USB/Bluetooth printer pairing | Not implemented |

---

## 7. Recommended next steps (not done here)

1. Measure the top 10 staff routes at 390×844 and 768×1024 with a real browser;
   record horizontal overflow and tap-target size.
2. Add a manifest + icons so Android/desktop can install the POS properly.
3. Do one deliberate phone pass on split bill (the only high-frequency workflow
   that is desktop-oriented today).
4. Test on one real Android tablet and one iPad against the restaurant LAN,
   including CA trust and reconnect after a server reboot.
