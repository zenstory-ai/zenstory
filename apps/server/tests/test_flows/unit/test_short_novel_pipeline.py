"""Tests for LLM short/long classification, short-story lossless direct flow, and StageExecutor routing."""
from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlmodel import select

from core.error_codes import ErrorCode
from flows.atomic_tasks.parsing import novel_classification_tasks as cls_mod
from flows.pipelines.stages import stage_executor as se_mod
from flows.pipelines.subflows import short_novel_analysis_flow as short_mod
from flows.utils.decorators import prefect as prefect_dec_mod
from flows.utils.helpers.exceptions import LLMAPIError, LLMNonRetryableError, LLMOutputError
from models.material_models import (
    Chapter,
    Character,
    GoldenFinger,
    IngestionJob,
    Novel,
    Plot,
    Story,
    StoryLine,
    WorldView,
)
from tests.test_flows.conftest import FakeMonitor


@pytest.fixture(autouse=True)
def _stub_prefect_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prefect_dec_mod, "get_run_logger", lambda: MagicMock())


def _db_ctx(session):
    @contextmanager
    def _ctx():
        yield session

    return _ctx


class _MemoryCheckpoint:
    def __init__(self) -> None:
        self.stages: dict[str, SimpleNamespace] = {}

    def get_checkpoint(self, stage: str):
        return self.stages.get(stage)

    def mark_stage_completed(self, stage: str, data: dict):
        self.stages[stage] = SimpleNamespace(stage=stage, stage_status="completed", checkpoint_data=dict(data))

    def update_checkpoint(self, stage: str, status: str | None = None, data: dict | None = None, error=None):
        self.stages[stage] = SimpleNamespace(
            stage=stage, stage_status=status or "processing", checkpoint_data=dict(data or {}), error_message=error
        )


def _seed_novel(db_session, *, title: str, chapters: list[tuple[str, str]], source_meta: dict | None = None):
    novel = Novel(
        user_id="test-short-user",
        title=title,
        source_meta=json.dumps(source_meta or {}, ensure_ascii=False),
    )
    db_session.add(novel)
    db_session.flush()
    ch_ids: list[int] = []
    for idx, (ch_title, content) in enumerate(chapters, start=1):
        ch = Chapter(novel_id=novel.id, chapter_number=idx, title=ch_title, original_content=content)
        db_session.add(ch)
        db_session.flush()
        ch_ids.append(ch.id)
    db_session.commit()
    return novel, ch_ids


@pytest.mark.unit
def test_short_direct_routing_boundary():
    assert cls_mod.should_use_short_direct_pipeline("web_short", 8_000) is True
    assert cls_mod.should_use_short_direct_pipeline("web_short", 50_000) is True
    assert cls_mod.should_use_short_direct_pipeline("web_short", 50_001) is False
    assert cls_mod.should_use_short_direct_pipeline("web_long", 8_000) is False
    assert cls_mod.should_use_short_direct_pipeline("web_short", 0) is False


@pytest.mark.unit
def test_classify_novel_format_persists_and_reuses_cache(db_session, monkeypatch):
    novel, _ = _seed_novel(
        db_session,
        title="离婚后前夫悔不当初",
        chapters=[("全文", "结婚七年，我递上离婚协议，他冷笑着签了字。" * 80)],
        source_meta={"chapter_count": 1},
    )
    monkeypatch.setattr(cls_mod, "get_db_session", _db_ctx(db_session))

    calls = {"n": 0}

    def fake_llm(**_kwargs):
        calls["n"] += 1
        return MagicMock(
            content=json.dumps(
                {"novel_type": "web_short", "genre": "都市情感/追妻", "confidence": "high", "reason": "单篇闭环"},
                ensure_ascii=False,
            )
        )

    monkeypatch.setattr(cls_mod, "call_material_llm", fake_llm)
    monkeypatch.setattr(
        cls_mod,
        "get_material_llm_client",
        lambda: MagicMock(extract_json_from_response=lambda resp: json.loads(resp.content)),
    )

    first = cls_mod.classify_novel_format_task.fn(novel_id=novel.id)
    assert first["novel_type"] == "web_short"
    assert first["genre"] == "都市情感/追妻"
    assert first["cached"] is False
    assert calls["n"] == 1

    # Second run reuses cached source_meta without calling LLM again
    second = cls_mod.classify_novel_format_task.fn(novel_id=novel.id)
    assert second["cached"] is True
    assert second["novel_type"] == "web_short"
    assert second["included_chars"] == first["included_chars"]
    assert calls["n"] == 1


