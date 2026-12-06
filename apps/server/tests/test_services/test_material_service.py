"""Unit tests for Material Library services (Novels, Chapters, Characters, Plots, IngestionJobs, Checkpoints, Stats)."""

import json
from datetime import datetime, timedelta

import pytest
from sqlmodel import Session

from models.material_models import Chapter, Character, IngestionJob, Novel, ProcessCheckpoint
from services.material import (
    ChaptersService,
    CharactersService,
    CheckpointService,
    IngestionJobsService,
    NovelsService,
    PlotsService,
    StatsService,
)


def _novel(db: Session, user_id: str = "user-material-123", title: str = "Test Novel", **kw) -> Novel:
    novel = Novel(user_id=user_id, title=title, author=kw.pop("author", "Test Author"), **kw)
    db.add(novel)
    db.commit()
    db.refresh(novel)
    return novel


def _chapter(db: Session, novel_id: int, num: int = 1, **kw) -> Chapter:
    ch = Chapter(
        novel_id=novel_id,
        chapter_number=num,
        title=kw.pop("title", f"Chapter {num}"),
        original_content=kw.pop("original_content", f"Content for chapter {num}"),
        **kw,
    )
    db.add(ch)
    db.commit()
    db.refresh(ch)
    return ch


@pytest.mark.unit
def test_novels_service_crud_hash_synopsis_and_chapter_ids(db_session: Session):
    svc = NovelsService()
    novel = _novel(db_session, synopsis="Initial")
    assert svc.get_by_id(db_session, novel.id).title == "Test Novel"
    assert svc.get_by_id(db_session, 99999) is None

    hashed = _novel(db_session, title="Hashed Novel", source_meta=json.dumps({"md5_checksum": "abc123", "file_size": 1024}))
    other = _novel(db_session, user_id="other-user", title="Other", source_meta=json.dumps({"md5_checksum": "user123hash"}))
    assert svc.get_by_content_hash(db_session, "abc123", "user-material-123").id == hashed.id
    assert svc.get_by_content_hash(db_session, "nonexistent") is None
    assert svc.get_by_content_hash(db_session, "user123hash", "user-material-123") is None
    assert svc.get_by_content_hash(db_session, "user123hash").id == other.id

    basic = svc.create_novel(db_session, {"user_id": "user-material-123", "title": "New Novel", "author": "New Author"})
    assert basic.id is not None and basic.title == "New Novel" and basic.created_at is not None

    with_meta = svc.create_novel(
        db_session,
        {"user_id": "user-material-123", "title": "Meta", "source_meta": {"file_path": "/p.txt", "file_size": 2048, "md5_checksum": "def456"}},
    )
    assert isinstance(with_meta.source_meta, str) and json.loads(with_meta.source_meta)["md5_checksum"] == "def456"

    svc.update_synopsis(db_session, novel.id, "Updated synopsis")
    db_session.refresh(novel)
    assert novel.synopsis == "Updated synopsis"
    with pytest.raises(ValueError, match="小说不存在"):
        svc.update_synopsis(db_session, 99999, "New synopsis")

    assert svc.list_chapter_ids(db_session, novel.id) == []
    for i in range(1, 4):
        _chapter(db_session, novel.id, i)
    ids = svc.list_chapter_ids(db_session, novel.id)
    assert len(ids) == 3 and all(isinstance(cid, int) for cid in ids)


