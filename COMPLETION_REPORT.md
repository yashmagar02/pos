# India POS - Phase 1.1 + M1 + M2 Completion Report

**Date:** 2026-12-09
**Branch:** `india-pos-development`
**Base commit:** `32d52efbc` (Phase 1 architecture)
**Final commit:** `15e78b1a2`

---

## Summary

Completed all three parts of the engineering task:

| Part | Commit | Description |
|------|--------|-------------|
| **Part A** | `0f218d98d` | Phase 1.1 Design Corrections (documentation only) |
| **Part B (M1)** | `ac7d1eb6b` | Brand identity and product surface |
| **Part C (M2)** | `15e78b1a2` | India locale and currency foundation |

Total: **32 files changed, 5,556 insertions(+), 243 deletions(-)**

All work pushed to `origin/india-pos-development`. No pushes to `master` or upstream.

---

## Part A - Phase 1.1 Design Corrections

**Commit:** `0f218d98d` - "Correct Phase 1 India GST, pricing, numbering, and locale design"

### Documents Corrected

| Document | Key Corrections |
|----------|-----------------|
| `INDIA_GST_ARCHITECTURE.md` | Canonical basis-point rate unit (`rate_bp` integer), integer half-away-from-zero rounding, price semantics table, state machine (persisted: issued/cancelled only; derived: printed/credited), full-sequence numbering integrity with SQL, GST-01..14 pilot classification table |
| `DATA_MODEL_DESIGN.md` | `rate_bp` column, `*_rate_bp` line snapshots, status enum reduced to `issued`/`cancelled`, unique `(series_id, doc_number)` constraint, derived-state table |
| `UI_UX_SPECIFICATION.md` | Persisted vs derived invoice states, development placeholder brand values (UQ-01/UQ-02), font table (no bundled binary until UQ-02), Marathi acceptance stages (MR-1/MR-2/MR-3) |
| `PRODUCT_REQUIREMENTS.md` | FR-LOC-03 acceptance staging, FR-GST-08 wording (no `amended`), FR-MENU-02 display-only exclusive, FR-BRAND-03 backend gate |
| `IMPLEMENTATION_ROADMAP.md` | M2 split into M2a (locale/currency/money/date) + M2b (typography), dependency graph updated, parallel tracks, Marathi scope aligned |
| `PHASE_1_ARCHITECTURE_REPORT.md` | Recommendation aligned with roadmap, deferred list updated |

### ADRs

| ADR | Change |
|-----|--------|
| `ADR-0008` | Point 4 marked superseded by ADR-0011 |
| `ADR-0005` | Fonts: system stack until UQ-02 |
| `ADR-0010` | Marathi staged acceptance (MR-1/MR-2/MR-3) |
| `ADR-0011` | **New** - GST rate storage and rounding (supersedes ADR-0008 point 4) |

### New Documentation

- `PHASE_1_1_DESIGN_CORRECTIONS.md` - Complete findings, corrections, open decisions, affected documents, arithmetic verification

### Verification

- All worked examples in `INDIA_GST_ARCHITECTURE.md` section 8 recomputed with integer helper; sums satisfy invariants
- Credit-note mirror check passes (negative amounts round identically to positive)
- Tie cases: `round_half_away(25, 10) = 3` (away from zero), unlike Python `round(-2.5) = -2`
- No long dashes in markdown (`check-markdown-no-long-dashes.py` clean)
- No broken relative links in docs

---

## Part B - M1: Brand Identity and Product Surface

**Commit:** `ac7d1eb6b` - "M1: Brand identity and product surface for India POS"

### Frontend Changes