@pytest.mark.unit
@pytest.mark.parametrize(("source_total", "mentions_whole_book"), [(4, True), (3, False)])
def test_classification_says_when_a_trial_with_front_matter_covers_part_of_the_book(
    db_session, monkeypatch, source_total, mentions_whole_book
):
    novel, _ = _seed_novel(
        db_session,
        title="雾港旧事",
        chapters=[("序章", "简介" * 60), ("甲", "正文" * 60), ("乙", "正文" * 60), ("丙", "正文" * 60)],
        source_meta={"chapter_count": 3, "source_chapter_count": source_total, "trial_chapter_limit": 3},
    )
    monkeypatch.setattr(cls_mod, "get_db_session", _db_ctx(db_session))
    prompts: list[str] = []

    def fake_llm(**kwargs):
        prompts.append(kwargs["messages"][0]["content"])
        return MagicMock(content=json.dumps({"novel_type": "web_long", "genre": "悬疑", "confidence": "high"}))

    monkeypatch.setattr(cls_mod, "call_material_llm", fake_llm)
    monkeypatch.setattr(
        cls_mod,
        "get_material_llm_client",
        lambda: MagicMock(extract_json_from_response=lambda resp: json.loads(resp.content)),
    )

    cls_mod.classify_novel_format_task.fn(novel_id=novel.id)

    assert ("仅截留前 3 章" in prompts[0]) is mentions_whole_book


@pytest.mark.unit
def test_classify_transient_error_propagates_without_poisoning_cache_and_fatal_stops(db_session, monkeypatch):
    novel, ch_ids = _seed_novel(
        db_session,
        title="短篇错误测试",
        chapters=[("全文", "正文" * 200)],
        source_meta={"chapter_count": 1},
    )
    monkeypatch.setattr(cls_mod, "get_db_session", _db_ctx(db_session))
    monkeypatch.setattr(
        cls_mod,
        "call_material_llm",
        lambda **_k: (_ for _ in ()).throw(LLMAPIError("temporary timeout")),
    )

    with pytest.raises(LLMAPIError):
        cls_mod.classify_novel_format_task.fn(novel_id=novel.id)

    db_session.expire_all()
    meta = json.loads(db_session.get(Novel, novel.id).source_meta or "{}")
    assert "novel_type" not in meta

    # Fatal trial cost limit must propagate out of StageExecutor.execute_stage1 without fallback
    monkeypatch.setattr(se_mod, "get_run_logger", lambda: MagicMock())
    monkeypatch.setattr(se_mod, "ProgressPublisher", MagicMock())
    fatal_err = LLMNonRetryableError("trial cap", ErrorCode.MATERIAL_TRIAL_COST_LIMIT)
    monkeypatch.setattr(se_mod, "_classify_novel_format", lambda _nid: (_ for _ in ()).throw(fatal_err))

    executor = se_mod.StageExecutor(novel.id, ch_ids, _MemoryCheckpoint(), None)
    with pytest.raises(LLMNonRetryableError) as raised:
        executor.execute_stage1()
    assert raised.value is fatal_err


