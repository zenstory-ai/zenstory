"""When a file already holds the plan's user versions, the oldest one makes room for a new save.

Storage is incremental, so removing a version must leave every remaining one reconstructing
byte for byte. The long random sequences compare each remaining version with an independent
record of the text it was created from.
"""

import random
import threading
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from core.error_handler import APIException
from models import File, FileVersion, Snapshot, User
from models.file_version import (
    CHANGE_SOURCE_AI,
    CHANGE_SOURCE_SYSTEM,
    CHANGE_SOURCE_USER,
    CHANGE_TYPE_AI_EDIT,
)
from models.subscription import SubscriptionPlan, UserSubscription
from services.features.file_version_service import FileVersionService, VersionNotFoundError
from tests._factories import make_file, make_project, make_user

LINES = [
    "　　夜里起了风，檐下的灯笼晃个不停。\n",
    "\n",
    "---\n",
    "+++ 他停住了。\n",
    "@@ -1,2 +1,2 @@\n",
    "- 一条清单\n",
    "　　“走吧。”🙂\r\n",
    "同一行\n",
    "同一行\n",
    "行内分隔\u2028后半句\n",
    "结尾没有换行",
]


def _setup(session: Session, name: str, limit: int, content: str = "") -> tuple[User, File]:
    user = make_user(session, name)
    plan = SubscriptionPlan(
        name=f"rolling-{user.id[:8]}",
        display_name="Rolling",
        display_name_en="Rolling",
        price_monthly_cents=1,
        price_yearly_cents=1,
        features={"file_versions_per_file": limit},
        is_active=True,
    )
    session.add(plan)
    session.commit()
    now = datetime.utcnow()
    session.add(
        UserSubscription(
            user_id=user.id,
            plan_id=plan.id,
            status="active",
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=30),
        )
    )
    session.commit()
    project = make_project(session, user.id, name="Rolling")
    return user, make_file(session, project.id, title="第一章", file_type="draft", content=content)


def _versions(session: Session, file_id: str) -> list[FileVersion]:
    session.expire_all()
    return list(
        session.exec(
            select(FileVersion).where(FileVersion.file_id == file_id).order_by(FileVersion.version_number)
        ).all()
    )


def _user_numbers(session: Session, file_id: str) -> list[int]:
    return [v.version_number for v in _versions(session, file_id) if v.change_source == CHANGE_SOURCE_USER]


def _save(session: Session, user: User, file: File, content: str) -> FileVersion:
    return FileVersionService().create_version(session, file.id, content, user_id=user.id)


def _mutate(rng: random.Random, text: str) -> str:
    lines = text.splitlines(keepends=True)
    for _ in range(rng.randint(1, 4)):
        index = rng.randint(0, len(lines))
        match rng.choice(["insert", "insert", "delete", "replace"]):
            case "insert":
                lines.insert(index, rng.choice(LINES))
            case "delete":
                del lines[index : index + rng.randint(1, 3)]
            case "replace":
                lines[index : index + 1] = [f"第{rng.randint(0, 999)}句\n"]
    return "" if rng.random() < 0.03 else "".join(lines)