@pytest.mark.unit
def test_chapters_service_crud_ordering_filter_core_fields_and_summary(db_session: Session):
    svc = ChaptersService()
    novel = _novel(db_session)
    ch1 = _chapter(db_session, novel.id, 1, summary="Summary 1")
    _chapter(db_session, novel.id, 2, summary="Summary 2")
    ch3 = _chapter(db_session, novel.id, 3, summary=None)

    assert svc.get_by_id(db_session, ch1.id).title == "Chapter 1"
    assert svc.get_by_id(db_session, 99999) is None

    ordered = svc.list_by_novel_ordered(db_session, novel.id)
    assert [c.chapter_number for c in ordered] == [1, 2, 3]
    filtered = svc.list_by_novel_ordered(db_session, novel.id, chapter_ids=[ch1.id, ch3.id])
    assert [c.id for c in filtered] == [ch1.id, ch3.id]

    # include_content=False defers Chapter.original_content in SQL without breaking ordering/filtering.
    from sqlalchemy import event

    db_session.expire_all()
    sql_log: list[str] = []
    engine = db_session.get_bind()

    def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        sql_log.append(statement)

    event.listen(engine, "before_cursor_execute", _capture)
    try:
        deferred = svc.list_by_novel_ordered(db_session, novel.id, include_content=False)
        assert [c.chapter_number for c in deferred] == [1, 2, 3]
        assert [c.summary for c in deferred] == ["Summary 1", "Summary 2", None]
        assert all("original_content" not in c.__dict__ for c in deferred)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert sql_log and all(
        "original_content" not in stmt.split("FROM", 1)[0].lower()
        for stmt in sql_log
        if stmt.lstrip().upper().startswith("SELECT")
    )

    fields = svc.get_chapter_core_fields(db_session, ch1.id)
    assert fields["title"] == "Chapter 1" and fields["number"] == 1 and "content" in fields
    assert svc.get_chapter_core_fields(db_session, 99999) is None

    svc.save_summary(db_session, ch1.id, "New summary")
    db_session.refresh(ch1)
    assert ch1.summary == "New summary"

    novel2 = _novel(db_session, title="Bulk Novel")
    ids = svc.create_chapters(
        db_session,
        novel2,
        [{"chapter_number": 1, "title": "First", "content": "C1"}, {"chapter_number": 2, "title": "Second", "content": "C2"}],
    )
    assert len(ids) == 2 and all(isinstance(cid, int) for cid in ids)


@pytest.mark.unit
def test_characters_plots_and_stats_with_novel_isolation(db_session: Session):
    char_svc, plot_svc, stats_svc = CharactersService(), PlotsService(), StatsService()
    novel1 = _novel(db_session, user_id="user-1", title="Novel 1")
    novel2 = _novel(db_session, user_id="user-2", title="Novel 2")
    assert novel1.user_id != novel2.user_id
    assert char_svc.list_by_novel(db_session, novel2.id) == []

    for n, desc in ((novel1, "C1"), (novel2, "C2")):
        db_session.add(Character(novel_id=n.id, name="张三", aliases=json.dumps(["小张"]), description=desc, archetype="protagonist"))
    db_session.commit()
    c1, c2 = char_svc.list_by_novel(db_session, novel1.id), char_svc.list_by_novel(db_session, novel2.id)
    assert len(c1) == 1 and len(c2) == 1 and c1[0].name == "张三" and c1[0].novel_id != c2[0].novel_id

    ch1 = _chapter(db_session, novel1.id, 1, summary="S1")
    _chapter(db_session, novel1.id, 2, summary="S2")
    _chapter(db_session, novel1.id, 3, summary=None)
    assert stats_svc.count_stage1(db_session, novel1.id)["summaries_count"] == 2

    count = plot_svc.bulk_insert(
        db_session,
        novel1.id,
        [
            {"chapter_id": ch1.id, "index": 0, "type": "CONFLICT", "description": "First plot"},
            {"chapter_id": ch1.id, "index": 1, "type": "DIALOGUE", "description": "Dialogue", "characters": ["张三", "李四"]},
        ],
    )
    assert count == 2
    assert len(plot_svc.list_by_novel(db_session, novel1.id)) == 2
    assert len(plot_svc.list_by_chapter_ids(db_session, [ch1.id])) == 2
    assert plot_svc.list_by_chapter_ids(db_session, []) == []


