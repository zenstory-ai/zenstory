"""A fixed rotation-conflict window preserves sessions without accepting replay."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlmodel import select

import api.auth as auth_api
from config.datetime_utils import normalize_datetime_to_utc, utcnow
from models import RefreshTokenRecord, User
from services.core.auth_service import create_refresh_token, get_refresh_token_expires_at, verify_token


@pytest.fixture
async def rotated_session(client, db_session):
    user = User(username="rotation-owner", email="rotation@example.com", hashed_password="unused", email_verified=True)
    db_session.add(user)
    db_session.flush()
    jti, family = uuid4().hex, uuid4().hex
    db_session.add(RefreshTokenRecord(user_id=user.id, token_jti=jti, family_id=family,
                                     expires_at=get_refresh_token_expires_at()))
    db_session.commit()
    token = create_refresh_token({"sub": user.id, "jti": jti, "family_id": family})
    response = await client.post("/api/auth/refresh", json={"refresh_token": token})
    assert response.status_code == 200
    db_session.expire_all()
    old = db_session.exec(select(RefreshTokenRecord).where(RefreshTokenRecord.token_jti == jti)).one()
    child_jti = verify_token(response.json()["refresh_token"])["jti"]
    child = db_session.exec(select(RefreshTokenRecord).where(RefreshTokenRecord.token_jti == child_jti)).one()
    return {"old_token": token, "child_token": response.json()["refresh_token"], "old": old, "child": child}


async def post_refresh(client, token):
    return await client.post("/api/auth/refresh", json={"refresh_token": token})


def record_for(db_session, token):
    return db_session.exec(select(RefreshTokenRecord).where(
        RefreshTokenRecord.token_jti == verify_token(token)["jti"])).one()


def active_records(db_session):
    db_session.expire_all()
    return db_session.exec(select(RefreshTokenRecord).where(RefreshTokenRecord.revoked_at.is_(None))).all()


@pytest.fixture
def after_rotation(monkeypatch, rotated_session):
    """Move the API clock to a moment measured from the original rotation."""
    rotated_at = normalize_datetime_to_utc(rotated_session["old"].revoked_at)

    def move(delta):
        monkeypatch.setattr(auth_api, "utcnow", lambda: rotated_at + delta)

    return move


async def test_conflicts_do_not_issue_credentials_or_extend_the_original_window(client, db_session, monkeypatch, rotated_session):
    actor = rotated_session
    revoked_at = normalize_datetime_to_utc(actor["old"].revoked_at)
    original_updated = actor["old"].updated_at
    for seconds in [1, 5, 9, 10]:
        monkeypatch.setattr(auth_api, "utcnow", lambda seconds=seconds: revoked_at + timedelta(seconds=seconds))
        response = await post_refresh(client, actor["old_token"])
        assert response.status_code == 409
        assert "access_token" not in response.json() and "refresh_token" not in response.json()
        db_session.expire_all()
        assert len(db_session.exec(select(RefreshTokenRecord)).all()) == 2
        assert actor["old"].revoke_reason == "rotated"
        assert actor["old"].updated_at == original_updated
        assert normalize_datetime_to_utc(actor["old"].revoked_at) == revoked_at
        assert actor["child"].revoked_at is None
    # Once the successor has been used, the client evidently received it: a late reuse is a replay.
    rotated = await post_refresh(client, actor["child_token"])
    assert rotated.status_code == 200
    monkeypatch.setattr(auth_api, "utcnow", lambda: revoked_at + timedelta(seconds=11))
    assert (await post_refresh(client, actor["old_token"])).status_code == 401
    db_session.expire_all()
    assert record_for(db_session, rotated.json()["refresh_token"]).revoke_reason == "replay_detected"
    assert (await post_refresh(client, rotated.json()["refresh_token"])).status_code == 401


async def test_recent_old_request_remains_a_conflict_after_another_rotation(client, db_session, rotated_session):
    actor = rotated_session
    next_rotation = await post_refresh(client, actor["child_token"])
    assert next_rotation.status_code == 200
    assert (await post_refresh(client, actor["old_token"])).status_code == 409
    db_session.expire_all()
    rows = db_session.exec(select(RefreshTokenRecord)).all()
    assert len(rows) == 3 and len([row for row in rows if row.revoked_at is None]) == 1
    assert not any(row.revoke_reason == "replay_detected" for row in rows)
    assert (await post_refresh(client, next_rotation.json()["refresh_token"])).status_code == 200


@pytest.mark.parametrize("reason", ["logout", "password_changed", "replay_detected", "expired"])
async def test_non_rotation_revocation_never_gets_a_conflict_window(client, db_session, rotated_session, reason):
    actor = rotated_session
    actor["old"].revoke_reason = reason
    db_session.add(actor["old"])
    db_session.commit()
    assert (await post_refresh(client, actor["old_token"])).status_code == 401
    assert (await post_refresh(client, actor["child_token"])).status_code == 401


@pytest.mark.parametrize("successor", ["missing", "missing-link", "revoked", "expired"])
async def test_a_recent_rotation_without_a_live_family_is_not_benign(client, db_session, rotated_session, successor):
    actor = rotated_session
    if successor == "missing":
        db_session.delete(actor["child"])
    elif successor == "missing-link":
        actor["old"].replaced_by_jti = None
        db_session.add(actor["old"])
    else:
        if successor == "revoked":
            actor["child"].revoked_at = utcnow()
            actor["child"].revoke_reason = "logout"
        else:
            actor["child"].expires_at = utcnow() - timedelta(seconds=1)
        db_session.add(actor["child"])
    db_session.commit()
    assert (await post_refresh(client, actor["old_token"])).status_code == 401


async def test_future_rotation_timestamp_does_not_bypass_replay_detection(client, db_session, rotated_session):
    actor = rotated_session
    actor["old"].revoked_at = utcnow() + timedelta(seconds=1)
    db_session.add(actor["old"])
    db_session.commit()
    assert (await post_refresh(client, actor["old_token"])).status_code == 401
    assert (await post_refresh(client, actor["child_token"])).status_code == 401


async def test_a_lost_response_is_recovered_once_in_the_same_family(client, db_session, rotated_session, after_rotation):
    actor = rotated_session
    family, rotated_at, child_jti = actor["old"].family_id, actor["old"].revoked_at, actor["child"].token_jti
    after_rotation(timedelta(hours=20))
    recovered = await post_refresh(client, actor["old_token"])
    assert recovered.status_code == 200
    replacement = verify_token(recovered.json()["refresh_token"])
    assert replacement["family_id"] == family and replacement["sub"] == actor["old"].user_id

    assert [row.token_jti for row in active_records(db_session)] == [replacement["jti"]]
    assert (actor["child"].revoke_reason, actor["child"].replaced_by_jti) == ("lost_response", replacement["jti"])
    # The presented token keeps its original rotation facts, so it cannot earn a second recovery.
    assert (actor["old"].revoke_reason, actor["old"].replaced_by_jti) == ("rotated", child_jti)
    assert actor["old"].revoked_at == rotated_at
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {recovered.json()['access_token']}"})
    assert me.status_code == 200
    assert (await post_refresh(client, recovered.json()["refresh_token"])).status_code == 200


async def test_the_superseded_successor_still_exposes_a_stolen_token(client, db_session, rotated_session, after_rotation):
    """The real client did hold the successor: its next refresh ends the session the thief obtained."""
    actor = rotated_session
    after_rotation(timedelta(minutes=30))
    stolen = await post_refresh(client, actor["old_token"])
    assert stolen.status_code == 200
    assert (await post_refresh(client, actor["child_token"])).status_code == 401
    assert active_records(db_session) == []
    assert (await post_refresh(client, stolen.json()["refresh_token"])).status_code == 401


async def test_a_token_is_recovered_only_once(client, db_session, rotated_session, after_rotation):
    actor = rotated_session
    after_rotation(timedelta(minutes=30))
    recovered = await post_refresh(client, actor["old_token"])
    assert recovered.status_code == 200
    # A concurrent duplicate gets the ordinary credential-free conflict and leaves the winner alone.
    after_rotation(timedelta(minutes=30, seconds=10))
    duplicate = await post_refresh(client, actor["old_token"])
    assert duplicate.status_code == 409
    assert "access_token" not in duplicate.json() and "refresh_token" not in duplicate.json()
    assert len(active_records(db_session)) == 1
    after_rotation(timedelta(minutes=30, seconds=11))
    assert (await post_refresh(client, actor["old_token"])).status_code == 401
    assert active_records(db_session) == []
    assert (await post_refresh(client, recovered.json()["refresh_token"])).status_code == 401


@pytest.mark.parametrize("offset,expected", [(timedelta(0), 200), (timedelta(seconds=1), 401)])
async def test_recovery_has_a_fixed_limit(client, db_session, rotated_session, after_rotation, offset, expected):
    after_rotation(auth_api._REFRESH_LOST_RESPONSE_RECOVERY_WINDOW + offset)
    assert (await post_refresh(client, rotated_session["old_token"])).status_code == expected
    assert len(active_records(db_session)) == (1 if expected == 200 else 0)


@pytest.mark.parametrize("change", [
    "logout", "password_changed", "replay_detected", "successor-expired", "successor-replaced", "missing",
    "missing-link", "other-family", "other-account", "future-rotation", "token-expired", "inactive",
])
async def test_other_late_reuse_is_never_recovered(client, db_session, rotated_session, after_rotation, change):
    actor = rotated_session
    old, child = actor["old"], actor["child"]
    late = timedelta(minutes=30)
    if change in {"logout", "password_changed", "replay_detected"}:
        child.revoked_at, child.revoke_reason = utcnow(), change
    elif change == "successor-expired":
        child.expires_at = utcnow()
    elif change == "successor-replaced":
        child.replaced_by_jti = uuid4().hex
    elif change == "missing":
        db_session.delete(child)
    elif change == "missing-link":
        old.replaced_by_jti = None
    elif change == "other-family":
        child.family_id = uuid4().hex
    elif change == "other-account":
        other = User(username="other-owner", email="other-owner@example.com", hashed_password="unused", email_verified=True)
        db_session.add(other)
        db_session.flush()
        child.user_id = other.id
    elif change == "future-rotation":
        late = -timedelta(seconds=1)
    elif change == "token-expired":
        old.expires_at = utcnow()
    elif change == "inactive":
        db_session.get(User, old.user_id).is_active = False
    db_session.commit()
    rows = len(db_session.exec(select(RefreshTokenRecord)).all())
    after_rotation(late)
    response = await post_refresh(client, actor["old_token"])
    assert response.status_code == 401
    assert "refresh_token" not in response.json()
    assert len(db_session.exec(select(RefreshTokenRecord)).all()) == rows


async def test_recovery_is_logged_without_credentials(client, rotated_session, after_rotation, monkeypatch):
    actor = rotated_session
    entries = []
    monkeypatch.setattr(auth_api, "log_with_context", lambda _logger, _level, message, **context: entries.append((message, context)))
    family_id, child_jti = actor["old"].family_id, actor["child"].token_jti
    after_rotation(timedelta(minutes=30))
    monkeypatch.setattr(auth_api, "get_client_ip", lambda _request: "203.0.113.1")
    recovered = await post_refresh(client, actor["old_token"])
    monkeypatch.setattr(auth_api, "get_client_ip", lambda _request: "203.0.113.2")
    await post_refresh(client, actor["child_token"])
    recovery, replay = [context for message, context in entries if context.get("family_id") == family_id]
    assert recovery["seconds_since_rotation"] == 1800
    assert replay["revoke_reason"] == "lost_response"
    # Both sides of a disputed recovery can be compared.
    assert (recovery["client_ip"], replay.get("client_ip")) == ("203.0.113.1", "203.0.113.2")
    logged = repr(entries)
    for secret in [actor["old_token"], actor["child_token"], child_jti, *(recovered.json()[key] for key in ("access_token", "refresh_token"))]:
        assert secret not in logged
