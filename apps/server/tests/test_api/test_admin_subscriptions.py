"""
Tests for admin subscription management endpoints.
"""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from api.admin.subscriptions import _is_test_account, _normalize_status, _resolve_effective_status
from config.datetime_utils import utcnow
from core.error_handler import APIException
from models import User
from models.subscription import SubscriptionHistory, SubscriptionPlan, UsageQuota, UserSubscription
from tests._factories import make_user


async def create_user(
    db_session: Session,
    username: str,
    email: str,
    password: str = "password123",
    is_superuser: bool = False,
) -> User:
    """Create a user in the database."""
    user = make_user(db_session, username, email=email, password=password, is_superuser=is_superuser)
    return user


@pytest.mark.parametrize("username", ["contest_writer", "qasim", "democracy_writer", "smoke_reader"])
def test_incidental_name_tokens_do_not_make_a_test_account(username):
    user = User(username=username, email=f"{username}@personal.test", hashed_password="unused")
    assert _is_test_account(user) is False


def test_reserved_example_domain_is_a_test_account():
    user = User(username="reader", email="reader@example.com", hashed_password="unused")
    assert _is_test_account(user) is True


async def login_user(client: AsyncClient, username: str, password: str = "password123") -> str:
    """Login and return access token."""
    response = await client.post(
        "/api/auth/login",
        data={"username": username, "password": password},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def auth_headers(token: str) -> dict[str, str]:
    """Return authorization headers."""
    return {"Authorization": f"Bearer {token}"}


def get_or_create_plan(db_session: Session, name: str) -> SubscriptionPlan:
    """Get existing plan or create one for tests."""
    plan = db_session.exec(
        select(SubscriptionPlan).where(SubscriptionPlan.name == name)
    ).first()
    if plan:
        return plan

    plan = SubscriptionPlan(
        name=name,
        display_name=name.title(),
        display_name_en=name.title(),
        price_monthly_cents=0,
        price_yearly_cents=0,
        features={"ai_conversations_per_day": 10, "max_projects": 3},
        is_active=True,
    )
    db_session.add(plan)
    db_session.commit()
    db_session.refresh(plan)
    return plan


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_status", "expected"),
    [
        ("active", "active"),
        ("past_due", "expired"),
        ("canceled", "cancelled"),
        ("CANCELLED", "cancelled"),
    ],
)
def test_normalize_status_aliases(raw_status: str, expected: str):
    assert _normalize_status(raw_status) == expected


@pytest.mark.unit
def test_normalize_status_rejects_unknown_value():
    with pytest.raises(APIException) as exc_info:
        _normalize_status("paused")

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Invalid subscription status: paused"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_status", "expected"),
    [("canceled", "cancelled"), ("past_due", "expired")],
)
def test_resolve_effective_status_preserves_non_active_terminal_status(raw_status: str, expected: str):
    now = utcnow()
    subscription = UserSubscription(
        user_id="user-sub-status-1",
        plan_id="plan-sub-status-1",
        status=raw_status,
        current_period_start=now - timedelta(days=30),
        current_period_end=now + timedelta(days=30),
        cancel_at_period_end=True,
    )

    assert _resolve_effective_status(subscription, now) == expected


@pytest.mark.unit
def test_resolve_effective_status_treats_naive_expired_subscription_as_expired():
    now = utcnow()
    subscription = UserSubscription(
        user_id="user-sub-status-2",
        plan_id="plan-sub-status-2",
        status="active",
        current_period_start=now - timedelta(days=30),
        current_period_end=now.replace(tzinfo=None) - timedelta(minutes=1),
        cancel_at_period_end=False,
    )

    assert _resolve_effective_status(subscription, now) == "expired"


@pytest.mark.integration
async def test_admin_update_subscription_applies_status_with_plan_change(
    client: AsyncClient, db_session: Session
):
    """Admin update should apply status even when plan+duration are included."""
    admin = await create_user(db_session, "admin_sub_1", "admin_sub_1@example.com", is_superuser=True)
    target = await create_user(db_session, "user_sub_1", "user_sub_1@example.com")

    free_plan = get_or_create_plan(db_session, "free")
    pro_plan = get_or_create_plan(db_session, "pro")
    now = utcnow()
    subscription = UserSubscription(
        user_id=target.id,
        plan_id=free_plan.id,
        status="active",
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
        cancel_at_period_end=False,
    )
    db_session.add(subscription)
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.put(
        f"/api/admin/subscriptions/{target.id}",
        headers=auth_headers(token),
        json={"plan_name": "pro", "duration_days": 30, "status": "cancelled"},
    )

    assert response.status_code == 200
    assert response.json()["success"] is True

    refreshed = db_session.exec(
        select(UserSubscription).where(UserSubscription.user_id == target.id)
    ).first()
    assert refreshed is not None
    assert refreshed.plan_id == pro_plan.id
    assert refreshed.status == "cancelled"


