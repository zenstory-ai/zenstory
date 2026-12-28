"""The worker re-checks a trial's limits before any model call and refuses what it cannot trust."""

import pytest

from core.error_codes import ErrorCode
from flows.pipelines.novel_ingestion_v3_flow import _enforce_trial_scope
from models import User
from models.material_models import Chapter, IngestionJob, Novel
from services.material.ingestion_jobs_service import IngestionJobsService
from services.material.job_errors import MaterialPipelineError


def _job(session, *, chapters, billing, stage0=None):
    user = User(username="worker", email="worker@example.com", hashed_password="x")
    session.add(user)
    session.flush()
    novel = Novel(user_id=user.id, title="t", source_meta="{}")
    session.add(novel)
    session.flush()
    ids = []
    for number, length in enumerate(chapters, start=1):
        chapter = Chapter(novel_id=novel.id, chapter_number=number, title=f"c{number}", original_content="字" * length)
        session.add(chapter)
        session.flush()
        ids.append(chapter.id)
    job = IngestionJob(novel_id=novel.id, source_path="x", status="processing", total_chapters=len(chapters), processed_chapters=0)
    IngestionJobsService.set_billing(job, **billing)
    if stage0 is not None:
        job.update_stage_progress("stage0", "completed", **stage0)
    session.add(job)
    session.commit()
    return job, ids


@pytest.fixture(autouse=True)
def worker_session(monkeypatch, db_session):
    from contextlib import contextmanager

    import flows.pipelines.novel_ingestion_v3_flow as flow_mod

    @contextmanager
    def session_ctx():
        yield db_session

    monkeypatch.setattr(flow_mod, "get_prefect_db_session", session_ctx)


TRIAL = {"quota_mode": "trial", "chapter_limit": 3, "character_limit": 15_000}


def test_a_trial_within_its_limits_passes(db_session):
    job, ids = _job(db_session, chapters=[5_000, 5_000, 5_000], billing=TRIAL)

    _enforce_trial_scope(job.id, ids)


@pytest.mark.parametrize(
    ("chapters", "billing"),
    [
        pytest.param([100] * 4, TRIAL, id="too_many_chapters"),
        pytest.param([15_001], TRIAL, id="too_many_characters"),
        pytest.param([100], {"quota_mode": "trial", "character_limit": 15_000}, id="missing_chapter_limit"),
        pytest.param([100], {"quota_mode": "trial", "chapter_limit": 3}, id="missing_character_limit"),
        pytest.param([100], {**TRIAL, "chapter_limit": 0}, id="zero_chapter_limit"),
        pytest.param([100], {**TRIAL, "chapter_limit": -1}, id="negative_chapter_limit"),
        pytest.param([100], {**TRIAL, "chapter_limit": 20}, id="oversized_chapter_limit"),
        pytest.param([100], {**TRIAL, "character_limit": 300_000}, id="oversized_character_limit"),
        pytest.param([100], {**TRIAL, "character_limit": True}, id="boolean_character_limit"),
    ],
)
def test_a_trial_that_cannot_be_trusted_stops_before_any_model_call(db_session, chapters, billing):
    job, ids = _job(db_session, chapters=chapters, billing=billing)

    with pytest.raises(MaterialPipelineError) as stopped:
        _enforce_trial_scope(job.id, ids)

    assert stopped.value.error_code == ErrorCode.MATERIAL_TRIAL_LIMIT_INVALID


def test_front_matter_found_by_stage0_is_one_entry_on_top_of_the_chapters(db_session):
    job, ids = _job(db_session, chapters=[200, 100, 100, 100], billing=TRIAL, stage0={"has_front_matter": True})

    _enforce_trial_scope(job.id, ids)


@pytest.mark.parametrize(
    ("chapters", "stage0"),
    [
        pytest.param([100] * 5, {"has_front_matter": True}, id="four_chapters_after_front_matter"),
        pytest.param([100] * 4, {"has_front_matter": False}, id="no_front_matter"),
        pytest.param([100] * 4, {"has_front_matter": 1}, id="malformed_front_matter"),
        pytest.param([3_001, 4_000, 4_000, 4_000], {"has_front_matter": True}, id="characters_include_front_matter"),
    ],
)
def test_front_matter_does_not_loosen_the_other_limits(db_session, chapters, stage0):
    job, ids = _job(db_session, chapters=chapters, billing=TRIAL, stage0=stage0)

    with pytest.raises(MaterialPipelineError) as stopped:
        _enforce_trial_scope(job.id, ids)

    assert stopped.value.error_code == ErrorCode.MATERIAL_TRIAL_LIMIT_INVALID


def test_a_paid_job_is_not_checked(db_session):
    job, ids = _job(db_session, chapters=[60_000] * 5, billing={"quota_charged": True, "chapter_limit": 3})

    _enforce_trial_scope(job.id, ids)


def test_enforce_trial_scope_uses_sql_length_sum_without_fetching_chapter_bodies(db_session):
    from sqlalchemy import event

    job, ids = _job(db_session, chapters=[4_000, 4_000, 4_000], billing=TRIAL)
    statements: list[str] = []
    engine = db_session.get_bind()

    def _on_exec(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _on_exec)
    try:
        _enforce_trial_scope(job.id, ids)
    finally:
        event.remove(engine, "before_cursor_execute", _on_exec)

    chapter_selects = [
        sql for sql in statements if sql.lstrip().upper().startswith("SELECT") and "FROM chapters" in sql
    ]
    assert len(chapter_selects) == 1
    projection = chapter_selects[0].split("FROM chapters", 1)[0].lower()
    assert "sum(" in projection and "length(" in projection


def test_enforce_trial_scope_handles_empty_chapter_ids_and_null_content(db_session):
    job, ids = _job(db_session, chapters=[0], billing=TRIAL)
    chapter = db_session.get(Chapter, ids[0])
    chapter.original_content = None
    db_session.add(chapter)
    db_session.commit()

    _enforce_trial_scope(job.id, ids)
    _enforce_trial_scope(job.id, [])