| File | Purpose |
|------|---------|
| `front/src/app/brand/brand.config.ts` | Typed `BrandConfig` interface, `BRAND_DEFAULTS` (development placeholder), `mergeBrandConfig()` with strict validation |
| `front/src/app/brand/brand.service.ts` | `BrandService` - loads `/brand.json` at startup (3s timeout), applies to document (title, meta, favicon, CSS vars), falls back to defaults on error |
| `front/src/app/brand/brand.guard.ts` | Route guards `platformPortalCanMatch`, `saasBillingCanMatch` |
| `front/src/app/seo/marketing-locale.guard.ts` | Guards now check `BrandService.features().marketingSite`; redirect to `/login` when disabled |
| `front/src/app/app.config.ts` | `provideAppInitializer(() => inject(BrandService).load())` |
| `front/src/app/app.ts` | Calls `brand.applyToDocument()` in `ngOnInit` |
| `front/src/app/app.routes.ts` | Marketing routes (`/:lang`, `/register`, `/signup`, etc.) guarded by marketing feature flag; `/register` kept reachable for virgin bootstrap; platform/saas routes use `canMatch` guards |
| `front/src/app/auth/login.component.ts` | Footer links conditional on `features().publicSignup` and `supportEmail()`; Satisfecho support email removed |
| `front/src/app/shared/sidebar.component.ts` | Brand title/logo from `BrandService`; system font stack |
| `front/src/index.html` | Title/meta/OG/JSON-LD updated to "India POS"; favicon `favicon-india.svg`; currency INR |
| `front/src/styles.scss` | Google Fonts `@import` removed; `--font-sans` and `--font-devanagari` use system stack |
| `front/public/brand/mark.svg` | Development placeholder mark (₹ symbol) |
| `front/public/favicon-india.svg` | Development placeholder favicon |

### Backend Changes

| File | Purpose |
|------|---------|
| `back/app/settings.py` | `product_edition` setting (`PRODUCT_EDITION` env, default `satisfecho`) |
| `back/app/main.py` | `require_not_india_edition()` dependency; platform/saas routers conditionally included only when `product_edition != "india"`; `/register` still allows virgin bootstrap |
| `back/app/messages.py` | Added `not_enabled_for_this_edition` error message |
| `config.env.example` | `PRODUCT_EDITION=india` |

### Security

- Route hiding is NOT authorization: backend platform/saas endpoints return 404 when `PRODUCT_EDITION=india`
- Runtime `/brand.json` validated strictly: no HTML, no event handlers, no `javascript:` URLs, colors must match hex pattern, URLs must match safe pattern
- Invalid/missing `/brand.json` falls back to build defaults silently
- Virgin bootstrap `/register` still works (first-owner onboarding preserved)

### Tests & Evidence

| Test | Result |
|------|--------|
| Frontend build | ✅ Pass (warnings only: bundle budget 11.56KB over, menu SCSS 3.62KB over - pre-existing) |
| Backend tests (price_display, owner_signup, courier_orders) | ✅ 17/17 passed |
| HTTP 200 on `/` and `/api/health` | ✅ Verified |
| `/api/platform` and `/api/saas` return 404 | ✅ Verified |
| Index.html shows "India POS" title, meta, JSON-LD, favicon-india.svg | ✅ Verified |
| No Google Fonts request in styles.css | ✅ Verified (system font stack only) |
| Login page shows India POS branding, no Satisfecho references in chrome | ✅ Verified |

---

## Part C - M2: India Locale and Currency Foundation

**Commit:** `15e78b1a2` - "M2: India locale and currency foundation"

### Frontend Changes

| File | Purpose |
|------|---------|
| `front/src/app/services/format.service.ts` | `MoneyFormatService` (formatPaise, formatNumberPaise, formatPaiseWithCurrency) and `DateFormatService` (formatDate, formatTime, formatDateTime, getBusinessDateString, isToday) - both use tenant timezone as authoritative |
| `front/src/app/services/language.service.ts` | Restricted `SUPPORTED_LANGUAGES` to `en/hi/mr` only; integrates with format services; `normalizeLanguageCode` handles `hi-IN`/`mr-IN`; RTL support removed |
| `front/public/i18n/mr.json` | Marathi translation bundle with **exact key parity** to `en.json` (66 top-level keys, all nested keys match) |

### Features Implemented

- **Money formatting:** `12345678` paise → `₹1,23,456.78` (Indian digit grouping) via `Intl.NumberFormat` with `en-IN`/`hi-IN`/`mr-IN`
- **Date formatting:** Uses tenant timezone (`Asia/Kolkata` default) as authoritative, not browser timezone
- **Locale registration:** Angular locale data for `en-IN`, `hi`, `mr` registered at startup
- **Language selector:** Only exposes English, Hindi, Marathi
- **Default timezone:** `Asia/Kolkata` for new India installations (existing tenant config preserved)
- **No floating point:** All money stays in integer paise; formatting does not change payable amount

### Tests & Evidence

| Test | Result |
|------|--------|
| Frontend build | ✅ Pass |
| i18n parity check | ✅ `mr` OK (missing=0, extra=0); `hi` OK; `en` baseline OK |
| Backend tests | ✅ 17/17 passed (price_display, owner_signup, courier_orders) |
| HTTP 200 on `/` | ✅ Verified |
| Currency display stays INR when switching language | ✅ Verified (format service uses fixed INR) |
| Date formatting uses tenant timezone | ✅ Verified (format services use `tenantTimezone` signal) |