@pytest.mark.integration
async def test_admin_update_subscription_rejects_partial_plan_fields(
    client: AsyncClient, db_session: Session
):
    """Admin update should reject payloads with only plan_name or only duration_days."""
    admin = await create_user(db_session, "admin_sub_2", "admin_sub_2@example.com", is_superuser=True)
    target = await create_user(db_session, "user_sub_2", "user_sub_2@example.com")

    free_plan = get_or_create_plan(db_session, "free")
    now = utcnow()
    subscription = UserSubscription(
        user_id=target.id,
        plan_id=free_plan.id,
        status="active",
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
        cancel_at_period_end=False,
    )
    db_session.add(subscription)
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.put(
        f"/api/admin/subscriptions/{target.id}",
        headers=auth_headers(token),
        json={"plan_name": "pro"},
    )

    assert response.status_code == 400


@pytest.mark.integration
async def test_admin_list_excludes_free_and_missing_records_from_totals_and_pages(
    client: AsyncClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    admin = await create_user(db_session, "admin_sub_list", "admin_sub_list@example.com", is_superuser=True)
    free_plan = get_or_create_plan(db_session, "free")
    pro_plan = get_or_create_plan(db_session, "pro")
    now = utcnow()
    monkeypatch.setattr("api.admin.subscriptions.utcnow", lambda: now)
    expected = {}
    for label, plan, status, end_offset in (
        ("expiring", pro_plan, "active", timedelta(days=7)),
        ("active", pro_plan, "active", timedelta(days=7, microseconds=1)),
        ("expired", pro_plan, "active", timedelta()),
        ("cancelled", pro_plan, "canceled", timedelta(days=2)),
        ("free", free_plan, "active", timedelta(days=1)),
        ("missing", None, None, None),
    ):
        name = f"scope_{label}"
        user = await create_user(db_session, name, f"{name}@example.com")
        if plan is not None:
            db_session.add(UserSubscription(
                user_id=user.id,
                plan_id=plan.id,
                status=status,
                current_period_start=now - timedelta(days=30),
                current_period_end=now + end_offset,
            ))
        if plan == pro_plan:
            expected[label] = user.id
    db_session.commit()
    headers = auth_headers(await login_user(client, admin.username))

    seen = set()
    for page in (1, 2, 3):
        response = await client.get(
            "/api/admin/subscriptions", params={"page": page, "page_size": 2}, headers=headers
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 4
        assert payload["summary"] == {"active": 2, "expiring_soon": 1, "expired": 1, "cancelled": 1}
        assert len(payload["items"]) == (0 if page == 3 else 2)
        for item in payload["items"]:
            assert item["user_id"] not in seen
            seen.add(item["user_id"])
    assert seen == set(expected.values())

    response = await client.get("/api/admin/subscriptions?status=expiring_soon", headers=headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 1
    assert [item["user_id"] for item in payload["items"]] == [expected["expiring"]]
    assert payload["summary"] == {"active": 2, "expiring_soon": 1, "expired": 1, "cancelled": 1}
    response = await client.get("/api/admin/subscriptions?status=expired", headers=headers)
    assert [item["user_id"] for item in response.json()["items"]] == [expected["expired"]]

    for excluded in ("scope_free", "scope_missing"):
        response = await client.get("/api/admin/subscriptions", params={"search": excluded}, headers=headers)
        assert response.status_code == 200
        assert response.json()["total"] == 0
        assert response.json()["items"] == []
        assert response.json()["summary"] == {"active": 0, "expiring_soon": 0, "expired": 0, "cancelled": 0}
    response = await client.get("/api/admin/subscriptions?search=SCOPE_ACTIVE&status=expired", headers=headers)
    assert response.json()["total"] == 0
    assert response.json()["summary"] == {"active": 1, "expiring_soon": 0, "expired": 0, "cancelled": 0}


@pytest.mark.integration
async def test_admin_list_subscriptions_uses_latest_grant_for_the_current_period(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_grant", "admin_sub_grant@example.com", is_superuser=True)
    pro_plan = get_or_create_plan(db_session, "pro")
    now = utcnow()
    start = now - timedelta(days=10)
    end = now + timedelta(days=20)
    expected = {}
    for source, metadata in (
        ("payment", {"source": "zpay", "payment_order_id": "order-private-id"}),
        ("redemption", {"source": "redemption_code", "code_id": "code-private-id"}),
        ("admin", {"source": "admin_update", "admin_id": "admin-private-id"}),
        ("unknown", {"source": "migration"}),
    ):
        name = f"grant_{source}"
        owner = await create_user(db_session, name, f"{name}@example.com")
        expected[owner.id] = source
        db_session.add(UserSubscription(
            user_id=owner.id, plan_id=pro_plan.id, current_period_start=start, current_period_end=end,
        ))
        for action, days_ago, plan, period_start, history_metadata in (
            ("upgraded", 10, "pro", start, {"source": "redemption_code"}),
            ("renewed", 3, "pro", start, metadata),
            ("renewal_reminder", 2, "pro", start, {"source": "system"}),
            ("created", 1, "pro", start - timedelta(days=60), {"source": "admin_update"}),
            ("created", 1, "max", start, {"source": "admin_update"}),
        ):
            db_session.add(SubscriptionHistory(
                user_id=owner.id, action=action, plan_name=plan, start_date=period_start, end_date=end,
                event_metadata=history_metadata, created_at=now - timedelta(days=days_ago),
            ))
    db_session.commit()
    headers = auth_headers(await login_user(client, admin.username))
    response = await client.get("/api/admin/subscriptions", headers=headers)

    assert response.status_code == 200
    assert {item["user_id"]: item["grant_source"] for item in response.json()["items"]} == expected
    assert "private-id" not in response.text
    assert "event_metadata" not in response.text


@pytest.mark.integration
async def test_admin_update_subscription_bootstraps_missing_record(
    client: AsyncClient, db_session: Session
):
    """Admin update should bootstrap missing user_subscription before applying changes."""
    admin = await create_user(db_session, "admin_sub_6", "admin_sub_6@example.com", is_superuser=True)
    target = await create_user(db_session, "user_sub_5", "user_sub_5@example.com")
    get_or_create_plan(db_session, "free")

    token = await login_user(client, admin.username)
    response = await client.put(
        f"/api/admin/subscriptions/{target.id}",
        headers=auth_headers(token),
        json={"status": "cancelled"},
    )

    assert response.status_code == 200
    assert response.json()["success"] is True

    refreshed = db_session.exec(
        select(UserSubscription).where(UserSubscription.user_id == target.id)
    ).first()
    assert refreshed is not None
    assert refreshed.status == "cancelled"


@pytest.mark.integration
async def test_admin_update_plan_not_found_returns_404(
    client: AsyncClient, db_session: Session
):
    """Admin update plan should return 404 instead of internal error when plan does not exist."""
    admin = await create_user(db_session, "admin_sub_4", "admin_sub_4@example.com", is_superuser=True)
    token = await login_user(client, admin.username)

    response = await client.put(
        "/api/admin/plans/non-existent-plan-id",
        headers=auth_headers(token),
        json={"display_name": "Pro+"},
    )

    assert response.status_code == 404


@pytest.mark.integration
async def test_admin_create_code_returns_503_when_hmac_secret_invalid(
    client: AsyncClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """Admin create code should surface config error when HMAC secret is invalid."""
    monkeypatch.setenv("REDEMPTION_CODE_HMAC_SECRET", "too-short-secret")

    admin = await create_user(db_session, "admin_sub_5", "admin_sub_5@example.com", is_superuser=True)
    get_or_create_plan(db_session, "pro")
    token = await login_user(client, admin.username)

    response = await client.post(
        "/api/admin/codes",
        headers=auth_headers(token),
        json={"tier": "pro", "duration_days": 30, "code_type": "single_use"},
    )

    assert response.status_code == 503
    data = response.json()
    assert data["detail"] == "ERR_SERVICE_UNAVAILABLE"
    assert data["error_code"] == "ERR_SERVICE_UNAVAILABLE"
    assert "REDEMPTION_CODE_HMAC_SECRET" in data["error_detail"]


@pytest.mark.integration
async def test_admin_create_code_succeeds_when_hmac_secret_is_valid(
    client: AsyncClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """Admin create code should succeed when HMAC secret is configured correctly."""
    monkeypatch.setenv("REDEMPTION_CODE_HMAC_SECRET", "a" * 32)

    admin = await create_user(db_session, "admin_sub_6", "admin_sub_6@example.com", is_superuser=True)
    get_or_create_plan(db_session, "pro")
    token = await login_user(client, admin.username)

    response = await client.post(
        "/api/admin/codes",
        headers=auth_headers(token),
        json={"tier": "pro", "duration_days": 30, "code_type": "single_use"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["code"].startswith("ERG-")
    assert data["tier"] == "pro"
    assert data["code_type"] == "single_use"


@pytest.mark.integration
async def test_admin_create_codes_batch_returns_503_when_hmac_secret_invalid(
    client: AsyncClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """Batch create should also surface config error when HMAC secret is invalid."""
    monkeypatch.setenv("REDEMPTION_CODE_HMAC_SECRET", "short")

    admin = await create_user(db_session, "admin_sub_7", "admin_sub_7@example.com", is_superuser=True)
    get_or_create_plan(db_session, "pro")
    token = await login_user(client, admin.username)

    response = await client.post(
        "/api/admin/codes/batch",
        headers=auth_headers(token),
        json={
            "tier": "pro",
            "duration_days": 30,
            "count": 2,
            "code_type": "single_use",
        },
    )

    assert response.status_code == 503
    data = response.json()
    assert data["detail"] == "ERR_SERVICE_UNAVAILABLE"
    assert data["error_code"] == "ERR_SERVICE_UNAVAILABLE"
    assert "REDEMPTION_CODE_HMAC_SECRET" in data["error_detail"]


@pytest.mark.integration
async def test_admin_list_subscriptions_status_filter_active_only_returns_active_non_free(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_1", "admin_sub_filter_1@example.com", is_superuser=True)
    active_user = await create_user(db_session, "active_user_1", "active_user_1@example.com")
    expired_user = await create_user(db_session, "expired_user_1", "expired_user_1@example.com")
    cancelled_user = await create_user(db_session, "cancelled_user_1", "cancelled_user_1@example.com")
    virtual_user = await create_user(db_session, "virtual_user_1", "virtual_user_1@example.com")

    pro_plan = get_or_create_plan(db_session, "pro")
    now = utcnow()
    db_session.add(UserSubscription(
        user_id=active_user.id,
        plan_id=pro_plan.id,
        status="active",
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=30),
        cancel_at_period_end=False,
    ))
    db_session.add(UserSubscription(
        user_id=expired_user.id,
        plan_id=pro_plan.id,
        status="active",
        current_period_start=now - timedelta(days=40),
        current_period_end=now - timedelta(days=1),
        cancel_at_period_end=False,
    ))
    db_session.add(UserSubscription(
        user_id=cancelled_user.id,
        plan_id=pro_plan.id,
        status="cancelled",
        current_period_start=now - timedelta(days=10),
        current_period_end=now + timedelta(days=20),
        cancel_at_period_end=True,
    ))
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.get(
        "/api/admin/subscriptions?status=active&page=1&page_size=100",
        headers=auth_headers(token),
    )

    assert response.status_code == 200
    users_by_id = {item["user_id"]: item for item in response.json()["items"]}

    assert active_user.id in users_by_id
    assert users_by_id[active_user.id]["effective_status"] == "active"

    assert virtual_user.id not in users_by_id

    assert expired_user.id not in users_by_id
    assert cancelled_user.id not in users_by_id


@pytest.mark.integration
async def test_admin_list_subscriptions_status_filter_expired_normalizes_past_due(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_2", "admin_sub_filter_2@example.com", is_superuser=True)
    expired_by_period_user = await create_user(db_session, "expired_by_period_1", "expired_by_period_1@example.com")
    past_due_user = await create_user(db_session, "past_due_user_1", "past_due_user_1@example.com")
    expired_status_user = await create_user(db_session, "expired_status_user_1", "expired_status_user_1@example.com")
    active_user = await create_user(db_session, "active_user_2", "active_user_2@example.com")

    pro_plan = get_or_create_plan(db_session, "pro")
    now = utcnow()
    db_session.add(UserSubscription(
        user_id=expired_by_period_user.id,
        plan_id=pro_plan.id,
        status="active",
        current_period_start=now - timedelta(days=45),
        current_period_end=now - timedelta(days=1),
        cancel_at_period_end=False,
    ))
    db_session.add(UserSubscription(
        user_id=past_due_user.id,
        plan_id=pro_plan.id,
        status="past_due",
        current_period_start=now - timedelta(days=15),
        current_period_end=now + timedelta(days=15),
        cancel_at_period_end=False,
    ))
    db_session.add(UserSubscription(
        user_id=expired_status_user.id,
        plan_id=pro_plan.id,
        status="expired",
        current_period_start=now - timedelta(days=60),
        current_period_end=now - timedelta(days=30),
        cancel_at_period_end=False,
    ))
    db_session.add(UserSubscription(
        user_id=active_user.id,
        plan_id=pro_plan.id,
        status="active",
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=15),
        cancel_at_period_end=False,
    ))
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.get(
        "/api/admin/subscriptions?status=expired&page=1&page_size=100",
        headers=auth_headers(token),
    )

    assert response.status_code == 200
    users_by_id = {item["user_id"]: item for item in response.json()["items"]}

    assert expired_by_period_user.id in users_by_id
    assert users_by_id[expired_by_period_user.id]["effective_status"] == "expired"

    assert past_due_user.id in users_by_id
    assert users_by_id[past_due_user.id]["status"] == "expired"
    assert users_by_id[past_due_user.id]["effective_status"] == "expired"

    assert expired_status_user.id in users_by_id
    assert users_by_id[expired_status_user.id]["status"] == "expired"

    assert active_user.id not in users_by_id


@pytest.mark.integration
async def test_admin_list_subscriptions_status_filter_cancelled_accepts_canceled_alias(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_3", "admin_sub_filter_3@example.com", is_superuser=True)
    cancelled_user = await create_user(db_session, "cancelled_user_2", "cancelled_user_2@example.com")
    canceled_user = await create_user(db_session, "canceled_user_1", "canceled_user_1@example.com")
    active_user = await create_user(db_session, "active_user_3", "active_user_3@example.com")

    pro_plan = get_or_create_plan(db_session, "pro")
    now = utcnow()
    db_session.add(UserSubscription(
        user_id=cancelled_user.id,
        plan_id=pro_plan.id,
        status="cancelled",
        current_period_start=now - timedelta(days=5),
        current_period_end=now + timedelta(days=20),
        cancel_at_period_end=True,
    ))
    db_session.add(UserSubscription(
        user_id=canceled_user.id,
        plan_id=pro_plan.id,
        status="canceled",
        current_period_start=now - timedelta(days=5),
        current_period_end=now + timedelta(days=20),
        cancel_at_period_end=True,
    ))
    db_session.add(UserSubscription(
        user_id=active_user.id,
        plan_id=pro_plan.id,
        status="active",
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=20),
        cancel_at_period_end=False,
    ))
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.get(
        "/api/admin/subscriptions?status=cancelled&page=1&page_size=100",
        headers=auth_headers(token),
    )

    assert response.status_code == 200
    users_by_id = {item["user_id"]: item for item in response.json()["items"]}

    assert cancelled_user.id in users_by_id
    assert users_by_id[cancelled_user.id]["status"] == "cancelled"
    assert users_by_id[cancelled_user.id]["effective_status"] == "cancelled"

    assert canceled_user.id in users_by_id
    assert users_by_id[canceled_user.id]["status"] == "cancelled"
    assert users_by_id[canceled_user.id]["effective_status"] == "cancelled"

    assert active_user.id not in users_by_id


@pytest.mark.integration
async def test_admin_get_user_subscription_not_found_returns_404(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_4", "admin_sub_filter_4@example.com", is_superuser=True)
    target = await create_user(db_session, "user_without_sub_1", "user_without_sub_1@example.com")
    token = await login_user(client, admin.username)

    response = await client.get(
        f"/api/admin/subscriptions/{target.id}",
        headers=auth_headers(token),
    )

    assert response.status_code == 404


@pytest.mark.integration
async def test_admin_list_subscriptions_only_marks_reserved_test_domain(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_5", "admin_sub_filter_5@example.com", is_superuser=True)
    demo_user = await create_user(db_session, "demo_writer_1", "demo_writer_1@zenstory.ai")
    normal_user = await create_user(db_session, "normal_writer_1", "normal_writer_1@zenstory.ai")

    pro_plan = get_or_create_plan(db_session, "pro")
    now = utcnow()
    for user in (demo_user, normal_user, admin):
        db_session.add(UserSubscription(
            user_id=user.id,
            plan_id=pro_plan.id,
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
        ))
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.get(
        "/api/admin/subscriptions?page=1&page_size=100",
        headers=auth_headers(token),
    )

    assert response.status_code == 200
    users_by_id = {item["user_id"]: item for item in response.json()["items"]}

    assert users_by_id[demo_user.id]["is_test_account"] is False
    assert users_by_id[normal_user.id]["is_test_account"] is False
    assert users_by_id[admin.id]["is_test_account"] is True


@pytest.mark.integration
async def test_admin_list_subscriptions_invalid_status_returns_400(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_6", "admin_sub_filter_6@example.com", is_superuser=True)
    token = await login_user(client, admin.username)

    response = await client.get(
        "/api/admin/subscriptions?status=unknown&page=1&page_size=20",
        headers=auth_headers(token),
    )

    assert response.status_code == 400


@pytest.mark.integration
async def test_admin_list_subscriptions_status_alias_past_due_matches_expired_filter(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_7", "admin_sub_filter_7@example.com", is_superuser=True)
    past_due_user = await create_user(db_session, "past_due_user_2", "past_due_user_2@example.com")
    active_user = await create_user(db_session, "active_user_4", "active_user_4@example.com")

    pro_plan = get_or_create_plan(db_session, "pro")
    now = utcnow()
    db_session.add(UserSubscription(
        user_id=past_due_user.id,
        plan_id=pro_plan.id,
        status="past_due",
        current_period_start=now - timedelta(days=10),
        current_period_end=now + timedelta(days=10),
        cancel_at_period_end=False,
    ))
    db_session.add(UserSubscription(
        user_id=active_user.id,
        plan_id=pro_plan.id,
        status="active",
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=10),
        cancel_at_period_end=False,
    ))
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.get(
        "/api/admin/subscriptions?status=past_due&page=1&page_size=100",
        headers=auth_headers(token),
    )

    assert response.status_code == 200
    users_by_id = {item["user_id"]: item for item in response.json()["items"]}
    assert past_due_user.id in users_by_id
    assert users_by_id[past_due_user.id]["status"] == "expired"
    assert active_user.id not in users_by_id


@pytest.mark.integration
async def test_admin_get_user_subscription_returns_plan_and_quota_when_present(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_8", "admin_sub_filter_8@example.com", is_superuser=True)
    target = await create_user(db_session, "user_with_sub_1", "user_with_sub_1@example.com")
    free_plan = get_or_create_plan(db_session, "free")
    now = utcnow()

    db_session.add(UserSubscription(
        user_id=target.id,
        plan_id=free_plan.id,
        status="active",
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
        cancel_at_period_end=False,
    ))
    db_session.add(
        UsageQuota(
            user_id=target.id,
            period_start=now - timedelta(days=1),
            period_end=now + timedelta(days=29),
            ai_conversations_used=3,
            material_uploads_used=1,
            material_decompositions_used=0,
            custom_skills_used=0,
            inspiration_copies_used=0,
            last_reset_at=now - timedelta(days=1),
            metadata={},
        )
    )
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.get(
        f"/api/admin/subscriptions/{target.id}",
        headers=auth_headers(token),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["subscription"]["user_id"] == target.id
    assert payload["plan"]["name"] == "free"
    assert "quota" not in payload


@pytest.mark.integration
async def test_admin_update_subscription_user_not_found_returns_404(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_9", "admin_sub_filter_9@example.com", is_superuser=True)
    token = await login_user(client, admin.username)

    response = await client.put(
        "/api/admin/subscriptions/non-existent-user-id",
        headers=auth_headers(token),
        json={"status": "cancelled"},
    )

    assert response.status_code == 404


@pytest.mark.integration
async def test_admin_update_subscription_without_any_changes_returns_400(
    client: AsyncClient, db_session: Session
):
    admin = await create_user(db_session, "admin_sub_filter_10", "admin_sub_filter_10@example.com", is_superuser=True)
    target = await create_user(db_session, "user_no_change_1", "user_no_change_1@example.com")
    free_plan = get_or_create_plan(db_session, "free")
    now = utcnow()
    db_session.add(UserSubscription(
        user_id=target.id,
        plan_id=free_plan.id,
        status="active",
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
        cancel_at_period_end=False,
    ))
    db_session.commit()

    token = await login_user(client, admin.username)
    response = await client.put(
        f"/api/admin/subscriptions/{target.id}",
        headers=auth_headers(token),
        json={},
    )

    assert response.status_code == 400
