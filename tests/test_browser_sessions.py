import unittest
from datetime import datetime, timedelta
from hashlib import sha256
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from server.api.user import router
from server.auth import create_access_token, decode_access_token
from server.database import Base, get_db
from server.models import BrowserSession, User


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


class BrowserSessionTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        with self.sessions() as db:
            db.add(User(username="owner", password_hash="unused"))
            db.commit()
        self.now = datetime.utcnow().replace(microsecond=0)
        for name, value in (
            ("_now", lambda: self.now), ("LOGIN_DURATION", timedelta(days=30)), ("RENEWAL_WINDOW", timedelta(days=7)),
        ):
            mock = patch(f"server.browser_sessions.{name}", value)
            mock.start()
            self.addCleanup(mock.stop)

        def database():
            with self.sessions() as db:
                yield db

        self.app = FastAPI()
        self.app.include_router(router, prefix="/api")
        self.app.dependency_overrides[get_db] = database
        self.client = TestClient(self.app, base_url="https://aidraw.test")
        self.addCleanup(self.client.close)

    def login(self):
        with patch("server.auth.verify_password", return_value=True):
            response = self.client.post("/api/auth/login", json={"username": "owner", "password": "unused"})
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def test_new_login_has_30_days_and_renewal_requires_both_credentials(self):
        actual_now = self.now
        self.now -= timedelta(days=24)
        login = self.login()
        self.now = actual_now
        cookie = login.headers["set-cookie"]
        for part in ("HttpOnly", "Secure", "SameSite=strict", "Path=/api/auth", "Max-Age=2592000"):
            self.assertIn(part, cookie)
        old = login.json()["access_token"]
        claims = decode_access_token(old)
        self.assertEqual(claims["exp"] - claims["iat"], 30 * 86400)
        with TestClient(self.app, base_url="https://aidraw.test") as without_cookie:
            self.assertEqual(without_cookie.post("/api/auth/refresh", headers=bearer(old)).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/refresh").status_code, 401)
        self.assertEqual(self.client.post("/api/auth/refresh", headers=bearer("aidp_other")).status_code, 401)

        refresh = self.client.post("/api/auth/refresh", headers=bearer(old))
        self.assertEqual(refresh.status_code, 200, refresh.text)
        renewed = refresh.json()["access_token"]
        fresh_claims = decode_access_token(renewed)
        self.assertEqual(fresh_claims["sid"], claims["sid"])
        self.assertEqual(fresh_claims["exp"] - claims["exp"], 24 * 86400)
        self.assertEqual(fresh_claims["exp"] - fresh_claims["iat"], 30 * 86400)
        retry = self.client.post("/api/auth/refresh", headers=bearer(old))
        self.assertEqual(retry.json()["access_token"], renewed)
        with self.sessions() as db:
            self.assertEqual(db.query(BrowserSession).count(), 1)
            secret = self.client.cookies.get(f"ai_draw_login_{claims['sid']}")
            self.assertIsNotNone(secret)
            self.assertEqual(db.query(BrowserSession).one().renewal_hash, sha256(secret.encode()).hexdigest())

    def test_logout_revokes_only_its_browser_session(self):
        first = self.login().json()["access_token"]
        second = self.login().json()["access_token"]
        response = self.client.post("/api/auth/logout", headers=bearer(first))
        self.assertEqual(response.status_code, 204)
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertEqual(self.client.get("/api/config/user", headers=bearer(first)).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/refresh", headers=bearer(first)).status_code, 401)
        self.assertEqual(self.client.get("/api/config/user", headers=bearer(second)).status_code, 200)

    def test_valid_legacy_login_upgrades_idempotently_and_stays_revoked_on_logout(self):
        legacy = create_access_token({"sub": "owner"}, timedelta(days=7))
        self.assertEqual(self.client.get("/api/config/user", headers=bearer(legacy)).status_code, 200)
        response = self.client.post("/api/auth/refresh", headers=bearer(legacy))
        self.assertEqual(response.status_code, 200, response.text)
        upgraded = response.json()["access_token"]
        retry = self.client.post("/api/auth/refresh", headers=bearer(legacy))
        self.assertEqual(retry.json()["access_token"], upgraded)
        claims = decode_access_token(upgraded)
        self.assertEqual(claims["exp"] - claims["iat"], 30 * 86400)
        with self.sessions() as db:
            self.assertEqual(db.query(BrowserSession).count(), 1)
        self.assertEqual(self.client.post("/api/auth/logout", headers=bearer(upgraded)).status_code, 204)
        self.assertEqual(self.client.post("/api/auth/refresh", headers=bearer(legacy)).status_code, 401)
        self.assertEqual(self.client.get("/api/config/user", headers=bearer(legacy)).status_code, 401)

    def test_expired_and_signed_out_legacy_logins_cannot_upgrade(self):
        expired = create_access_token({"sub": "owner"}, timedelta(seconds=-30))
        self.assertEqual(self.client.post("/api/auth/refresh", headers=bearer(expired)).status_code, 401)
        legacy = create_access_token({"sub": "owner"}, timedelta(days=7))
        self.assertEqual(self.client.post("/api/auth/logout", headers=bearer(legacy)).status_code, 204)
        self.assertEqual(self.client.post("/api/auth/refresh", headers=bearer(legacy)).status_code, 401)