@pytest.mark.unit
def test_short_direct_flow_persists_narrator_is_idempotent_and_caps_trial_characters(db_session, monkeypatch):
    novel, ch_ids = _seed_novel(
        db_session,
        title="替身醒悟后",
        chapters=[
            ("一、签字", "结婚三年，我亲耳听见他说我只是白月光的替身。" * 30),
            ("二、摊牌", "我把离婚协议推到他面前，收拾好东西离开。" * 30),
        ],
    )
    job = IngestionJob(novel_id=novel.id, source_path="short.txt", status="processing", total_chapters=2)
    db_session.add(job)
    db_session.commit()

    monkeypatch.setattr(short_mod, "get_run_logger", lambda: MagicMock())
    monkeypatch.setattr(short_mod, "get_db_session", _db_ctx(db_session))
    monkeypatch.setattr(short_mod, "create_performance_monitor", lambda _name: FakeMonitor())
    cp = _MemoryCheckpoint()
    monkeypatch.setattr(short_mod, "create_checkpoint_manager", lambda *_a, **_k: cp)

    core_payload = {
        "synopsis": "## 故事核\n替身清醒后反击。\n## 完整梗概\n女主听见真相后离婚独立。",
        "section_summaries": [
            {"chapter_number": "1", "summary": "女主听见男主称其为替身。"},
            {"chapter_number": 2, "summary": "女主递交离婚协议离开。"},
        ],
        "plots": [
            {"chapter_number": 1, "sequence": 1, "plot_type": "REVEAL", "description": "门外听见替身真相", "characters": ["我", "沈昼"]},
            {"chapter_number": 2, "sequence": 2, "plot_type": "TURNING_POINT", "description": "递交离婚协议", "characters": ["我", "沈昼"]},
        ],
    }
    struct_payload = {
        "stories": [
            {
                "title": "真相败露与决裂",
                "story_type": "revenge",
                "chapter_numbers": [1, 2],
                "core_objective": "脱离控制",
                "core_conflict": "情感利用与尊严底线",
                "themes": ["清醒", "反击"],
                "synopsis": "我听见真相后冷静搜集证据并提出离婚。",
            }
        ],
        "storylines": [
            {
                "title": "清醒离场主线",
                "description": "女主识破谎言并抽身。",
                "main_characters": ["我", "沈昼"],
                "themes": ["独立"],
                "story_titles": ["真相败露与决裂"],
            }
        ],
        "characters": [
            {"name": "我", "aliases": [], "archetype": "protagonist", "first_appearance_chapter": 1, "description": "第一人称女主，清醒果决"},
            {"name": "沈昼", "aliases": [], "archetype": "antagonist", "first_appearance_chapter": 1, "description": "傲慢自私"},
            {"name": "林月", "aliases": [], "archetype": "supporting", "first_appearance_chapter": 1, "description": "白月光"},
            {"name": "周明", "aliases": [], "archetype": "supporting", "first_appearance_chapter": 2, "description": "律师"},
            {"name": "陈姨", "aliases": [], "archetype": "minor", "first_appearance_chapter": 1, "description": "管家"},
            {"name": "赵总", "aliases": [], "archetype": "minor", "first_appearance_chapter": 2, "description": "合作方"},
        ],
        "golden_fingers": [],
        "world_view": None,
    }
    monkeypatch.setattr(short_mod, "analyze_short_novel_core_task", lambda **_k: core_payload)
    monkeypatch.setattr(short_mod, "analyze_short_novel_structure_task", lambda **_k: struct_payload)

    # First run + retry run must be idempotent (no duplicate Plot/Story/StoryLine/Character rows)
    first = short_mod.short_novel_analysis_flow.fn(novel_id=novel.id, chapter_ids=ch_ids, job_id=job.id)
    second = short_mod.short_novel_analysis_flow.fn(novel_id=novel.id, chapter_ids=ch_ids, job_id=job.id)
    assert first["stage1_result"]["plots_count"] == 2
    assert second["story_result"]["stories_count"] == 1
    assert second["story_result"]["executed_capabilities"] == ["synopsis", "stories", "storylines"]
    assert second["character_entity_result"]["executed_capabilities"] == ["characters"]
    assert second["relationship_result"]["_executed"] is False

    db_session.expire_all()
    assert len(db_session.exec(select(Plot).where(Plot.chapter_id.in_(ch_ids))).all()) == 2
    stories = db_session.exec(select(Story).where(Story.novel_id == novel.id)).all()
    assert len(stories) == 1 and stories[0].chapter_range == "第1节 - 第2节"
    assert len(db_session.exec(select(StoryLine).where(StoryLine.novel_id == novel.id)).all()) == 1
    char_names = {c.name for c in db_session.exec(select(Character).where(Character.novel_id == novel.id)).all()}
    assert "我" in char_names and len(char_names) == 6
    assert db_session.exec(select(GoldenFinger).where(GoldenFinger.novel_id == novel.id)).all() == []
    assert db_session.exec(select(WorldView).where(WorldView.novel_id == novel.id)).first() is None

    # Free trial caps characters at TRIAL_MAX_CHARACTER_ENTITIES (5)
    trial_novel, trial_ch_ids = _seed_novel(db_session, title="试拆短篇", chapters=[("全文", "正文" * 200)])
    import services.material.ingestion_jobs_service as jobs_svc_mod

    monkeypatch.setattr(jobs_svc_mod, "executing_trial_job", lambda _db, nid: job if nid == trial_novel.id else None)
    short_mod.short_novel_analysis_flow.fn(novel_id=trial_novel.id, chapter_ids=trial_ch_ids)
    assert len(db_session.exec(select(Character).where(Character.novel_id == trial_novel.id)).all()) == 5


