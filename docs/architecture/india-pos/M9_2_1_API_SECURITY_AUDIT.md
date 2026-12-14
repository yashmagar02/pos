# M9.2.1 - API Response Security Audit

**Branch:** `india-pos-development`
**Scope:** every FastAPI route in `back/app` (279 API routes at audit time).
**Companion:** `M9_2_1_PAYMENT_IDEMPOTENCY_REPORT.md`, `M9_2_1_FIELD_ACCEPTANCE_REPORT.md`,
`M9_2_1_COMPLETION_REPORT.md`.
**Trigger:** M9.2 found that `GET /users/me` serialized `User.hashed_password`
(bcrypt hash). This audit asks whether the same mistake exists elsewhere.

---

## 1. Method

Four independent checks, because any one of them alone has a blind spot.

| # | Check | What it catches | Blind spot |
|---|-------|-----------------|-----------|
| 1 | Static scan of every route's declared response model and return annotation, walking nested/unioned models, flagging credential-shaped field names that are not `Field(exclude=True)` | a handler that declares `-> models.User` or a schema with a secret field | dict-returning handlers |
| 2 | Live round-trips with unique marker values in every secret column of tenant, staff user, customer and provider | anything actually serialized, including dict handlers | routes not exercised |
| 3 | One-off probe crawl (a temporary test, deleted afterwards) of all 72 parameterless `GET` routes as an owner of a tenant whose secrets were all set to markers | real leaks on simple read endpoints | parameterised routes |
| 4 | Manual read of handlers that call `model_dump()` and of logger calls that take request/response bodies | copy-paste mistakes between sibling handlers | future code |

Regression tests are permanent for checks 1 and 2 (`back/tests/test_api_response_secrets.py`,
8 tests). Checks 3 and 4 are evidence in this report, not code.

---

## 2. Findings

### F-1 (fixed in M9.2, pinned in M9.2.1) - staff password hash in `GET /users/me`

`models.User.hashed_password` now carries `Field(exclude=True)`, the same pattern
`otp_secret` already used. The static test fails if either flag is removed.

### F-2 (found and fixed in M9.2.1) - tenant logo / header endpoints returned unmasked secrets

Six handlers return a dumped `Tenant` row. Two of them (`GET`/`PUT /tenant/settings`)
masked all six secret groups; the four image handlers copied only three of them:

| Endpoint | `stripe` / `revolut` / `smtp` | `fiscal_aeat_api_secret`, `tse_api_secret` | `clock_qr_token_hash`, `clock_qr_token_encrypted` |
|----------|-------------------------------|--------------------------------------------|---------------------------------------------------|
| `GET /tenant/settings` | masked | masked | popped, replaced by `clock_qr_active` / `clock_qr_downloadable` |
| `PUT /tenant/settings` | masked | masked | popped |
| `POST /tenant/logo` | masked | **returned raw** | **returned raw** |
| `DELETE /tenant/logo` | masked | **returned raw** | **returned raw** |
| `POST /tenant/header-background` | masked | **returned raw** | **returned raw** |
| `DELETE /tenant/header-background` | masked | **returned raw** | **returned raw** |

Impact: an authenticated owner/admin who uploaded a logo received the fiscal
(AEAT) and TSE API secrets plus the staff clock-in QR token hash and its Fernet
ciphertext in the response body. The caller is already privileged, so this is not
an escalation, but it is credential material in a response body - visible to
browser devtools, proxies, HAR captures and screenshot-based support - and the
clock QR ciphertext is the material the Settings screen uses to re-download a
working QR token.

Fix (one helper, no new file): `_mask_tenant_secrets(tenant, tenant_dict)` in
`back/app/main.py` masks Stripe, Revolut, AEAT, TSE and SMTP values, pops the
clock QR hash/ciphertext, and derives the two booleans. All six handlers now call
it, so the next tenant secret added to the model is masked in one place instead of
five.

Regression: `test_logo_and_header_endpoints_mask_secrets` asserts the marker for
every secret is absent from both `DELETE` responses, that the fiscal and TSE
values are still recognizable as `xxx...yyyy`, and that `clock_qr_token_hash` is
not a key in the payload.

### F-3 (reviewed, accepted) - `Provider.token`

`GET/POST/PATCH /providers` return `Provider.token`. That column is the public
path segment of provider product images
(`/uploads/providers/{token}/products/{file}`) and is already embedded in image
URLs served to any staff client. It grants no API access and is not a credential.
The static test allowlists exactly those four route/field pairs, with this
reasoning in the test file, so a new secret-shaped field cannot ride along
unnoticed.

### F-4 (reviewed, no change) - logging and exception responses

* Logger calls that mention tokens print a prefix only (`table_token[:8]`,
  `push_token[-8:]`) and request bodies are not logged.
* Provider HTTP failures log `resp.status_code` plus the provider's own body
  (Stripe/Revolut/fiskaly error text). Provider error bodies never echo the
  configured secret.
* Unhandled exceptions return FastAPI's generic 500; `customErrors`-style stack
  traces are not exposed.

### F-5 (residual, documented) - dict-returning handlers are not statically provable

