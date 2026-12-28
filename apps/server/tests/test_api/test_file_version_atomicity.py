"""Lazy subscription expiry cannot commit an in-flight file save."""
from datetime import UTC, datetime, timedelta

from sqlmodel import Session, select

from api import files
from models import File, FileVersion, Project, User
from models.subscription import SubscriptionPlan, UserSubscription
from services.features.file_version_service import get_file_version_service


def test_expired_subscription_precheck_keeps_content_and_snapshot_atomic(db_session, monkeypatch):
    user = User(username="expired-version", email="expired-version@example.test", hashed_password="unused", email_verified=True)
    plan = SubscriptionPlan(name="pro", display_name="Pro", features={"file_versions_per_file": 50})
    db_session.add_all([user, plan])
    db_session.flush()
    project = Project(name="Atomic expired save", owner_id=user.id)
    expired_end = datetime(2026, 1, 1, tzinfo=UTC)
    subscription = UserSubscription(user_id=user.id, plan_id=plan.id, status="active", current_period_start=expired_end - timedelta(days=30), current_period_end=expired_end)
    db_session.add_all([project, subscription])
    db_session.flush()
    file = File(project_id=project.id, title="Draft", file_type="draft", content="Original")
    db_session.add(file)
    db_session.commit()
    db_session.refresh(subscription)

    service = get_file_version_service()
    committed_at_count = []

    def fail_to_count(*_args, **_kwargs):
        # The lapsed subscription was just marked expired; nothing may be committed yet.
        with Session(db_session.get_bind()) as other:
            committed_at_count.append((other.get(File, file.id).content, other.get(UserSubscription, subscription.id).status))
        raise RuntimeError("version quota query unavailable")

    monkeypatch.setattr(service, "get_version_count", fail_to_count)
    saved = files.update_file(file.id, files.FileUpdate(content="Changed before snapshot"), current_user=user, session=db_session)

    # A history failure never blocks the text; its savepoint takes the expiry back with it.
    assert committed_at_count == [("Original", "active")]
    assert saved.version_quota_exceeded is False
    db_session.refresh(file)
    db_session.refresh(subscription)
    assert file.content == "Changed before snapshot"
    assert subscription.status == "active"
    assert db_session.exec(select(FileVersion).where(FileVersion.file_id == file.id)).all() == []
