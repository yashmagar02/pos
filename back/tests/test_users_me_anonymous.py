"""GET /users/me returns 200 + null for anonymous (no 401), and never a secret."""
import sys
import unittest
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from pg_client_mixin import PgClientTestCase

from app import models, security
from app.main import app


class TestUsersMeAnonymous(unittest.TestCase):
    def test_users_me_without_cookie_returns_200_null(self):
        with TestClient(app) as client:
            r = client.get("/users/me")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json())


class TestUsersMeDoesNotLeakSecrets(PgClientTestCase):
    """Regression: the endpoint serialized the whole User row, bcrypt hash included."""

    def setUp(self) -> None:
        super().setUp()
        self.tenant = models.Tenant(name="Users Me Tenant")
        self.session.add(self.tenant)
        self.session.commit()
        self.session.refresh(self.tenant)
        self.user = models.User(
            email="users-me-secret@test.local",
            hashed_password=security.get_password_hash("secret-pass-1"),
            tenant_id=self.tenant.id,
            role=models.UserRole.owner,
        )
        self.session.add(self.user)
        self.session.commit()
        self.session.refresh(self.user)

    def _headers(self) -> dict[str, str]:
        token = security.create_access_token(
            {
                "sub": self.user.email,
                "tenant_id": self.user.tenant_id,
                "provider_id": None,
                "token_version": self.user.token_version,
            },
            expires_delta=timedelta(minutes=30),
        )
        return {"Authorization": f"Bearer {token}"}

    def test_users_me_omits_password_and_otp_secret(self) -> None:
        r = self.client.get("/users/me", headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["id"], self.user.id)
        self.assertEqual(body["email"], self.user.email)
        self.assertNotIn("hashed_password", body)
        self.assertNotIn("otp_secret", body)
        self.assertNotIn(self.user.hashed_password, r.text)