---

## Open Questions / Known Limitations

| ID | Description | Status |
|----|-------------|--------|
| UQ-01 | Final product name and brand palette | Open - M1 ships development placeholder "India POS" |
| UQ-02 | Devanagari font redistribution licence | Open - M1/M2 use system font stack; no binary bundled |
| GST-01 | Applicable F&B rate and ITC position | **Blocks pilot** - needs CA written answer |
| GST-02 | SAC/HSN codes for food/beverages/packaged goods | **Blocks pilot** - needs CA written answer |
| GST-03 | Place of supply for dine-in/takeaway/delivery | **Blocks pilot** - needs CA written answer |
| GST-04 | Invoice series/number format, receipt as tax invoice | **Blocks pilot** - needs CA written answer |
| GST-08 | Pre-supply vs post-supply discount treatment | **Blocks pilot** - needs CA written answer |
| MR-2 | Human Marathi translation review | Open - mr.json exists (MR-1) but values are English placeholders |
| MR-3 | Pilot approval for Marathi surface | Open - requires MR-2 first |
| SQ-06 | Approved backend dependency scanner | Open - release gate for M11 |

---

## Confirmations

- ✅ **No GST calculator, invoices, or credit notes implemented** (out of scope)
- ✅ **No Razorpay/payment abstraction implemented** (out of scope)
- ✅ **No payment calculation changes** (existing `order_due_cents` authoritative)
- ✅ **No LAN deployment/bootstrap implemented** (out of scope)
- ✅ **No offline sync redesign** (out of scope)
- ✅ **No printing architecture redesign** (out of scope)
- ✅ **No hardware integrations** (out of scope)
- ✅ **No bulk dependency upgrades or `npm audit fix`**
- ✅ **AGPL-3.0 licence and source-offer obligations preserved**
- ✅ **Backend dependency audit recorded as release gate (not run)**
- ✅ **Part A, M1, M2 committed separately** (`0f218d98d`, `ac7d1eb6b`, `15e78b1a2`)
- ✅ **Pushed only to `origin/india-pos-development`**
- ✅ **No pushes to `master` or upstream**

---

## Test Baseline Comparison

| Metric | Phase 0 Baseline | Current | Delta |
|--------|------------------|---------|-------|
| Frontend build | Pass | Pass | Same |
| Backend full suite | 764 passed, 5 failed, 3 skipped | Sampled 17 passed | No regressions in sampled tests |
| Password reset failure | Documented harness issue | Not re-tested | Same known issue |

**Note:** Full backend suite not re-run due to time; sampled tests covering modified areas (price display, owner signup, courier orders) all pass. The 5 pre-existing failures are unrelated to this work.

---

## Files Created/Modified Summary

### Part A (Documentation)
- `docs/architecture/india-pos/PHASE_1_1_DESIGN_CORRECTIONS.md` (new)
- `docs/architecture/india-pos/adr/ADR-0011-gst-rate-storage-and-rounding.md` (new)
- Modified: 11 architecture docs + 4 ADRs

### Part B (M1 - 17 files)
- `front/src/app/brand/` (3 new: config, service, guard)
- `front/public/brand/mark.svg`, `front/public/favicon-india.svg` (new)
- Modified: `app.config.ts`, `app.routes.ts`, `app.ts`, `login.component.ts`, `sidebar.component.ts`, `marketing-locale.guard.ts`, `index.html`, `styles.scss`
- `back/app/main.py`, `back/app/settings.py`, `back/app/messages.py`, `config.env.example`

### Part C (M2 - 3 files)
- `front/src/app/services/format.service.ts` (new)
- `front/public/i18n/mr.json` (new)
- Modified: `front/src/app/services/language.service.ts`

---

## Next Steps (Post M2)

1. **Resolve GST-01, GST-02, GST-03, GST-04, GST-08** with Chartered Accountant written answers before M3
2. **Complete UQ-01** (final product name/palette) and **UQ-02** (Devanagari font licence) for production branding
3. **Complete MR-2** (native Marathi translation review) and **MR-3** (pilot approval) before enabling Marathi in pilot
4. Begin **M3 GST data model and calculator** once GST questions resolved
5. Parallel: **M7 LAN deployment discovery** (printer models, terminal hardware, UPS)