@pytest.mark.parametrize("limit", [2, 10])
@pytest.mark.parametrize("seed", range(3))
def test_random_history_keeps_every_remaining_version_exact(db_session: Session, limit: int, seed: int):
    rng = random.Random(f"{limit}-{seed}")
    user, file = _setup(db_session, f"rolling_random_{limit}_{seed}", limit)
    service = FileVersionService()
    recorded: dict[str, str] = {}
    known: dict[str, FileVersion] = {}
    highest = 0
    evictions = 0
    snapshot = Snapshot(project_id=file.project_id, data="{}")
    db_session.add(snapshot)
    db_session.commit()

    for _ in range(90):
        live = db_session.get(File, file.id).content or ""
        before = list(known.values())
        rolled_back = False
        action = rng.choices(["user", "ai", "system", "amend", "rollback", "snapshot"], [8, 4, 1, 2, 3, 0.4])[0]
        if action in {"user", "ai", "system"}:
            text = _mutate(rng, live)
            db_session.get(File, file.id).content = text
            db_session.commit()
            service.create_version(
                db_session,
                file.id,
                text,
                change_source=action,
                change_type=CHANGE_TYPE_AI_EDIT if action == "ai" else "edit",
                user_id=user.id if action == "user" else None,
            )
        elif action == "amend" and before and before[-1].change_source == CHANGE_SOURCE_USER:
            text = _mutate(rng, live)
            latest = service.get_latest_version(db_session, file.id)
            service.amend_latest_user_version(db_session, latest, text)
            db_session.get(File, file.id).content = text
            db_session.commit()
            recorded[latest.id] = text
        elif action == "rollback" and before:
            target = rng.choice(before)
            expected = recorded[target.id]
            restored, new_version, exceeded = service.rollback_to_version(
                db_session, file.id, target.version_number, user_id=user.id
            )
            assert restored.content == expected
            assert (new_version is None) == exceeded
            rolled_back = True
        elif action == "snapshot" and before and sum(v.snapshot_id is not None for v in before) < limit - 1:
            row = db_session.get(FileVersion, rng.choice(before).id)
            row.snapshot_id = snapshot.id
            db_session.commit()

        rows = _versions(db_session, file.id)
        current = db_session.get(File, file.id).content or ""
        added = [row for row in rows if row.id not in known]
        for row in added:
            # The only version that is not the live text is the backup taken before a restore.
            is_backup = rolled_back and row.change_source == CHANGE_SOURCE_SYSTEM
            recorded[row.id] = live if is_backup else current
            assert row.version_number > highest, "a version number was reused"
            highest = row.version_number

        # At most one version leaves, only for a new user version, and it is the oldest eligible one.
        gone = [v for v in before if v.id not in {row.id for row in rows}]
        if gone:
            evictions += 1
            eligible = [v for v in before if v.change_source == CHANGE_SOURCE_USER and v.snapshot_id is None]
            assert [v.id for v in gone] == [eligible[0].id]
            assert sum(row.change_source == CHANGE_SOURCE_USER for row in added) == 1
        assert sum(row.change_source == CHANGE_SOURCE_USER for row in rows) <= limit

        for row in rows:
            assert service._get_contents_for_versions(db_session, {file.id: row}) == {file.id: recorded[row.id]}
        if rows:
            content, previous = service._reconstruct_version_and_prev(db_session, rows[-1])
            assert content == recorded[rows[-1].id]
            if previous is not None:
                assert previous == (recorded[rows[-2].id] if len(rows) > 1 else "")
        known = {row.id: FileVersion(**row.model_dump()) for row in rows}

    assert evictions > 5
    rows = _versions(db_session, file.id)
    for row in rows:
        assert service.get_content_at_version(db_session, file.id, row.version_number) == recorded[row.id]
    comparison = service.compare_versions(db_session, file.id, rows[0].version_number, rows[-1].version_number)
    added = [line["content"] for line in comparison["html_diff"] if line["type"] in {"equal", "added"}]
    assert added == recorded[rows[-1].id].splitlines()


def test_one_new_version_removes_exactly_one_after_a_larger_plan_ended(db_session: Session):
    user, file = _setup(db_session, "rolling_over_limit", 5)
    service = FileVersionService()
    for index in range(12):
        service.create_version(db_session, file.id, f"第 {index} 版\n")
    assert len(_user_numbers(db_session, file.id)) == 12

    _save(db_session, user, file, "到期后的第一次保存\n")
    assert _user_numbers(db_session, file.id) == list(range(2, 14))
    _save(db_session, user, file, "到期后的第二次保存\n")
    assert _user_numbers(db_session, file.id) == list(range(3, 15))


def test_ai_system_snapshot_and_latest_versions_are_never_removed(db_session: Session):
    user, file = _setup(db_session, "rolling_protected", 2)
    service = FileVersionService()
    snapshot = Snapshot(project_id=file.project_id, data="{}")
    db_session.add(snapshot)
    db_session.commit()
    service.create_version(db_session, file.id, "系统\n", change_source=CHANGE_SOURCE_SYSTEM)
    service.create_version(db_session, file.id, "AI\n", change_source=CHANGE_SOURCE_AI)
    milestone = _save(db_session, user, file, "里程碑\n")
    milestone.snapshot_id = snapshot.id
    db_session.add(milestone)
    db_session.commit()
    _save(db_session, user, file, "手动\n")

    # Full, and the only unlinked user version is the latest one: nothing can make room.
    with pytest.raises(APIException) as refused:
        _save(db_session, user, file, "再写\n")
    assert refused.value.status_code == 402
    db_session.rollback()
    assert [v.version_number for v in _versions(db_session, file.id)] == [1, 2, 3, 4]

    service.create_version(db_session, file.id, "AI 又写\n", change_source=CHANGE_SOURCE_AI)
    _save(db_session, user, file, "再写\n")
    assert [v.version_number for v in _versions(db_session, file.id)] == [1, 2, 3, 5, 6]


def test_amend_uses_the_previous_remaining_version(db_session: Session):
    user, file = _setup(db_session, "rolling_amend_gap", 1)
    service = FileVersionService()
    service.create_version(db_session, file.id, "AI\n原稿\n", change_source=CHANGE_SOURCE_AI)
    _save(db_session, user, file, "手动\n原稿\n")
    service.create_version(db_session, file.id, "AI 二\n原稿\n", change_source=CHANGE_SOURCE_AI)
    latest = _save(db_session, user, file, "手动二\n原稿\n")
    # Leave a gap right before the latest version.
    db_session.delete(service.get_version_by_number(db_session, file.id, 3))
    db_session.commit()
    service.amend_latest_user_version(db_session, latest, "改写\n原稿\n")
    db_session.commit()

    assert [v.version_number for v in _versions(db_session, file.id)] == [1, 4]
    assert service.get_content_at_version(db_session, file.id, 4) == "改写\n原稿\n"


