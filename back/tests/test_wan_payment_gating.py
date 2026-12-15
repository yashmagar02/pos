"""M9.1.1: no external payment provider call when the WAN is known to be down.

Covers the crypto PaymentIntent path, which previously skipped the WAN gate.
See docs/architecture/india-pos/OFFLINE_ARCHITECTURE.md (Tier 1 payments).
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from pg_client_mixin import PgClientTestCase
from sqlmodel import select

from app import models, wan_probe


class TestWanProbe(unittest.TestCase):
    def setUp(self) -> None:
        wan_probe.reset_cache()

    def tearDown(self) -> None:
        wan_probe.reset_cache()

    def test_uses_allowlisted_urls_only(self) -> None:
        seen: list[str] = []

        class _Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def _fake_urlopen(req, timeout=None):
            seen.append(req.full_url)
            return _Resp()

        with patch("urllib.request.urlopen", _fake_urlopen):
            self.assertTrue(wan_probe.wan_reachable())

        self.assertTrue(seen)
        for url in seen:
            self.assertIn(url, wan_probe.WAN_PROBE_URLS)
            self.assertTrue(url.startswith("https://"))

    def test_bounded_timeout_and_unreachable(self) -> None:
        calls: list[float] = []

        def _timeout(req, timeout=None):
            calls.append(timeout)
            raise TimeoutError("wAN dark")

        with patch("urllib.request.urlopen", _timeout):
            self.assertFalse(wan_probe.wan_reachable())

        # Every attempt carried a bounded timeout, and every endpoint was tried.
        self.assertEqual(len(calls), len(wan_probe.WAN_PROBE_URLS))
        for t in calls:
            self.assertIsInstance(t, float)
            self.assertLessEqual(t, wan_probe.WAN_PROBE_TIMEOUT_SECONDS)

    def test_result_is_cached(self) -> None:
        probes = 0

        def _boom(req, timeout=None):
            nonlocal probes
            probes += 1
            raise TimeoutError

        with patch("urllib.request.urlopen", _boom):
            self.assertFalse(wan_probe.wan_reachable())
            first = probes
            self.assertFalse(wan_probe.wan_reachable())

        self.assertEqual(probes, first, "second call within max_age must not re-probe")


class TestWanPaymentGating(PgClientTestCase):
    def setUp(self) -> None:
        super().setUp()
        wan_probe.reset_cache()

        self.tenant = models.Tenant(
            name="WAN Gate Restaurant",
            stripe_secret_key="sk_test_wan",
            stripe_crypto_enabled=True,
            revolut_merchant_secret="rev_test_secret",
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

        self.product = models.Product(
            name="Thali", price_cents=15000, tenant_id=self.tenant.id
        )
        self.session.add(self.product)
        self.session.commit()
        self.session.refresh(self.product)

    def tearDown(self) -> None:
        wan_probe.reset_cache()
        super().tearDown()

    def _order_id(self) -> int:
        r = self.client.post(
            f"/menu/{self.table.token}/order",
            json={"items": [{"product_id": self.product.id, "quantity": 1}]},
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["order_id"]

    def test_card_intent_not_created_when_wan_down(self) -> None:
        order_id = self._order_id()
        with patch("stripe.PaymentIntent.create") as create, patch(
            "app.wan_probe.wan_reachable", new=lambda: False
        ):
            r = self.client.post(
                f"/orders/{order_id}/create-payment-intent",
                params={"table_token": self.table.token},
            )
        self.assertEqual(r.status_code, 503, r.text)
        create.assert_not_called()

    def test_crypto_intent_not_created_when_wan_down(self) -> None:
        """Regression: crypto used to skip the WAN gate but still called Stripe."""
        order_id = self._order_id()
        with patch("stripe.PaymentIntent.create") as create, patch(
            "app.wan_probe.wan_reachable", new=lambda: False
        ):
            r = self.client.post(
                f"/orders/{order_id}/create-payment-intent",
                params={"table_token": self.table.token, "method": "crypto"},
            )
        self.assertEqual(r.status_code, 503, r.text)
        create.assert_not_called()

    def test_revolut_order_not_created_when_wan_down(self) -> None:
        order_id = self._order_id()
        with patch("app.main._revolut_create_order") as create, patch(
            "app.wan_probe.wan_reachable", new=lambda: False
        ):
            r = self.client.post(
                f"/orders/{order_id}/create-revolut-order",
                params={"table_token": self.table.token},
            )
        self.assertEqual(r.status_code, 503, r.text)
        create.assert_not_called()

    @patch("app.main.settings.product_edition", "india")
    def test_revolut_order_uses_inr_in_india_edition(self) -> None:
        order_id = self._order_id()
        with patch(
            "app.main._revolut_create_order",
            return_value={"id": "rev-inr", "checkout_url": "https://checkout.test"},
        ) as create, patch("app.wan_probe.wan_reachable", new=lambda: True):
            response = self.client.post(
                f"/orders/{order_id}/create-revolut-order",
                params={"table_token": self.table.token},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(create.call_args.kwargs["currency"], "INR")
        self.assertEqual(create.call_args.kwargs["amount_cents"], 15000)

    def test_card_intent_created_when_wan_up(self) -> None:
        order_id = self._order_id()
        intent = MagicMock()
        intent.client_secret = "cs_wan_ok"
        intent.id = "pi_wan_ok"
        with patch("stripe.PaymentIntent.create", return_value=intent) as create, patch(
            "app.wan_probe.wan_reachable", new=lambda: True
        ):
            r = self.client.post(
                f"/orders/{order_id}/create-payment-intent",
                params={"table_token": self.table.token},
            )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["payment_intent_id"], "pi_wan_ok")
        create.assert_called_once()

    def test_crypto_intent_created_when_wan_up(self) -> None:
        order_id = self._order_id()
        intent = MagicMock()
        intent.client_secret = "cs_wan_crypto"
        intent.id = "pi_wan_crypto"
        with patch("stripe.PaymentIntent.create", return_value=intent) as create, patch(
            "app.wan_probe.wan_reachable", new=lambda: True
        ):
            r = self.client.post(
                f"/orders/{order_id}/create-payment-intent",
                params={"table_token": self.table.token, "method": "crypto"},
            )
        self.assertEqual(r.status_code, 200, r.text)
        create.assert_called_once()
        self.assertEqual(
            create.call_args.kwargs.get("payment_method_types"), ["crypto"]
        )

    def test_no_order_paid_when_wan_down(self) -> None:
        """A blocked intent must leave the order unpaid — no optimistic success."""
        order_id = self._order_id()
        with patch(
            "app.wan_probe.wan_reachable", new=lambda: False
        ):
            self.client.post(
                f"/orders/{order_id}/create-payment-intent",
                params={"table_token": self.table.token},
            )
        order = self.session.get(models.Order, order_id)
        assert order is not None
        self.assertIsNone(order.paid_at)
        self.assertNotEqual(order.status, models.OrderStatus.paid)
        legs = self.session.exec(
            select(models.OrderPayment).where(models.OrderPayment.order_id == order_id)
        ).all()
        self.assertEqual(len(legs), 0)


if __name__ == "__main__":
    unittest.main()
