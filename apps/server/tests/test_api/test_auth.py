"""Integration tests for Authentication API: register, verify-email, login, refresh rotation, logout, rate limits."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from jose import jwt
from sqlmodel import select

import api.auth as auth_api
from config.datetime_utils import utcnow
from middleware.rate_limit import _rate_limit_store
from models import RefreshTokenRecord, User, WorkspaceOnboarding
from models.subscription import SubscriptionPlan, UsageQuota, UserSubscription
from services.core.auth_service import ALGORITHM, SECRET_KEY, TOKEN_TYPE_REFRESH, hash_password, verify_token
from tests._factories import make_user


@pytest.fixture(autouse=True)
def _stub_registration_verification_cleanup(monkeypatch):
    monkeypatch.setattr("api.auth.clear_registration_verification", AsyncMock())


async def _ok_send(_email: str, language: str = "zh"):
    return True, None


async def _ok_verify(_email: str, _code: str, language: str = "zh"):
    return True, None


@pytest.mark.integration
async def test_register_bootstrap_duplicates_validation_and_default_username(client: AsyncClient, db_session, monkeypatch):
    monkeypatch.setenv("FIRST_WORK_ONBOARDING_ROLLOUT_PERCENT", "100")
    monkeypatch.setattr("api.auth.send_verification_code", _ok_send)

    # Registration bootstraps onboarding, free subscription, and usage quota.
    reg = await client.post(
        "/api/auth/register",
        json={"username": "bootstrap_user", "email": "CaseEmail@example.com", "password": "testpassword123", "language": "zh"},
    )
    assert reg.status_code == 200
    assert (reg.json()["email"], reg.json()["email_verified"]) == ("caseemail@example.com", False)

    user = db_session.exec(select(User).where(User.email == "caseemail@example.com")).first()
    assert user is not None and db_session.get(WorkspaceOnboarding, user.id).status == "pending"
    free_plan = db_session.exec(select(SubscriptionPlan).where(SubscriptionPlan.name == "free")).first()
    sub = db_session.exec(select(UserSubscription).where(UserSubscription.user_id == user.id)).first()
    assert sub is not None and (sub.status, sub.plan_id) == ("active", free_plan.id)
    assert db_session.exec(select(UsageQuota).where(UsageQuota.user_id == user.id)).first() is not None

    # Case-insensitive duplicate email & duplicate username -> 400; invalid email & missing password -> 422.
    dup_email = await client.post("/api/auth/register", json={"username": "other_u", "email": "caseemail@example.com", "password": "password456"})
    assert dup_email.status_code == 400 and dup_email.json().get("error_code") == "ERR_AUTH_EMAIL_EXISTS"

    dup_user = await client.post("/api/auth/register", json={"username": "bootstrap_user", "email": "fresh@example.com", "password": "password456"})
    assert dup_user.status_code == 400
    assert (await client.post("/api/auth/register", json={"username": "u", "email": "invalid-email", "password": "testpassword123"})).status_code == 422
    assert (await client.post("/api/auth/register", json={"username": "u", "email": "missing@example.com"})).status_code == 422

    # Sign-up without username derives a unique email-prefix username.
    db_session.add(User(username="lin", email="lin@other.example", hashed_password=hash_password("x" * 8)))
    db_session.commit()
    r1 = await client.post("/api/auth/register", json={"email": "lin@example.com", "password": "testpassword123", "language": "zh"})
    r2 = await client.post("/api/auth/register", json={"email": "lin@example.org", "password": "testpassword123", "username": "", "language": "zh"})
    assert r1.status_code == 200 and r2.status_code == 200
    names = {u.email: u.username for u in db_session.exec(select(User).where(User.email.in_(["lin@example.com", "lin@example.org"]))).all()}
    assert names == {"lin@example.com": "lin1", "lin@example.org": "lin2"}


@pytest.mark.integration
async def test_verify_email_casing_preservation_refresh_token_and_masking(client: AsyncClient, db_session, monkeypatch):
    # Unknown email verification / resend / check-verification masking.
    bad_verify = await client.post("/api/auth/verify-email", json={"email": "notfound@example.com", "code": "123456"})
    assert bad_verify.status_code == 400 and bad_verify.json().get("detail") == "ERR_AUTH_INVALID_VERIFICATION_CODE"

    resend = await client.post("/api/auth/resend-verification", json={"email": "notfound@example.com"})
    assert resend.status_code == 200 and resend.json()["email"] == "notfound@example.com"

    verified_user = make_user(db_session, "verified_mask_user", password="testpassword123")
    v_chk = (await client.get("/api/auth/check-verification", params={"email": verified_user.email})).json()
    u_chk = (await client.get("/api/auth/check-verification", params={"email": "missing_check@example.com"})).json()
    assert u_chk["email"] == "missing_check@example.com"
    v_chk.pop("email")
    u_chk.pop("email")
    assert v_chk == u_chk == {"email_verified": False, "resend_cooldown_seconds": 0, "verification_code_ttl_seconds": 0}

    # Unverified user gets timer metadata.
    pending = make_user(db_session, "check_ver_user", password="testpassword123", email_verified=False)
    monkeypatch.setattr("api.verification.get_remaining_cooldown", lambda _e: 45)
    monkeypatch.setattr("api.verification.get_code_ttl", lambda _e: 310)
    timers = (await client.get("/api/auth/check-verification", params={"email": pending.email})).json()
    assert (timers["email"], timers["email_verified"], timers["resend_cooldown_seconds"], timers["verification_code_ttl_seconds"]) == (
        pending.email,
        False,
        45,
        310,
    )

    # Case-insensitive lookup verifies user, persists RefreshTokenRecord, and preserves stored legacy email casing.
    seen_emails: list[str] = []

    async def _capture_verify(email: str, _code: str, language: str = "zh"):
        seen_emails.append(email)
        return True, None

    monkeypatch.setattr("api.verification.verify_code", _capture_verify)
    legacy = make_user(db_session, "casing_user", email="Casing-Preserve@Example.com", password="testpassword123", email_verified=False)
    resp = await client.post("/api/auth/verify-email", json={"email": "casing-preserve@example.COM", "code": "123456"})
    assert resp.status_code == 200 and seen_emails == ["casing-preserve@example.com"]
    payload = verify_token(resp.json()["refresh_token"], expected_type=TOKEN_TYPE_REFRESH)
    assert payload and payload.get("jti") and payload.get("family_id")
    rec = db_session.exec(
        select(RefreshTokenRecord).where(RefreshTokenRecord.token_jti == payload["jti"], RefreshTokenRecord.user_id == legacy.id)
    ).first()
    assert rec is not None and rec.family_id == payload["family_id"] and rec.revoked_at is None
    db_session.expire_all()
    refreshed = db_session.get(User, legacy.id)
    assert refreshed.email_verified is True and refreshed.email == "Casing-Preserve@Example.com"


@pytest.mark.integration
async def test_login_modes_guards_protected_me_and_email_update(client: AsyncClient, db_session):
    make_user(db_session, "testuser", email="case-login@example.com", password="testpassword123")
    make_user(db_session, "unverified_u", email="unverified@example.com", password="testpassword123", email_verified=False)
    make_user(db_session, "inactive_u", email="inactive@example.com", password="testpassword123", is_active=False)
    db_session.add(User(username="oauth_only", email="oauth@example.com", hashed_password="", email_verified=True, is_active=True))
    db_session.commit()

    # Username, lowercase email, and mixed-case email all succeed.
    login_u = await client.post("/api/auth/login", data={"username": "testuser", "password": "testpassword123"})
    assert login_u.status_code == 200
    d = login_u.json()
    assert {"access_token", "refresh_token", "user"} <= set(d) and d["token_type"] == "bearer"
    assert (d["user"]["username"], d["user"]["email_verified"]) == ("testuser", True)

    assert (await client.post("/api/auth/login", data={"username": "case-login@example.com", "password": "testpassword123"})).status_code == 200
    mixed = await client.post("/api/auth/login", data={"username": "Case-Login@Example.COM", "password": "testpassword123"})
    assert mixed.status_code == 200 and mixed.json()["user"]["email"] == "case-login@example.com"

    # Failure modes: wrong password, nonexistent, missing password, unverified, inactive, OAuth-only.
    for data, expected_status in (
        ({"username": "testuser", "password": "wrong"}, 401),
        ({"username": "nonexistent", "password": "password123"}, 401),
        ({"username": "testuser"}, 422),
        ({"username": "unverified_u", "password": "testpassword123"}, 403),
        ({"username": "inactive_u", "password": "testpassword123"}, 400),
        ({"username": "oauth_only", "password": "any-password"}, 401),
    ):
        assert (await client.post("/api/auth/login", data=data)).status_code == expected_status

    # Protected /me: unauthenticated, expired token, valid token, and email change resets email_verified.
    assert (await client.get("/api/auth/me")).status_code == 401
    expired = jwt.encode({"sub": "some-user-id", "exp": datetime.utcnow() - timedelta(hours=1)}, SECRET_KEY, algorithm=ALGORITHM)
    assert (await client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})).status_code == 401

    headers = {"Authorization": f"Bearer {d['access_token']}"}
    me = await client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200 and (me.json()["username"], me.json()["email"]) == ("testuser", "case-login@example.com")

    upd = await client.put("/api/auth/me", headers=headers, json={"email": "updated@example.com"})
    assert upd.status_code == 200 and (upd.json()["email"], upd.json()["email_verified"]) == ("updated@example.com", False)


@pytest.mark.integration
async def test_refresh_rotation_reuse_revocation_logout_and_invalid_tokens(client: AsyncClient, db_session, monkeypatch):
    user = make_user(db_session, "rot_user", email="rot@example.com", password="testpassword123")
    inactive = make_user(db_session, "rot_inactive", email="rot_in@example.com", password="testpassword123", is_active=False)

    login = (await client.post("/api/auth/login", data={"username": "rot_user", "password": "testpassword123"})).json()
    await asyncio.sleep(1.1)
    refreshed = await client.post("/api/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert refreshed.status_code == 200
    r_data = refreshed.json()
    assert r_data["access_token"] != login["access_token"] and r_data["token_type"] == "bearer" and r_data["user"]["username"] == "rot_user"

    # Late replay of a token whose successor was already used rejects AND revokes the entire token family.
    r_data = (await client.post("/api/auth/refresh", json={"refresh_token": r_data["refresh_token"]})).json()
    now = utcnow()
    monkeypatch.setattr(auth_api, "utcnow", lambda: now + timedelta(seconds=11))
    assert (await client.post("/api/auth/refresh", json={"refresh_token": login["refresh_token"]})).status_code == 401
    assert (await client.post("/api/auth/refresh", json={"refresh_token": r_data["refresh_token"]})).status_code == 401

    # Access token cannot be used as refresh token; malformed/expired/missing-sub/unknown/inactive tokens all return 401.
    bad_tokens = [
        login["access_token"],
        "invalid.token.here",
        "not-a-jwt-token",
        jwt.encode({"exp": 9999999999}, SECRET_KEY, algorithm=ALGORITHM),
        jwt.encode({"sub": "00000000-0000-0000-0000-000000000000", "exp": 9999999999}, SECRET_KEY, algorithm=ALGORITHM),
        jwt.encode({"sub": str(user.id), "exp": datetime.utcnow() - timedelta(days=1)}, SECRET_KEY, algorithm=ALGORITHM),
        jwt.encode({"sub": str(inactive.id), "exp": datetime.utcnow() + timedelta(days=7)}, SECRET_KEY, algorithm=ALGORITHM),
    ]
    for tok in bad_tokens:
        assert (await client.post("/api/auth/refresh", json={"refresh_token": tok})).status_code == 401

    # Logout revokes active refresh tokens.
    login2 = (await client.post("/api/auth/login", data={"username": "rot_user", "password": "testpassword123"})).json()
    assert (await client.post("/api/auth/logout", headers={"Authorization": f"Bearer {login2['access_token']}"})).status_code == 200
    assert (await client.post("/api/auth/refresh", json={"refresh_token": login2["refresh_token"]})).status_code == 401


@pytest.mark.integration
async def test_auth_login_and_refresh_rate_limits(client: AsyncClient, db_session, monkeypatch):
    make_user(db_session, "rl_user", password="testpassword123")
    monkeypatch.setenv("AUTH_RATE_LIMIT_ENABLED", "true")

    # Per-IP login limit.
    monkeypatch.setenv("AUTH_LOGIN_RATE_LIMIT_PER_MINUTE", "1")
    monkeypatch.setenv("AUTH_LOGIN_IDENTIFIER_RATE_LIMIT_PER_10_MIN", "99")
    _rate_limit_store.clear()
    assert (await client.post("/api/auth/login", data={"username": "rl_user", "password": "testpassword123"})).status_code == 200
    r_ip = await client.post("/api/auth/login", data={"username": "rl_user", "password": "testpassword123"})
    assert r_ip.status_code == 429 and r_ip.json().get("detail") == "ERR_AUTH_RATE_LIMIT_EXCEEDED"

    # Per-identifier login limit across different IPs.
    monkeypatch.setenv("AUTH_LOGIN_RATE_LIMIT_PER_MINUTE", "99")
    monkeypatch.setenv("AUTH_LOGIN_IDENTIFIER_RATE_LIMIT_PER_10_MIN", "1")
    _rate_limit_store.clear()
    assert (
        await client.post("/api/auth/login", data={"username": "rl_user", "password": "testpassword123"}, headers={"X-Forwarded-For": "198.51.100.101"})
    ).status_code == 200
    r_id = await client.post("/api/auth/login", data={"username": "rl_user", "password": "testpassword123"}, headers={"X-Forwarded-For": "198.51.100.102"})
    assert r_id.status_code == 429 and r_id.json().get("detail") == "ERR_AUTH_RATE_LIMIT_EXCEEDED"

    # Per-IP refresh limit.
    monkeypatch.setenv("AUTH_LOGIN_IDENTIFIER_RATE_LIMIT_PER_10_MIN", "99")
    monkeypatch.setenv("AUTH_REFRESH_RATE_LIMIT_PER_MINUTE", "1")
    _rate_limit_store.clear()
    login = (await client.post("/api/auth/login", data={"username": "rl_user", "password": "testpassword123"})).json()
    rf1 = await client.post("/api/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert rf1.status_code == 200
    rf2 = await client.post("/api/auth/refresh", json={"refresh_token": rf1.json()["refresh_token"]})
    assert rf2.status_code == 429 and rf2.json().get("detail") == "ERR_AUTH_RATE_LIMIT_EXCEEDED"
