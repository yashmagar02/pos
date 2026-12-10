# M9.2.1 - Stripe Idempotency Review

**Branch:** `india-pos-development`
**Code:** `back/app/main.py` - `create_payment_intent`, `_split_attempt_ref`
**Tests:** `back/tests/test_payment_idempotency.py` (8 tests)
**Companion:** `M9_2_1_API_SECURITY_AUDIT.md`, `M9_2_1_FIELD_ACCEPTANCE_REPORT.md`.

This is a review of the deterministic Stripe idempotency key, not new payment
functionality. Razorpay, GST and the confirmation rules were not changed.

---

## 1. Why a deterministic key at all

`POST /orders/{order_id}/create-payment-intent` is public (guest checkout) and
rate limited per order, but a guest can still double-tap, the browser can retry on
a flaky link, and the client can re-request after a timeout. Without a key, every
one of those would create a *new* PaymentIntent. Stripe deduplicates on
`Idempotency-Key` for 24 hours: the same key with the same parameters returns the
first result instead of creating a second intent.

The key must therefore satisfy two opposite requirements at once:

* **stable** for retries of one logical attempt (so no duplicate intent);
* **distinct** for genuinely different attempts on the same order (so a second
  split leg, a crypto attempt, or a different amount is not swallowed by the
  first result).

---

## 2. What the key is

```
pi-{order_id}-{charge_cents}-{split_meta}-{active_leg_count}-{line_set_ref}-{card|crypto}
```

| Part | Source | Why |
|------|--------|-----|
| `order_id` | path | different orders never collide |
| `charge_cents` | resolved amount for this attempt | a changed amount is a different attempt |
| `split_meta` | `"0"` full, `"1"` partial by amount | full vs split-by-amount |
| `active_leg_count` | `len(list_active_payments(session, order.id))` | changes only when a leg is *recorded*, so a retry before recording keeps the key and the next leg gets a new one |
| `line_set_ref` | first 12 hex of SHA-256 over sorted line ids, or `all` | two guests splitting the same amount over different lines must not share a key |
| `card` / `crypto` | `method` query | same order, same amount, two rails |

`split_meta` deserves a note: an explicit `amount_cents` equal to the remaining
balance keeps `split_meta = "0"`, because it *is* the full-payment attempt - a
"Pay full amount" button that sends an explicit amount must not get a different
key than the same button sending nothing.

---

## 3. Defect found and fixed

The pre-M9.2.1 key was:

```
pi-{order_id}-{charge_cents}-{split_meta}-{card|crypto}
```

Two real collisions on one order:

1. **Equal split legs.** Two guests each pay Rs 500 for different lines. Same
   order, same amount (50000), same `split_meta` (`1`), same rail. The second
   guest received the *first* guest's PaymentIntent (its client secret and
   amount), so one of the two bills could not be paid at all. This is reachable
   in normal service with a two-guest split into two equal-priced dishes.
2. **Repeat of the same amount after a void / new round.** The same amount paid
   again later in the same 24 hours (a voided leg, a corrected payment) reused the
   first intent instead of creating a new one.

Both are fixed by `active_leg_count` and `line_set_ref`. Fixed legs are added to
the key; the leg count changes exactly when a payment is recorded, which is the
only moment the logical attempt changes.

---

## 4. Scenario matrix

Each row is a test in `back/tests/test_payment_idempotency.py`; the test creates
the intent through the real endpoint and reads the key Stripe was called with.

| Scenario | Expectation | Result |
|----------|-------------|--------|
| Same attempt retried (partial amount 5000 twice) | identical key | PASS |
| Double-clicked full payment | identical key | PASS |
| Next leg after one is recorded | different key | PASS |
| Card vs crypto, same amount | different key | PASS |
| Different amounts (4000 vs 5000) | different key | PASS |
| Full vs smaller partial | different key | PASS |
| Two guests, disjoint line sets, same amount | different key | PASS |
| Retry of a line split | identical key | PASS |

Run:

```
python -m pytest tests/test_payment_idempotency.py tests/test_wan_payment_gating.py \
  tests/test_payment_security.py -q
```

Result: **29 passed** (8 idempotency + 9 WAN gate + 12 payment security).

---

## 5. Timeouts, retries and confirmation

* **Provider timeout / network error during create.** Stripe may or may not have
  created the intent. The client retries the same logical attempt and gets the
  same key, so it receives the original intent instead of a second one. If the
  first request never reached Stripe, the retry simply creates it.
* **Confirmation is verification-based.** `POST /orders/{order_id}/confirm-payment`
  retrieves the PaymentIntent from Stripe and records the leg from the retrieved
  object; a client-supplied "success" is never trusted. The guest UI's state is
  advisory only.
* **Order of recording.** Legs are recorded at confirmation, not at intent
  creation. That is what makes `active_leg_count` a valid attempt discriminator
  rather than a "how many intents did we create" counter.
* **WAN gate.** `create_payment_intent` (card and crypto) still returns 503 when
  the WAN probe says the internet is down, before any Stripe call. The
  verification call (`PaymentIntent.retrieve`) is deliberately ungated: recording
  a payment that already happened must not depend on the WAN being up.
* **Abandoned intents.** An intent that is created but never confirmed records no
  leg and charges nothing (Stripe authorizes only on confirmation). It does not
  block the next attempt, which gets a different key only once something is
  recorded; a second attempt with the same amount and no recorded leg
  intentionally reuses the same intent.

---

## 6. Known limits (explicit, not hidden)

1. **24-hour window.** Stripe forgets a key after 24 hours. A retry of the same
   logical attempt a day later creates a new intent. Order-level rate limiting and
   the fact that a shift does not span 24 hours make this acceptable; it is not
   "unlimited".
2. **Key derived from current DB state.** If a payment leg is recorded between a
   client's first request and its retry, the retry gets a *new* key and may create
   a second intent. That is the correct direction (the money moved), but it means
   the guarantee is "no duplicate intent per unchanged state", not "one intent per
   order forever". A second intent alone is not a second charge.
3. **Same key, different parameters is an error, not a silent success.** If two
   code paths ever produced the same key with a different amount, Stripe returns
   an idempotency error and the guest sees a failure. That is the safe failure
   mode; the key composition above is what prevents it in practice.
4. **Revolut is a separate path** (`create_revolut_order`) with its own
   order-level dedupe. It was not changed in M9.2.1 and is covered only by the WAN
   gate tests.
5. **No live Stripe test-mode verification** was executed in this environment
   (no test keys configured, and the milestone forbids enabling live payment
   behavior). All evidence is unit-level against a mocked `stripe.PaymentIntent.create`
   call plus the existing payment-security suite. A test-mode run with real keys is
   part of the pre-pilot checklist, not claimed here.
