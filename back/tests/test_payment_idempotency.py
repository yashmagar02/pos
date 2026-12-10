"""M9.2.1 Phase 2: Stripe idempotency key identity.

Rules under test:
  * a retry of the same payment attempt keeps the same key (no duplicate charge);
  * a different attempt on the same order gets a different key (two split legs of
    the same amount, card vs crypto, different amounts, full vs partial);
  * a recorded payment leg changes the key, so the next leg cannot dedupe against
    the previous one.

See docs/architecture/india-pos/M9_2_1_PAYMENT_IDEMPOTENCY_REPORT.md.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from pg_client_mixin import PgClientTestCase
from sqlmodel import select

from app import models, order_payment_service as order_pay_svc, wan_probe


class TestStripeIdempotencyKey(PgClientTestCase):
    def setUp(self) -> None:
        super().setUp()
        wan_probe.reset_cache()
        self.tenant = models.Tenant(
            name="Idempotency Restaurant",
            stripe_secret_key="sk_test_idem",
            stripe_crypto_enabled=True,
        )
        self.session.add(self.tenant)
        self.session.commit()
        self.session.refresh(self.tenant)

        floor = models.Floor(name="Main", tenant_id=self.tenant.id)
        self.session.add(floor)
        self.session.commit()
        self.session.refresh(floor)

        self.table = models.Table(
            name="Take Away",
            tenant_id=self.tenant.id,
            floor_id=floor.id,
            is_active=True,
            order_pin="1234",
        )
        self.session.add(self.table)
        self.session.commit()
        self.session.refresh(self.table)

        self.products = []
        for name in ("Thali", "Lassi"):
            product = models.Product(
                name=name, price_cents=5000, tenant_id=self.tenant.id
            )
            self.session.add(product)
            self.products.append(product)
        self.session.commit()
        for product in self.products:
            self.session.refresh(product)

        # Two lines of 5000: two guests can each pay the same amount.
        self.order_id = self._new_order([p.id for p in self.products])

    def tearDown(self) -> None:
        wan_probe.reset_cache()
        super().tearDown()

    def _new_order(self, product_ids: list[int]) -> int:
        r = self.client.post(
            f"/menu/{self.table.token}/order",
            json={"items": [{"product_id": pid, "quantity": 1} for pid in product_ids]},
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["order_id"]

    def _line_ids(self) -> list[int]:
        rows = self.session.exec(
            select(models.OrderItem).where(models.OrderItem.order_id == self.order_id)
        ).all()
        return [int(row.id) for row in rows if row.id is not None]

    def _key(self, body: dict | None = None, method: str | None = None) -> str:
        """Create one intent and return the idempotency key it carried."""
        intent = MagicMock()
        intent.client_secret = "cs_idem"
        intent.id = "pi_idem"
        params = {"table_token": self.table.token}
        if method:
            params["method"] = method
        with patch("stripe.PaymentIntent.create", return_value=intent) as create, patch(
            "app.wan_probe.wan_reachable", new=lambda: True
        ):
            r = self.client.post(
                f"/orders/{self.order_id}/create-payment-intent",
                params=params,
                json=body,
            )
        self.assertEqual(r.status_code, 200, r.text)
        return create.call_args.kwargs["idempotency_key"]

    def _record_leg(self, amount_cents: int) -> None:
        order = self.session.get(models.Order, self.order_id)
        assert order is not None
        order_pay_svc.record_payment(
            self.session,
            order=order,
            amount_cents=amount_cents,
            payment_method="cash",
            paid_by_user_id=None,
        )
        self.session.commit()

    def test_retry_of_the_same_attempt_keeps_the_key(self) -> None:
        first = self._key({"amount_cents": 5000})
        second = self._key({"amount_cents": 5000})
        self.assertEqual(first, second)

    def test_double_click_full_payment_keeps_the_key(self) -> None:
        self.assertEqual(self._key(), self._key())

    def test_recorded_leg_moves_the_next_attempt_to_a_new_key(self) -> None:
        first = self._key({"amount_cents": 5000})
        self._record_leg(5000)
        second = self._key({"amount_cents": 5000})
        self.assertNotEqual(first, second)

    def test_card_and_crypto_do_not_collide(self) -> None:
        self.assertNotEqual(
            self._key({"amount_cents": 5000}),
            self._key({"amount_cents": 5000}, method="crypto"),
        )

    def test_different_amounts_do_not_collide(self) -> None:
        self.assertNotEqual(
            self._key({"amount_cents": 4000}), self._key({"amount_cents": 5000})
        )

    def test_full_and_partial_do_not_collide(self) -> None:
        # An explicit amount equal to the remaining balance *is* the full attempt
        # (split_meta stays "0"), so the collision-sensitive case is a smaller one.
        self.assertNotEqual(self._key(), self._key({"amount_cents": 4000}))

    def test_two_guest_line_splits_of_equal_amount_do_not_collide(self) -> None:
        """Two guests each pay 5000 for different lines; same amount, same leg count."""
        lines = self._line_ids()
        self.assertEqual(len(lines), 2)
        first = self._key({"order_item_ids": [lines[0]]})
        second = self._key({"order_item_ids": [lines[1]]})
        self.assertNotEqual(first, second)

    def test_retry_of_a_line_split_keeps_the_key(self) -> None:
        line = self._line_ids()[0]
        self.assertEqual(
            self._key({"order_item_ids": [line]}),
            self._key({"order_item_ids": [line]}),
        )