@pytest.mark.parametrize("failing_step", ["evict", "insert"])
def test_failure_while_rolling_keeps_text_and_history(db_session: Session, monkeypatch, failing_step: str):
    """Restore is the service's own save path: its text persists and no version is lost."""
    user, file = _setup(db_session, f"rolling_fail_{failing_step}", 3)
    service = FileVersionService()
    texts = {n: f"第 {n} 版\n同一行\n" for n in range(1, 5)}
    for number in (1, 2, 3):
        _save(db_session, user, file, texts[number])
    service.create_version(db_session, file.id, texts[4], change_source=CHANGE_SOURCE_AI)
    db_session.get(File, file.id).content = texts[4]
    db_session.commit()
    stored = [(v.id, v.content, v.is_base_version) for v in _versions(db_session, file.id)]

    if failing_step == "evict":
        real_evict = FileVersionService._evict_oldest_user_version

        def evict_then_fail(self, session, file_id):
            assert real_evict(self, session, file_id) is True
            raise RuntimeError("storage unavailable")

        monkeypatch.setattr(FileVersionService, "_evict_oldest_user_version", evict_then_fail)
    else:
        def fail(*_args, **_kwargs):
            raise RuntimeError("storage unavailable")

        monkeypatch.setattr(FileVersionService, "_calculate_diff_stats", fail)

    restored, new_version, exceeded = service.rollback_to_version(db_session, file.id, 2, user_id=user.id)

    assert restored.content == texts[2]
    assert new_version is None
    assert exceeded is (failing_step == "evict")
    assert [(v.id, v.content, v.is_base_version) for v in _versions(db_session, file.id)] == stored
    assert db_session.get(File, file.id).content == texts[2]


def test_reader_that_loaded_a_delta_before_eviction_still_gets_its_text(db_session: Session):
    """The next delta turns into a base under a reader that already holds the old row."""
    user, file = _setup(db_session, "rolling_reader", 3)
    texts = [f"第 {n} 版\n同一行\n" for n in range(1, 5)]
    for text in texts[:3]:
        _save(db_session, user, file, text)

    service = FileVersionService()
    with Session(db_session.get_bind()) as reader:
        loaded = {n: service.get_version_by_number(reader, file.id, n) for n in (1, 2, 3)}
        assert loaded[2].is_base_version is False
        reader.commit()
        # Attributes loaded before the eviction, as in the middle of a request.
        for row in loaded.values():
            _ = row.content
        _save(db_session, user, file, texts[3])

        assert service._get_contents_for_versions(reader, {file.id: loaded[2]}) == {file.id: texts[1]}
        assert service._get_contents_for_versions(reader, {file.id: loaded[3]}) == {file.id: texts[2]}
        reader.rollback()
        with pytest.raises(VersionNotFoundError):
            service.get_content_at_version(reader, file.id, 1)


def test_concurrent_saves_on_a_full_file_each_remove_one(db_session: Session):
    user, file = _setup(db_session, "rolling_concurrent", 4)
    for number in range(1, 5):
        _save(db_session, user, file, f"第 {number} 版\n")
    user_id, file_id = user.id, file.id
    engine = db_session.get_bind()
    db_session.rollback()
    barrier = threading.Barrier(4)
    errors: list[Exception] = []

    def save(index: int) -> None:
        try:
            with Session(engine) as session:
                barrier.wait(timeout=10)
                FileVersionService().create_version(session, file_id, f"并发 {index}\n", user_id=user_id)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(index,)) for index in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert _user_numbers(db_session, file_id) == [5, 6, 7, 8]
    service = FileVersionService()
    assert {service.get_content_at_version(db_session, file_id, n) for n in (5, 6, 7, 8)} == {
        f"并发 {index}\n" for index in range(4)
    }


def test_version_number_conflict_retry_evicts_only_once(db_session: Session):
    """A lost insert race rolls the eviction back; the retry removes one version, not two."""
    user, file = _setup(db_session, "rolling_retry", 3)
    for number in range(1, 4):
        _save(db_session, user, file, f"第 {number} 版\n")
    file_id, project_id = file.id, file.project_id
    engine = db_session.get_bind()
    raced = False

    def insert_rival(_session, _context, _instances):
        nonlocal raced
        if raced or not any(isinstance(row, FileVersion) for row in _session.new):
            return
        raced = True
        # A writer that does not take the file lock claims number 4 first.
        with Session(engine) as rival:
            rival.add(
                FileVersion(
                    file_id=file_id,
                    project_id=project_id,
                    version_number=4,
                    content="抢先\n",
                    is_base_version=True,
                    change_source=CHANGE_SOURCE_SYSTEM,
                )
            )
            rival.commit()

    event.listen(db_session, "before_flush", insert_rival)
    try:
        created = _save(db_session, user, file, "第 4 次手动\n")
    finally:
        event.remove(db_session, "before_flush", insert_rival)

    assert raced and created.version_number == 5
    assert [v.version_number for v in _versions(db_session, file_id)] == [2, 3, 4, 5]
    service = FileVersionService()
    assert [service.get_content_at_version(db_session, file_id, n) for n in (2, 3, 4, 5)] == [
        "第 2 版\n", "第 3 版\n", "抢先\n", "第 4 次手动\n",
    ]
