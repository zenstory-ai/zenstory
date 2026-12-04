"""Regression tests for proactive non-draft story-bible maintenance (outline / character / lore).

Covers:
1. Prompt rebalancing across ZH & EN (`base.py`, `loop/prompts.py`, `loop/engine.py`,
   `skills/context_injector.py`, `prompts/__init__.py`) without lifting anti-bloat or
   anti-churn guardrails.
2. Cache-safe, TOAST-safe, i18n-friendly empty reference folder visibility inside
   `<project_files>` in `loop/turn_context.py`.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import event as sa_event
from sqlmodel import Session

from agent.core.author_facing_text import text_contains_cjk
from agent.loop import engine
from agent.loop.prompts import LOOP_WORKING_RULES, LOOP_WORKING_RULES_EN
from agent.loop.turn_context import (
    PROJECT_FILES_CLOSE,
    PROJECT_FILES_OPEN,
    PROJECT_FILES_UNCHANGED_MARKER,
    _project_files_block,
    build_loop_turn_context,
)
from agent.prompts import ENGLISH_PROJECT_TYPE_CONFIG
from agent.prompts.base import (
    LOOP_TOOL_USAGE_PROTOCOL,
    LOOP_TOOL_USAGE_PROTOCOL_EN,
    UNIFIED_EXECUTION_PROTOCOL,
    UNIFIED_EXECUTION_PROTOCOL_EN,
    get_default_character_detection,
)
from agent.skills.context_injector import CATALOG_HEADER_LINES, CATALOG_HEADER_LINES_EN
from models import File, Project, User

pytestmark = pytest.mark.unit


def _seed_user_and_project(db_session: Session, *, project_type: str = "novel") -> tuple[User, Project]:
    suffix = uuid4().hex[:8]
    user = User(
        username=f"bible_{suffix}",
        email=f"bible-{suffix}@example.test",
        hashed_password="unused",
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()
    project = Project(name=f"活档案测试_{suffix}", owner_id=user.id, project_type=project_type)
    db_session.add(project)
    db_session.commit()
    db_session.refresh(user)
    db_session.refresh(project)
    return user, project


# =============================================================================
# 1. Prompt rebalancing contracts (ZH & EN)
# =============================================================================


def test_character_detection_prompt_proactively_maintains_major_characters_zh_and_en():
    folder_ids = {"character": "char-folder-1"}

    zh = get_default_character_detection(folder_ids, force_en=False)
    assert "只在作者要求建立资料" not in zh
    assert "写一段正文不自动授权额外文件" not in zh
    assert "主动在角色目录为其建卡" in zh
    assert "实质状态变化" in zh
    assert "只讨论/只审查/作者要求不改文件时不建不改" in zh
    assert "过场龙套" in zh
    assert "parent_id='char-folder-1'" in zh

    en = get_default_character_detection(folder_ids, force_en=True)
    assert "drafting prose does not automatically authorize extra files" not in en
    assert "proactively create a `character` file" in en
    assert "material canon shift" in en
    assert "discussion/review-only turns" in en
    assert "minor one-off extras" in en
    assert "parent_id='char-folder-1'" in en
    assert not text_contains_cjk(en)

    missing_en = get_default_character_detection({}, force_en=True)
    assert "never guess a character folder ID" in missing_en
    assert not text_contains_cjk(missing_en)


def test_execution_and_tool_protocols_separate_bloat_from_living_story_bible():
    # ZH
    assert "分镜表" in UNIFIED_EXECUTION_PROTOCOL
    assert "作品活档案" in UNIFIED_EXECUTION_PROTOCOL
    assert "不要全塞进 `summary`" in LOOP_TOOL_USAGE_PROTOCOL
    assert "一旦包含具体核心规则、世界观体系、主要人物设定或分章规划" in LOOP_TOOL_USAGE_PROTOCOL

    # EN
    assert "shot lists" in UNIFIED_EXECUTION_PROTOCOL_EN
    assert "living story-bible files (`outline`, `character`, `lore`)" in UNIFIED_EXECUTION_PROTOCOL_EN
    assert "rather than cramming them into `summary`" in LOOP_TOOL_USAGE_PROTOCOL_EN
    assert "save and maintain them in `lore` / `character` / `outline` files" in LOOP_TOOL_USAGE_PROTOCOL_EN
    assert not text_contains_cjk(UNIFIED_EXECUTION_PROTOCOL_EN)
    assert not text_contains_cjk(LOOP_TOOL_USAGE_PROTOCOL_EN)


def test_working_rules_restore_proactive_bible_maintenance_and_factual_outline_sync():
    # ZH
    assert "不要为此另建设定文件" not in LOOP_WORKING_RULES
    assert "也不要事后再用 edit_file 打磨大纲" not in LOOP_WORKING_RULES
    assert "主动建在 character/lore/outline 目录并随剧情实质变化同步更新" in LOOP_WORKING_RULES
    assert "不为润色反复打磨大纲；若成稿确立或改写了关键剧情/角色/设定，及时用 edit_file 同步事实" in LOOP_WORKING_RULES
    assert "局部小改或纯讨论时不乱建冗余文件" in LOOP_WORKING_RULES

    # EN
    assert "not a document to archive" not in LOOP_WORKING_RULES_EN
    assert "do not follow up with `edit_file` to polish the outline" not in LOOP_WORKING_RULES_EN
    assert "proactively file major characters, core rules/lore, and plans" in LOOP_WORKING_RULES_EN
    assert "only `edit_file` to sync factual plot/character/lore shifts" in LOOP_WORKING_RULES_EN
    assert "discussion-only turns or tiny wording tweaks" in LOOP_WORKING_RULES_EN
    assert not text_contains_cjk(LOOP_WORKING_RULES_EN)


def test_body_saved_self_check_and_continuation_allow_factual_bible_sync():
    assert "顺手改大纲" not in engine._BODY_SAVED_SELF_CHECK
    assert "反复改正文/大纲" in engine._BODY_SAVED_SELF_CHECK
    assert "按需同步对应大纲/角色/设定文件" in engine._BODY_SAVED_SELF_CHECK
    assert len(engine._BODY_SAVED_SELF_CHECK) < 260

    assert "outline tweaks" not in engine._BODY_SAVED_SELF_CHECK_EN
    assert "polishing on drafts/outlines" in engine._BODY_SAVED_SELF_CHECK_EN
    assert "sync the matching outline/character/lore file as needed" in engine._BODY_SAVED_SELF_CHECK_EN
    assert not text_contains_cjk(engine._BODY_SAVED_SELF_CHECK_EN)

    for tmpl in (
        engine._BODY_SAVED_CONTEXT,
        engine._BODY_SAVED_REPLIED_CONTEXT,
        engine._BODY_RESAVED_CONTEXT,
    ):
        assert "待建/待同步的大纲、角色、设定文件" in tmpl

    for tmpl in (
        engine._BODY_SAVED_CONTEXT_EN,
        engine._BODY_SAVED_REPLIED_CONTEXT_EN,
        engine._BODY_RESAVED_CONTEXT_EN,
    ):
        assert "remaining outline/character/lore files" in tmpl
        assert not text_contains_cjk(tmpl)


def test_skill_catalog_header_and_english_project_configs_surface_character_and_lore():
    zh_header = "\n".join(CATALOG_HEADER_LINES)
    en_header = "\n".join(CATALOG_HEADER_LINES_EN)
    assert "创建角色" in zh_header
    assert "世界观设定" in zh_header
    assert "Create a Character" in en_header
    assert "Build the World" in en_header
    assert not text_contains_cjk(en_header)

    for project_type in ("novel", "short", "screenplay"):
        structure = ENGLISH_PROJECT_TYPE_CONFIG[project_type]["content_structure"]
        assert "character" in structure
        assert "outline" in structure
        assert "Maintain" in structure
        assert not text_contains_cjk(structure)


# =============================================================================
# 2. <project_files> empty reference folder visibility (cache-safe & TOAST-safe)
# =============================================================================


@pytest.mark.parametrize(
    ("project_type", "expected_zh", "expected_en"),
    [
        (
            "novel",
            "（当前尚无文件；空资料目录：outline / character / lore）",
            "(No files yet; empty reference folders: outline / character / lore)",
        ),
        (
            "screenplay",
            "（当前尚无文件；空资料目录：outline / character / lore）",
            "(No files yet; empty reference folders: outline / character / lore)",
        ),
        (
            "short",
            "（当前尚无文件；空资料目录：outline / character）",
            "(No files yet; empty reference folders: outline / character)",
        ),
    ],
)
def test_empty_project_surfaces_empty_reference_folders_by_project_type(
    db_session: Session,
    project_type: str,
    expected_zh: str,
    expected_en: str,
):
    user, project = _seed_user_and_project(db_session, project_type=project_type)

    turn_zh = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={},
        language="zh",
    )
    assert PROJECT_FILES_OPEN in turn_zh.text
    assert expected_zh in turn_zh.text
    if project_type == "short":
        assert "lore" not in turn_zh.text.split(PROJECT_FILES_OPEN, 1)[1].split(PROJECT_FILES_CLOSE, 1)[0]

    turn_en = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={},
        language="en",
    )
    assert PROJECT_FILES_OPEN in turn_en.text
    assert expected_en in turn_en.text
    manifest_en = turn_en.text.split(PROJECT_FILES_OPEN, 1)[1].split(PROJECT_FILES_CLOSE, 1)[0]
    assert not text_contains_cjk(manifest_en)


def test_empty_reference_folders_warm_cache_dedup_and_invalidation(db_session: Session):
    user, project = _seed_user_and_project(db_session, project_type="novel")

    # Turn 1 (empty project): emits empty reference folder notice & hashes it.
    turn1 = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={},
        language="zh",
    )
    assert "空资料目录：outline / character / lore" in turn1.text
    assert turn1.context_fingerprints["project_files_sha256"]

    # Turn 2 (warm, still empty): deduplicates to <project_files unchanged="true"/>.
    turn2 = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={},
        language="zh",
        prior_context_fingerprints=turn1.context_fingerprints,
    )
    assert PROJECT_FILES_UNCHANGED_MARKER in turn2.text
    assert "空资料目录：outline / character / lore" in turn2.full_text

    # Turn 3 (draft + outline added): cache fingerprint changes; only character / lore remain empty.
    db_session.add_all([
        File(project_id=project.id, title="第1章 开端", file_type="draft", content="正文"),
        File(project_id=project.id, title="主线大纲", file_type="outline", content="大纲"),
    ])
    db_session.commit()
    turn3 = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={},
        language="zh",
        prior_context_fingerprints=turn2.context_fingerprints,
    )
    assert PROJECT_FILES_UNCHANGED_MARKER not in turn3.text
    assert "空资料目录：character / lore" in turn3.text

    # Turn 4 (character + lore added): empty-folder footer disappears completely.
    db_session.add_all([
        File(project_id=project.id, title="沈青", file_type="character", content="主角"),
        File(project_id=project.id, title="修行境界", file_type="lore", content="规则"),
    ])
    db_session.commit()
    turn4 = build_loop_turn_context(
        db_session,
        project_id=project.id,
        user_id=user.id,
        metadata={},
        language="zh",
        prior_context_fingerprints=turn3.context_fingerprints,
    )
    assert "空资料目录" not in turn4.text


def test_empty_project_block_skips_deleted_or_missing_project_and_is_toast_safe(db_session: Session):
    assert _project_files_block(db_session, project_id="nonexistent-project-id", force_en=False) == ""

    _user, project = _seed_user_and_project(db_session, project_type="novel")
    executed_sql: list[str] = []

    def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        executed_sql.append(statement.lower())

    engine_bind = db_session.get_bind()
    sa_event.listen(engine_bind, "before_cursor_execute", _capture)
    try:
        block = _project_files_block(db_session, project_id=project.id, force_en=False)
    finally:
        sa_event.remove(engine_bind, "before_cursor_execute", _capture)

    assert "空资料目录：outline / character / lore" in block
    assert executed_sql
    for sql in executed_sql:
        assert "file.content" not in sql
        assert "length(" not in sql

    project.is_deleted = True
    db_session.add(project)
    db_session.commit()
    assert _project_files_block(db_session, project_id=project.id, force_en=False) == ""