@pytest.mark.unit
def test_ingestion_jobs_lifecycle_progress_and_stale_reconciliation(db_session: Session):
    svc = IngestionJobsService()
    novel = _novel(db_session)

    job1 = svc.create_job(db_session, novel_id=novel.id, total_chapters=20, source_path="/p/novel.txt")
    assert (job1.status, job1.total_chapters, job1.processed_chapters) == ("pending", 20, 0)
    job2 = svc.create_job(db_session, novel_id=novel.id, total_chapters=10, correlation_id="corr-123")
    assert job2.correlation_id == "corr-123"
    assert svc.get_latest_by_novel(db_session, novel.id).id == job2.id

    svc.update_processed(db_session, job2.id, processed_chapters=5)
    db_session.refresh(job2)
    assert job2.processed_chapters == 5 and job2.progress_percentage == 50.0

    svc.update_processed(db_session, job2.id, processed_chapters=10, status="completed")
    db_session.refresh(job2)
    assert (job2.processed_chapters, job2.status) == (10, "completed")

    svc.update_processed(db_session, job1.id, processed_chapters=3, status="completed_with_errors")
    db_session.refresh(job1)
    assert job1.status == "completed_with_errors" and job1.completed_at is not None

    zero_job = IngestionJob(novel_id=novel.id, source_path="/p", status="pending", total_chapters=0, processed_chapters=0)
    db_session.add(zero_job)
    db_session.commit()
    assert zero_job.progress_percentage == 0.0
    zero_job.update_stage_progress("stage0", "completed", chapters=10)
    db_session.commit()
    stage0 = json.loads(zero_job.stage_progress)["stage0"]
    assert (stage0["status"], stage0["chapters"]) == ("completed", 10)

    for status, hours, expected_err in (
        ("pending", 1, "ERR_MATERIAL_DISPATCH_TIMEOUT"),
        ("processing", 5, "ERR_MATERIAL_PROCESSING_TIMEOUT"),
    ):
        stale = datetime.utcnow() - timedelta(hours=hours)
        j = IngestionJob(
            novel_id=novel.id,
            source_path="/p",
            status=status,
            total_chapters=10,
            correlation_id=None,
            created_at=stale,
            updated_at=stale,
        )
        db_session.add(j)
        db_session.commit()
        svc.reconcile_stale_job(db_session, j)
        db_session.refresh(j)
        assert (j.status, j.error_message) == ("failed", expected_err)


@pytest.mark.unit
def test_checkpoints_get_upsert_merge_and_retry_helpers(db_session: Session):
    svc = CheckpointService()
    novel = _novel(db_session)
    assert svc.get(db_session, novel.id, "stage0") is None

    cp = svc.upsert(db_session, novel_id=novel.id, stage="stage0", data={"chapters": 10}, status="processing")
    assert cp.id is not None and (cp.stage, cp.stage_status) == ("stage0", "processing")
    assert svc.get(db_session, novel.id, "stage0").id == cp.id

    cp = svc.upsert(db_session, novel_id=novel.id, stage="stage0", data={"processed": 5}, status="completed")
    assert json.loads(cp.checkpoint_data) == {"chapters": 10, "processed": 5}
    assert cp.stage_status == "completed"

    cp = svc.upsert(db_session, novel_id=novel.id, stage="stage0", data={}, error="Something went wrong")
    assert (cp.stage_status, cp.error_message) == ("failed", "Something went wrong")

    svc.upsert(db_session, novel_id=novel.id, stage="stage1", data={}, status="processing")
    assert svc.get_latest(db_session, novel.id) is not None

    helper_cp = ProcessCheckpoint(novel_id=novel.id, stage="stage2", stage_status="processing", retry_count=0)
    db_session.add(helper_cp)
    db_session.commit()
    helper_cp.mark_failed("Connection timeout")
    helper_cp.mark_failed("Second timeout")
    db_session.commit()
    assert (helper_cp.stage_status, helper_cp.error_message, helper_cp.retry_count) == ("failed", "Second timeout", 2)
    assert helper_cp.can_retry(max_retries=3) is True and helper_cp.can_retry(max_retries=2) is False