42 of 279 routes return `dict`/`JSONResponse`, mostly file downloads. The static
test cannot see inside them. They are covered by the live round-trips (settings,
user, customer, public tenant list and detail, logo/header) and by the 72-route
probe crawl (0 leaks, 0 errors). A future handler that dumps an ORM object into a
dict without masking will not be caught until a probe covers it.

Mitigations already in place: the ORM models themselves exclude the staff
password hash and OTP secret at serialization time, so the most damaging fields
cannot leak from any tenant/user dump; the remaining risk is integration secrets.

---

## 3. Response categories checked

| Category | Endpoints checked | Result |
|----------|-------------------|--------|
| Staff identity | `GET /users/me`, `POST /token`, `POST /users`, `PUT /users/{id}` | no hash, no OTP secret, no recovery codes |
| Staff OTP | `/users/me/otp/status`, `/setup`, `/confirm`, `/recovery-codes/*` | setup returns the new secret to the enrolling user only; status returns booleans |
| Customer identity | `/customer/token`, `/customer/me`, `/customer/register`, `/customer/verify-email` | `_customer_dict()` allowlist; no hash, no verification token hash |
| Tenant settings | `GET/PUT /tenant/settings`, logo and header upload/delete | F-2 fixed; all six secret groups masked |
| Tenant public data | `/public/tenants`, `/public/tenants/{slug}` | summary schema; no secret field |
| Integration settings | `feature_digest_routes` (`smtp_password_set` boolean only), `/tenant/settings`, `/tenant/mcp` | booleans, never values |
| Staff clock-in QR | `GET /tenant/settings`, `GET /tenant/settings/clock-qr/token` | settings exposes booleans; the token endpoint is the explicit, audited re-download |
| Payments | create-confirm endpoints return intent ids/client secrets only; provider secrets stay server-side | no secret in body |
| Webhooks | Stripe/Revolut handlers read headers, return `{"status": ...}` | no echo of configured secret |
| Providers | `GET/POST/PATCH /providers` | F-3 allowlisted |

---

## 4. Automated evidence

Command (in the `back` container):

```
python -m pytest tests/test_api_response_secrets.py tests/test_settings_defaults.py \
  tests/test_tenant_logo_svg.py tests/test_tenant_ui_modules.py tests/test_tenant_currency.py \
  tests/test_tenant_smtp_test_email.py tests/test_public_tenants_list.py \
  tests/test_user_password_update.py tests/test_users_me_anonymous.py -q
```

Result: **31 passed** (this includes the settings/tenant regression set, because
the masking refactor touched all six tenant handlers).

`tests/test_api_response_secrets.py` alone: **8 passed**.

| Test | Asserts |
|------|---------|
| `test_declared_response_models_exclude_credential_fields` | no route declares (directly or nested) a `password` / `otp_secret` / `*_secret` / `*_secret_key` / `*_token_hash` field without `exclude=True`, apart from the four allowlisted `Provider.token` pairs |
| `test_staff_and_customer_orm_models_mark_secrets_as_excluded` | `User.hashed_password` and `User.otp_secret` keep `exclude=True` |
| `test_tenant_settings_masks_integration_secrets` | five markers absent; Stripe/Revolut keep a `...` prefix; SMTP becomes `********`; `clock_qr_active` true |
| `test_logo_and_header_endpoints_mask_secrets` | F-2: both `DELETE` responses carry no marker, fiscal/TSE stay masked, clock QR hash absent |
| `test_users_me_has_no_credential_material` | no `hashed_password`, no `otp_secret`, no `$2b$` |
| `test_customer_me_has_no_credential_material` | same for the customer portal, plus the verification token hash |
| `test_public_tenant_listing_has_no_secret` | public listing carries no marker |
| `test_public_tenant_detail_has_no_secret` | public detail carries no marker |

One-off probe crawl (temporary test, not committed): 72 parameterless `GET`
routes called as owner of the marker tenant, response body searched for `$2b$`,
`hashed_password`, `otp_secret`, `sk_live_`, `BEGIN PRIVATE KEY`:
**0 leaks, 0 exceptions**.

---

## 5. Authorization and tenant isolation

Unchanged by this milestone and re-checked:

* Every audited endpoint keeps its existing `require_permission(...)` dependency;
  masking happens after authorization, never instead of it.
* `GET /tenant/settings` resolves the tenant from `current_user.tenant_id`, not
  from a path parameter, so a masked payload cannot be requested for another
  tenant.
* `tests/test_offline_cash_order.py::test_tenant_isolation` and
  `tests/test_security_tenant_idor_orders.py` pass (part of the 76-test run in
  `M9_2_1_COMPLETION_REPORT.md`).

---

## 6. Residual risk and follow-ups

1. Dict-returning handlers (F-5) stay covered by probes, not by a compiler. The
   M11 independent security review should re-run the crawl after new endpoints
   land.
2. Integration secrets are stored in plaintext columns; masking only protects the
   response surface. Encryption at rest is an M11 item, not silently assumed here.
3. `GET /tenant/settings` intentionally returns recognizable prefixes
   (`sk_live_...abcd`). That is a deliberate trade-off for "is this key the right
   one" support questions; it reveals the last four characters of a live key.
4. No production GST, tax-invoice or Razorpay behavior was touched by this
   milestone.
