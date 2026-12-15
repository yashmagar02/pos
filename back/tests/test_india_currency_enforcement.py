"""India-edition INR invariant at tenant settings boundaries."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from pg_client_mixin import PgClientTestCase

from app import models, security


class TestIndiaTenantCurrencySettings(PgClientTestCase):
    def setUp(self) -> None:
        super().setUp()
        suffix = uuid4().hex[:10]
        self.tenant = models.Tenant(
            name=f"INR Boundary {suffix}",
            currency_code="EUR",
            currency="€",
        )
        self.session.add(self.tenant)
        self.session.commit()
        self.session.refresh(self.tenant)
        self.owner = models.User(
            email=f"inr-owner-{suffix}@amvara.de",
            hashed_password=security.get_password_hash("test-password"),
            role=models.UserRole.owner,
            tenant_id=self.tenant.id,
        )
        self.session.add(self.owner)
        self.session.commit()
        self.session.refresh(self.owner)
        token = security.create_access_token(
            {
                "sub": self.owner.email,
                "tenant_id": self.tenant.id,
                "token_version": self.owner.token_version,
            },
            expires_delta=timedelta(minutes=30),
        )
        self.headers = {"Authorization": f"Bearer {token}"}

    def test_settings_response_exposes_inr_without_rewriting_stored_legacy_code(self) -> None:
        with patch("app.main.settings.product_edition", "india"):
            response = self.client.get("/tenant/settings", headers=self.headers)
            menu = self.client.get(f"/public/tenants/{self.tenant.id}/menu")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["currency_code"], "INR")
        self.assertEqual(response.json()["currency"], "₹")
        self.assertEqual(menu.status_code, 200, menu.text)
        self.assertEqual(menu.json()["currency"], "INR")
        self.session.refresh(self.tenant)
        self.assertEqual(self.tenant.currency_code, "EUR")
        self.assertEqual(self.tenant.currency, "€")

    def test_india_rejects_non_inr_and_explicit_currency_clear(self) -> None:
        with patch("app.main.settings.product_edition", "india"):
            eur = self.client.put(
                "/tenant/settings", headers=self.headers, json={"currency_code": "EUR"}
            )
            clear = self.client.put(
                "/tenant/settings", headers=self.headers, json={"currency_code": None}
            )

        self.assertEqual(eur.status_code, 400, eur.text)
        self.assertEqual(clear.status_code, 400, clear.text)
        self.session.refresh(self.tenant)
        self.assertEqual(self.tenant.currency_code, "EUR")
        self.assertEqual(self.tenant.currency, "€")

    def test_india_settings_write_sets_inr_and_canonical_symbol(self) -> None:
        with patch("app.main.settings.product_edition", "india"):
            response = self.client.put(
                "/tenant/settings",
                headers=self.headers,
                json={"currency_code": " inr ", "currency": "EUR"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["currency_code"], "INR")
        self.assertEqual(response.json()["currency"], "₹")
        self.session.refresh(self.tenant)
        self.assertEqual(self.tenant.currency_code, "INR")
        self.assertEqual(self.tenant.currency, "₹")

    def test_non_india_tenant_can_keep_or_change_currency(self) -> None:
        with patch("app.main.settings.product_edition", "satisfecho"):
            response = self.client.put(
                "/tenant/settings", headers=self.headers, json={"currency_code": "USD"}
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["currency_code"], "USD")
        self.assertEqual(response.json()["currency"], "$")