@pytest.mark.unit
def test_short_direct_empty_llm_payload_raises_output_error(db_session, monkeypatch):
    novel, ch_ids = _seed_novel(db_session, title="空响应测试", chapters=[("全文", "正文" * 200)])
    monkeypatch.setattr(short_mod, "get_run_logger", lambda: MagicMock())
    monkeypatch.setattr(short_mod, "get_db_session", _db_ctx(db_session))
    monkeypatch.setattr(short_mod, "create_performance_monitor", lambda _name: FakeMonitor())
    monkeypatch.setattr(short_mod, "create_checkpoint_manager", lambda *_a, **_k: _MemoryCheckpoint())
    monkeypatch.setattr(short_mod, "analyze_short_novel_core_task", lambda **_k: {})

    with pytest.raises(LLMOutputError):
        short_mod.short_novel_analysis_flow.fn(novel_id=novel.id, chapter_ids=ch_ids)


@pytest.mark.unit
def test_stage_executor_short_direct_and_stage2_resume_with_relationships_enabled(db_session, monkeypatch):
    novel, ch_ids = _seed_novel(db_session, title="短篇恢复测试", chapters=[("全文", "正文" * 200)])
    job = IngestionJob(novel_id=novel.id, source_path="short.txt", status="processing", total_chapters=1)
    db_session.add(job)
    db_session.commit()

    monkeypatch.setattr(se_mod, "get_run_logger", lambda: MagicMock())
    monkeypatch.setattr(se_mod, "ProgressPublisher", MagicMock())
    monkeypatch.setattr(se_mod, "get_prefect_db_session", _db_ctx(db_session))
    monkeypatch.setattr(se_mod.settings, "ENABLE_RELATIONSHIP_EXTRACTION", True)
    monkeypatch.setattr(
        se_mod,
        "_classify_novel_format",
        lambda _nid: {"novel_type": "web_short", "genre": "悬疑惊悚", "included_chars": 400},
    )

    cp = _MemoryCheckpoint()
    fake_bundle = {
        "stage1_result": {
            "summaries_count": 1, "plots_count": 4, "failed_count": 0, "status": "completed",
            "meta_extraction": {"executed": True, "succeeded": True}, "short_direct": True,
        },
        "story_result": {
            "synopsis_generated": True, "stories_count": 2, "storylines_count": 1,
            "failed_stories": [], "status": "completed",
            "executed_capabilities": ["synopsis", "stories", "storylines"], "_executed": True,
        },
        "character_entity_result": {
            "created_count": 2, "updated_count": 0, "failed_count": 0, "failed_characters": [],
            "status": "completed", "executed_capabilities": ["characters"], "_executed": True,
        },
        "relationship_result": {
            "relationships_count": 0, "status": "skipped",
            "executed_capabilities": [], "_executed": False,
        },
    }

    def _run_short(**_k):
        cp.mark_stage_completed("stage1", fake_bundle["stage1_result"])
        cp.mark_stage_completed("stage2a", fake_bundle["story_result"])
        cp.mark_stage_completed("stage2c", fake_bundle["character_entity_result"])
        return fake_bundle

    monkeypatch.setattr(se_mod, "_run_short_novel_direct_analysis", _run_short)

    # Normal run completes cleanly even with ENABLE_RELATIONSHIP_EXTRACTION=True
    executor = se_mod.StageExecutor(novel.id, ch_ids, cp, None, job_id=job.id)
    stage1 = executor.execute_stage1()
    final = executor.execute_stage2(stage1_result=stage1, flow_start=0.0)
    assert final["status"] == "completed"
    assert cp.get_checkpoint("stage2").stage_status == "completed"
    assert cp.get_checkpoint("stage2").checkpoint_data["characters_built"] is True
    assert cp.get_checkpoint("stage2b") is None

    db_session.refresh(job)
    progress = json.loads(job.stage_progress or "{}")
    assert progress["enabled_stages"]["stories"] is True
    assert progress["enabled_stages"]["plots"] is True
    assert progress["enabled_stages"]["storylines"] is True

    # Crash-resume at execute_stage2(None) (new executor, _short_stage2_bundle is None)
    resumed = se_mod.StageExecutor(novel.id, ch_ids, cp, None, job_id=job.id)
    monkeypatch.setattr(
        se_mod,
        "_task_run_story_aggregate",
        MagicMock(submit=MagicMock(side_effect=AssertionError("must not run long story flow on short resume"))),
    )
    monkeypatch.setattr(
        se_mod,
        "_task_run_character_entity_build",
        MagicMock(submit=MagicMock(side_effect=AssertionError("must not run long character flow on short resume"))),
    )
    resumed_final = resumed.execute_stage2(stage1_result=None, flow_start=0.0)
    assert resumed_final["status"] == "completed"
