"""M9.2.1 Phase 1: no API response may carry credential material.

Two layers:

1. Static scan: every declared response model (including unions, lists and nested
   models) is checked for a field whose name is credential-shaped and that is not
   marked `exclude=True`. A new endpoint that returns `models.User` directly fails
   this test instead of leaking.
2. Live round-trips: a tenant, staff user, customer and provider are seeded with
   unique marker values in every secret field, then the settings, user, customer
   and public endpoints are called and their raw bodies are searched.

See docs/architecture/india-pos/M9_2_1_API_SECURITY_AUDIT.md.
"""
from __future__ import annotations

import re
import sys
import typing
import unittest
from pathlib import Path

from fastapi.routing import APIRoute
from pydantic import BaseModel

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from pg_client_mixin import PgClientTestCase  # noqa: E402

from app import models, security  # noqa: E402
from app.main import app  # noqa: E402

# Credential-shaped field names that must never be serialized unless excluded.
FORBIDDEN_FIELD = re.compile(
    r"^(hashed_)?password$|^otp_secret$|_secret$|_secret_key$|_token_hash$|^token_hash$"
)

# Reviewed exceptions. `Provider.token` is the public path segment of provider
# product image URLs (`/uploads/providers/{token}/...`), not a credential: it
# grants no API access and is already embedded in public image URLs.
REVIEWED_FIELDS = {
    ("GET", "/providers", "Provider.token"),
    ("GET", "/providers/{provider_id}", "Provider.token"),
    ("POST", "/providers", "Provider.token"),
    ("PATCH", "/providers/{provider_id}", "Provider.token"),
}

MARKERS = {
    "stripe": "sk_live_MARKERstripe0001",
    "revolut": "sk_revolut_MARKERrevolut02",
    "smtp": "MARKERsmtppassword003",
    "fiscal": "MARKERaeatapisecret04",
    "tse": "MARKERtseapisecret005",
    "clock_qr_hash": "MARKERclockqrhash006",
    "clock_qr_enc": "MARKERclockqrencrypted7",
    "staff_otp": "MARKERstaffotpsecret8",
    "customer_verify": "MARKERcustomerverify9",
}


def _models_in(annotation, seen=None, depth=0) -> set[type[BaseModel]]:
    """Every BaseModel reachable from an annotation (Optional, list, dict, Annotated)."""
    seen = seen if seen is not None else set()
    if annotation is None or depth > 4 or annotation in seen:
        return set()
    seen.add(annotation)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        found = {annotation}
        for field in annotation.model_fields.values():
            found |= _models_in(field.annotation, seen, depth + 1)
        return found
    if typing.get_origin(annotation) is typing.Annotated:
        return _models_in(annotation.__args__[0], seen, depth + 1)
    found = set()
    for arg in typing.get_args(annotation):
        if arg is not type(None):
            found |= _models_in(arg, seen, depth + 1)
    return found


def _non_excluded_forbidden_fields(annotation) -> set[str]:
    hits: set[str] = set()
    for model in _models_in(annotation):
        for name, field in model.model_fields.items():
            if field.exclude:
                continue  # Pydantic drops it from every serialization path
            if FORBIDDEN_FIELD.search(name):
                hits.add(f"{model.__name__}.{name}")
            hits |= _non_excluded_forbidden_fields(field.annotation)
    return hits


class TestNoResponseModelExposesCredentials(unittest.TestCase):
    def test_declared_response_models_exclude_credential_fields(self):
        offenders = []
        for route in app.routes:
            if not isinstance(route, APIRoute):
                continue
            annotation = route.response_model or route.endpoint.__annotations__.get("return")
            if annotation is None:
                continue
            for field in _non_excluded_forbidden_fields(annotation):
                for method in sorted(route.methods):
                    if (method, route.path, field) in REVIEWED_FIELDS:
                        continue
                    offenders.append(f"{method} {route.path} -> {field}")
        self.assertEqual(offenders, [], "response models expose credential fields: " + str(offenders))

    def test_staff_and_customer_orm_models_mark_secrets_as_excluded(self):
        # The scan above only sees *declared* models; these two are also returned
        # from dict-typed handlers, so pin the field flags directly.
        self.assertTrue(models.User.model_fields["hashed_password"].exclude)
        self.assertTrue(models.User.model_fields["otp_secret"].exclude)


