"""Offline cash order sync: tenant isolation and idempotency (#319)."""

from __future__ import annotations

import unittest
from datetime import timedelta

from pg_client_mixin import PgClientTestCase

from sqlmodel import select

from app import models, security


def _bearer_headers(user: models.User) -> dict[str, str]:
    data = {
        "sub": user.email,
        "tenant_id": user.tenant_id,
        "provider_id": getattr(user, "provider_id", None),
        "token_version": user.token_version,
    }
    token = security.create_access_token(data, expires_delta=timedelta(minutes=30))
    return {"Authorization": f"Bearer {token}"}


class TestOfflineCashOrderApi(PgClientTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tenant = models.Tenant(name="Offline Tenant")
        self.session.add(self.tenant)
        self.session.commit()
        self.session.refresh(self.tenant)

        self.owner = models.User(
            email="owner-offline@test.local",
            hashed_password=security.get_password_hash("x"),
            full_name="Owner",
            tenant_id=self.tenant.id,
            role=models.UserRole.owner,
        )
        self.session.add(self.owner)
        self.session.commit()
        self.session.refresh(self.owner)

        floor = models.Floor(name="Main", sort_order=0, tenant_id=self.tenant.id)
        self.session.add(floor)
        self.session.commit()
        self.session.refresh(floor)

        self.table = models.Table(
            name="Take Away",
            token="tok-offline-ta",
            floor_id=floor.id,
            tenant_id=self.tenant.id,
            x_position=0,
            y_position=0,
            rotation=0,
            shape="rect",
            width=1,
            height=1,
            seat_count=0,
            is_active=True,
        )
        self.session.add(self.table)

        self.product = models.Product(
            name="Coffee",
            price_cents=250,
            tenant_id=self.tenant.id,
        )
        self.session.add(self.product)
        self.session.commit()
        self.session.refresh(self.table)
        self.session.refresh(self.product)

        other = models.Tenant(name="Other Tenant")
        self.session.add(other)
        self.session.commit()
        self.session.refresh(other)
        self.other_owner = models.User(
            email="owner-other-offline@test.local",
            hashed_password=security.get_password_hash("x"),
            full_name="Other",
            tenant_id=other.id,
            role=models.UserRole.owner,
        )
        self.session.add(self.other_owner)
        self.session.commit()
        self.session.refresh(self.other_owner)

    def _payload(self, key: str = "offline-key-001234") -> dict:
        return {
            "idempotency_key": key,
            "table_id": self.table.id,
            "items": [{"product_id": self.product.id, "quantity": 2}],
            "customer_name": "Walk-in",
        }

    def test_create_cash_order_and_idempotent_replay(self) -> None:
        headers = _bearer_headers(self.owner)
        r1 = self.client.post("/orders/offline-cash", json=self._payload(), headers=headers)
        self.assertEqual(r1.status_code, 200, r1.text)
        body1 = r1.json()
        self.assertEqual(body1["status"], "created")
        self.assertEqual(body1["payment_method"], "cash")
        oid = body1["order_id"]

        r2 = self.client.post("/orders/offline-cash", json=self._payload(), headers=headers)
        self.assertEqual(r2.status_code, 200, r2.text)
        body2 = r2.json()
        self.assertEqual(body2["status"], "duplicate")
        self.assertEqual(body2["order_id"], oid)

        order = self.session.get(models.Order, oid)
        assert order is not None
        # Offline cash is paid + all items delivered → completed (#345)
        self.assertEqual(order.status, models.OrderStatus.completed)
        self.assertEqual(order.payment_method, "cash")
        self.assertIsNotNone(order.paid_at)
        items = list(
            self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == oid)).all()
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].quantity, 2)
        self.assertEqual(items[0].status, models.OrderItemStatus.delivered)

    def test_tenant_isolation(self) -> None:
        headers = _bearer_headers(self.other_owner)
        r = self.client.post("/orders/offline-cash", json=self._payload(), headers=headers)
        self.assertEqual(r.status_code, 404, r.text)

    def test_offline_cash_auto_signs_tse_when_enabled(self) -> None:
        """Offline-cash sync creates TSE sale in test mode (#316 / #331)."""
        self.tenant.fiscal_country = "DE"
        self.tenant.tse_mode = "test"
        self.session.add(self.tenant)
        self.session.commit()

        headers = _bearer_headers(self.owner)
        r = self.client.post(
            "/orders/offline-cash",
            json=self._payload(key="offline-tse-key-001"),
            headers=headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        oid = r.json()["order_id"]

        tse = self.client.get(f"/orders/{oid}/tse-transaction", headers=headers)
        self.assertEqual(tse.status_code, 200, tse.text)
        body = tse.json()
        self.assertEqual(body["process_type"], "sale")
        self.assertTrue(body.get("tse_serial"))

        pays = self.client.get(f"/orders/{oid}/payments", headers=headers)
        self.assertEqual(pays.status_code, 200, pays.text)
        self.assertGreaterEqual(pays.json()["amount_paid_cents"], 1)
        self.assertGreaterEqual(len(pays.json()["payments"]), 1)

    def test_deferred_card_creates_unpaid_order_idempotent(self) -> None:
        """payment_intent=card → unpaid order; no PAN; replay same order_id (#333)."""
        headers = _bearer_headers(self.owner)
        payload = {
            **self._payload(key="offline-card-key-001"),
            "payment_intent": "card",
        }
        r1 = self.client.post("/orders/offline-cash", json=payload, headers=headers)
        self.assertEqual(r1.status_code, 200, r1.text)
        body1 = r1.json()
        self.assertEqual(body1["status"], "created")
        self.assertEqual(body1["payment_intent"], "card")
        self.assertTrue(body1["needs_payment"])
        self.assertIsNone(body1["paid_at"])
        self.assertIsNone(body1["payment_method"])
        oid = body1["order_id"]

        order = self.session.get(models.Order, oid)
        assert order is not None
        self.assertEqual(order.status, models.OrderStatus.pending)
        self.assertIsNone(order.paid_at)
        self.assertIsNone(order.payment_method)
        self.assertIn("offline-card-intent", order.notes or "")

        items = list(
            self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == oid)).all()
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].status, models.OrderItemStatus.pending)

        # No payment legs until staff collects card online.
        pays = self.client.get(f"/orders/{oid}/payments", headers=headers)
        self.assertEqual(pays.status_code, 200, pays.text)
        self.assertEqual(pays.json()["amount_paid_cents"], 0)

        r2 = self.client.post("/orders/offline-cash", json=payload, headers=headers)
        self.assertEqual(r2.status_code, 200, r2.text)
        body2 = r2.json()
        self.assertEqual(body2["status"], "duplicate")
        self.assertEqual(body2["order_id"], oid)
        self.assertTrue(body2["needs_payment"])

        # Invalid intent rejected.
        bad = self.client.post(
            "/orders/offline-cash",
            json={**self._payload(key="offline-bad-intent-01"), "payment_intent": "crypto"},
            headers=headers,
        )
        self.assertEqual(bad.status_code, 400, bad.text)

    def test_same_key_different_payload_returns_conflict(self) -> None:
        """M9.2 / Q-01: a replayed key must not silently accept different contents."""
        headers = _bearer_headers(self.owner)
        first = self.client.post(
            "/orders/offline-cash", json=self._payload(), headers=headers
        )
        self.assertEqual(first.status_code, 200, first.text)
        oid = first.json()["order_id"]

        changed = {
            **self._payload(),
            "items": [{"product_id": self.product.id, "quantity": 5}],
        }
        second = self.client.post(
            "/orders/offline-cash", json=changed, headers=headers
        )
        self.assertEqual(second.status_code, 409, second.text)
        self.assertIn("different contents", second.json()["detail"])
        self.assertIn(str(oid), second.json()["detail"])

        # The original order is untouched and no second order exists.
        orders = self.session.exec(
            select(models.Order).where(models.Order.tenant_id == self.tenant.id)
        ).all()
        self.assertEqual(len(orders), 1)
        items = self.session.exec(
            select(models.OrderItem).where(models.OrderItem.order_id == oid)
        ).all()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].quantity, 2)

    def test_same_key_changed_payment_intent_is_conflict(self) -> None:
        """cash → card under the same key is a different sale, not a replay."""
        headers = _bearer_headers(self.owner)
        first = self.client.post(
            "/orders/offline-cash",
            json=self._payload(key="offline-intent-switch-1"),
            headers=headers,
        )
        self.assertEqual(first.status_code, 200, first.text)

        second = self.client.post(
            "/orders/offline-cash",
            json={
                **self._payload(key="offline-intent-switch-1"),
                "payment_intent": "card",
            },
            headers=headers,
        )
        self.assertEqual(second.status_code, 409, second.text)

    def test_device_id_and_client_time_recorded_as_metadata(self) -> None:
        """M9.2 / Q-02: attribution stored, server clock stays authoritative."""
        headers = _bearer_headers(self.owner)
        client_time = "2020-01-01T00:00:00+00:00"
        r = self.client.post(
            "/orders/offline-cash",
            json={
                **self._payload(key="offline-device-attr-1"),
                "device_id": "term-abc123",
                "client_created_at": client_time,
            },
            headers=headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        oid = r.json()["order_id"]

        ledger = self.session.exec(
            select(models.OfflineOrderIdempotency).where(
                models.OfflineOrderIdempotency.tenant_id == self.tenant.id,
                models.OfflineOrderIdempotency.idempotency_key == "offline-device-attr-1",
            )
        ).first()
        assert ledger is not None
        self.assertEqual(ledger.device_id, "term-abc123")
        self.assertIsNotNone(ledger.client_created_at)
        self.assertEqual(len(ledger.payload_fingerprint or ""), 64)

        # Server clock wins: a 2020 device timestamp cannot backdate the order.
        order = self.session.get(models.Order, oid)
        assert order is not None
        self.assertGreater(order.created_at.year, 2020)

    def test_device_id_is_not_an_idempotency_substitute(self) -> None:
        """Two sales from one device need two keys and produce two orders."""
        headers = _bearer_headers(self.owner)
        for key in ("offline-device-key-a", "offline-device-key-b"):
            r = self.client.post(
                "/orders/offline-cash",
                json={**self._payload(key=key), "device_id": "term-abc123"},
                headers=headers,
            )
            self.assertEqual(r.status_code, 200, r.text)
        count = len(
            self.session.exec(
                select(models.Order).where(models.Order.tenant_id == self.tenant.id)
            ).all()
        )
        self.assertEqual(count, 2)


if __name__ == "__main__":
    unittest.main()
