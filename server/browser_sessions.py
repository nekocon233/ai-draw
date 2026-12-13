"""Persistent browser login expiry and the cookie used to renew it."""
import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request, Response
from sqlalchemy.orm import Session

from server.auth import (
    ACCESS_TOKEN_EXPIRE_MINUTES, SECRET_KEY, create_access_token, decode_access_token, legacy_browser_session_id,
)
from server.models import BrowserSession, User

LOGIN_DURATION = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
RENEWAL_WINDOW = min(timedelta(days=7), LOGIN_DURATION / 2)
COOKIE_PATH = "/api/auth"


def _now() -> datetime:
    return datetime.utcnow().replace(microsecond=0)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _cookie_name(session_id: str) -> str:
    return f"ai_draw_login_{session_id}"


def _cookie_options(request: Request) -> dict:
    # Loopback supports the repo's HTTP development entry point.
    return {
        "path": COOKIE_PATH,
        "httponly": True,
        "secure": request.url.scheme == "https" or request.url.hostname not in {"localhost", "127.0.0.1", "::1"},
        "samesite": "strict",
    }


def _legacy_identity(token: str) -> tuple[str, str]:
    # A valid legacy JWT upgrades once to a stable session across retries and tabs.
    secret = hmac.new(SECRET_KEY.encode(), b"ai-draw:legacy-browser\0" + token.encode(), hashlib.sha256).hexdigest()
    return legacy_browser_session_id(token), secret


def _login_session(db: Session, token: str):
    claims = decode_access_token(token)
    if claims is None:
        return None
    legacy = "sid" not in claims
    users = db.query(User).filter(User.username == claims["sub"], User.is_active.is_(True))
    # Serialise creation for the same legacy login on PostgreSQL.
    user = (users.with_for_update() if legacy else users).first()
    if user is None:
        return None
    session_id, legacy_secret = _legacy_identity(token) if legacy else (claims["sid"], None)
    session = db.query(BrowserSession).filter(
        BrowserSession.id == session_id, BrowserSession.user_id == user.id,
    ).with_for_update().first()
    return user, session_id, session, legacy_secret, claims["exp"]


def _issue(
    db: Session, user: User, session: BrowserSession, secret: str,
    request: Request, response: Response, now: datetime,
) -> str:
    expires_at, session_id = session.expires_at, session.id
    access_token = create_access_token(
        {"sub": user.username, "sid": session_id, "iat": expires_at - LOGIN_DURATION}, expires_at=expires_at,
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        _cookie_name(session_id), secret, max_age=int((expires_at - now).total_seconds()), **_cookie_options(request),
    )
    return access_token


def start_browser_login(db: Session, user: User, request: Request, response: Response) -> str:
    now = _now()
    secret = secrets.token_urlsafe(32)
    session = BrowserSession(
        id=uuid.uuid4().hex, user_id=user.id, renewal_hash=_hash(secret), expires_at=now + LOGIN_DURATION,
    )
    db.add(session)
    return _issue(db, user, session, secret, request, response, now)


def renew_browser_login(db: Session, token: str, request: Request, response: Response) -> str:
    now = _now()
    invalid_login = HTTPException(status_code=401, detail="无法续签当前登录")
    login = _login_session(db, token)
    if login is None:
        raise invalid_login
    user, session_id, session, legacy_secret, _ = login
    secret = legacy_secret or request.cookies.get(_cookie_name(session_id))
    if session is None and legacy_secret is not None:
        session = BrowserSession(
            id=session_id, user_id=user.id, renewal_hash=_hash(legacy_secret), expires_at=now + LOGIN_DURATION,
        )
        db.add(session)
    if (session is None or session.revoked_at is not None or session.expires_at <= now
            or not secret or not secrets.compare_digest(session.renewal_hash, _hash(secret))):
        raise invalid_login
    if session.expires_at - now <= RENEWAL_WINDOW:
        session.expires_at = now + LOGIN_DURATION
    return _issue(db, user, session, secret, request, response, now)


def end_browser_login(db: Session, token: str, request: Request, response: Response) -> None:
    login = _login_session(db, token)
    if login is None:
        return
    user, session_id, session, legacy_secret, access_expiry = login
    now = _now()
    if session is None and legacy_secret is not None:
        # Remember revocation until the old JWT can no longer upgrade.
        session = BrowserSession(
            id=session_id, user_id=user.id, renewal_hash=_hash(legacy_secret),
            expires_at=datetime.fromtimestamp(access_expiry, timezone.utc).replace(tzinfo=None),
        )
        db.add(session)
    if session is not None:
        session.revoked_at = now
        db.commit()
    response.delete_cookie(_cookie_name(session_id), **_cookie_options(request))