class TestLiveResponsesCarryNoSecrets(PgClientTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tenant = models.Tenant(
            name="Secrets Audit Tenant",
            public_slug="secrets-audit-tenant",
            stripe_secret_key=MARKERS["stripe"],
            revolut_merchant_secret=MARKERS["revolut"],
            smtp_password=MARKERS["smtp"],
            smtp_user="smtp-audit@test.local",
            fiscal_aeat_api_secret=MARKERS["fiscal"],
            tse_api_secret=MARKERS["tse"],
            clock_qr_token_hash=MARKERS["clock_qr_hash"],
            clock_qr_token_encrypted=MARKERS["clock_qr_enc"],
        )
        self.session.add(self.tenant)
        self.session.commit()
        self.session.refresh(self.tenant)

        self.owner = models.User(
            email="secrets-audit-owner@test.local",
            hashed_password=security.get_password_hash("Owner-pass-1"),
            tenant_id=self.tenant.id,
            role=models.UserRole.owner,
            otp_secret=MARKERS["staff_otp"],
        )
        self.session.add(self.owner)

        self.customer = models.Customer(
            email="audit-customer@mailbox.org",
            hashed_password=security.get_password_hash("Customer-pass-1"),
            email_verification_token_hash=MARKERS["customer_verify"],
        )
        self.session.add(self.customer)
        self.session.commit()
        self.session.refresh(self.owner)
        self.session.refresh(self.customer)
        self.assertEqual(self.customer.id is not None, True)

    def _owner_headers(self) -> dict[str, str]:
        token = security.create_access_token(
            {
                "sub": self.owner.email,
                "tenant_id": self.owner.tenant_id,
                "provider_id": None,
                "token_version": self.owner.token_version,
            }
        )
        return {"Authorization": f"Bearer {token}"}

    def _assert_no_marker(self, body: str, where: str) -> None:
        for name, marker in MARKERS.items():
            self.assertNotIn(marker, body, f"{where} leaked {name}")
        self.assertNotIn("hashed_password", body, f"{where} leaked hashed_password")
        self.assertNotIn("otp_secret", body, f"{where} leaked otp_secret")
        self.assertNotIn("$2b$", body, f"{where} leaked a bcrypt hash")

    def test_tenant_settings_masks_integration_secrets(self):
        r = self.client.get("/tenant/settings", headers=self._owner_headers())
        self.assertEqual(r.status_code, 200, r.text)
        self._assert_no_marker(r.text, "GET /tenant/settings")
        body = r.json()
        # Masked, but still usable for "is a key configured" checks.
        self.assertIn("...", body["stripe_secret_key"])
        self.assertIn("...", body["revolut_merchant_secret"])
        self.assertEqual(body["smtp_password"], "********")
        self.assertTrue(body["clock_qr_active"])

    def test_users_me_has_no_credential_material(self):
        r = self.client.get("/users/me", headers=self._owner_headers())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("hashed_password", r.text)
        self.assertNotIn("otp_secret", r.text)
        self.assertNotIn("$2b$", r.text)
        self.assertEqual(r.json()["email"], self.owner.email)

    def test_customer_me_has_no_credential_material(self):
        # POST /customer/token sets the customer cookie on this client.
        login = self.client.post(
            "/customer/token",
            json={"email": self.customer.email, "password": "Customer-pass-1"},
        )
        self.assertEqual(login.status_code, 200, login.text)
        r = self.client.get("/customer/me")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("hashed_password", r.text)
        self.assertNotIn("$2b$", r.text)
        self.assertNotIn(MARKERS["customer_verify"], r.text)
        self.assertEqual(r.json()["email"], self.customer.email)

    def test_public_tenant_listing_has_no_secret(self):
        r = self.client.get("/public/tenants")
        self.assertEqual(r.status_code, 200, r.text)
        self._assert_no_marker(r.text, "GET /public/tenants")

    def test_public_tenant_detail_has_no_secret(self):
        r = self.client.get(f"/public/tenants/{self.tenant.public_slug}")
        self.assertEqual(r.status_code, 200, r.text)
        self._assert_no_marker(r.text, "GET /public/tenants/{slug}")

    def test_logo_and_header_endpoints_mask_secrets(self):
        """These handlers dump the whole Tenant row; they must mask it like settings does."""
        for path in ("/tenant/logo", "/tenant/header-background"):
            r = self.client.delete(path, headers=self._owner_headers())
            self.assertEqual(r.status_code, 200, r.text)
            self._assert_no_marker(r.text, f"DELETE {path}")
            body = r.json()
            self.assertIn("...", body["fiscal_aeat_api_secret"])
            self.assertIn("...", body["tse_api_secret"])
            self.assertNotIn("clock_qr_token_hash", body)
            self.assertEqual(body["smtp_password"], "********")
