"""Regression tests for P1-2:
- Skill catalog project-type scope badges, optional deterministic filtering, and 2-step L2->L3 recall guidance.
- Deterministic draft body guards for duplicate leading chapter titles and single-newline blank-line drift.
- Prompt craft rules for short-story quote default (“”) and long-form formatting obedience.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlmodel import Session

from agent.core.author_facing_text import text_contains_cjk
from agent.core.stream_processor import StreamResult
from agent.loop.prompts import LOOP_WORKING_RULES, LOOP_WORKING_RULES_EN
from agent.prompts import GENRE_NORMS, GENRE_NORMS_EN
from agent.prompts.base import OUTPUT_PROTOCOL, OUTPUT_PROTOCOL_EN
from agent.skills.context_injector import SkillContextInjector
from agent.stream_adapter import PendingFileWrite, StreamAdapter, StreamAdapterConfig
from agent.tools.file_ops.crud import (
    FileCRUD,
    normalize_ai_draft_blank_lines,
    strip_duplicate_leading_chapter_title,
)
from models import File, Project, PublicSkill, User, UserAddedSkill, UserSkill
from services.features.activation_event_service import activation_event_service
from services.features.file_version_service import FileVersionService
from utils.text_metrics import count_words

pytestmark = pytest.mark.unit


@pytest.fixture
def owner_project(db_session: Session, monkeypatch):
    user = User(
        username="p12-owner",
        email="p12-owner@example.test",
        hashed_password="unused",
        email_verified=True,
        is_active=True,
    )
    project = Project(name="格式测试", owner_id=user.id, project_type="novel")
    db_session.add(user)
    db_session.flush()
    db_session.add(project)
    db_session.commit()
    db_session.refresh(user)
    db_session.refresh(project)
    monkeypatch.setattr(activation_event_service, "record_ai_write_accepted", lambda *_a, **_kw: None)
    monkeypatch.setattr(activation_event_service, "record_once", lambda *_a, **_kw: None)
    monkeypatch.setattr(FileVersionService, "check_user_version_quota", lambda *_a, **_kw: (True, 0, 10))
    return user, project


@pytest.fixture
def stream_save_to_test_db(monkeypatch):
    import database
    from tests.conftest import TestSessionLocal

    def _get_session():
        session = TestSessionLocal()
        try:
            yield session
        finally:
            session.close()

    monkeypatch.setattr(database, "get_session", _get_session)
    monkeypatch.setattr(database, "create_session", TestSessionLocal)
    monkeypatch.setattr(database, "is_postgres", False)


def _seed_skill_mix(db_session: Session, user_id: str) -> None:
    official_specs = [
        ("短篇写作", "从点子到完稿的短篇方法"),
        ("短剧故事概要生成", "短剧故事概要与核心冲突"),
        ("短剧分集集纲生成", "按集拆分短剧集纲"),
        ("短剧剧本正文生成", "写出可拍的短剧剧本"),
        ("短剧视觉与分镜", "从剧本拆视觉设定、分镜与首尾帧提示词"),
        ("短剧视频提示词", "把分镜或剧本写成视频生成提示词"),
        ("短剧改编分析", "评估小说改编短剧的可行性"),
        ("续写正文", "长篇小说章节续写"),
        ("创建大纲", "规划长篇总纲与分章细纲"),
        ("去AI味", "三层排查真实AI腔"),
    ]
    for idx, (name, desc) in enumerate(official_specs):
        pub = PublicSkill(
            id=f"official-{idx}",
            name=name,
            description=desc,
            instructions=f"INSTRUCTIONS-{idx}",
            source="official",
            status="approved",
        )
        db_session.add(pub)
        db_session.commit()
        db_session.add(
            UserAddedSkill(
                user_id=user_id,
                public_skill_id=pub.id,
                is_active=True,
                added_at=datetime(2026, 1, 1, 0, idx),
            )
        )

    # Custom-renamed official skill should never get official scope tags or be filtered out.
    renamed_pub = PublicSkill(
        id="official-renamed",
        name="短剧剧本正文生成",
        description="原官方短剧技能",
        instructions="RENAMED-INSTRUCTIONS",
        source="official",
        status="approved",
    )
    community_pub = PublicSkill(
        id="community-1",
        name="短剧式快节奏",
        description="社区共享的快节奏写法",
        instructions="COMMUNITY-INSTRUCTIONS",
        source="community",
        status="approved",
    )
    db_session.add_all([renamed_pub, community_pub])
    db_session.commit()
    db_session.add_all(
        [
            UserAddedSkill(
                user_id=user_id,
                public_skill_id=renamed_pub.id,
                custom_name="我的自定义短剧",
                is_active=True,
                added_at=datetime(2026, 1, 1, 1, 0),
            ),
            UserAddedSkill(
                user_id=user_id,
                public_skill_id=community_pub.id,
                is_active=True,
                added_at=datetime(2026, 1, 1, 1, 1),
            ),
            UserSkill(
                user_id=user_id,
                name="短篇私房技",
                description="用户自建短篇技巧",
                instructions="USER-INSTRUCTIONS",
                is_active=True,
                created_at=datetime(2026, 1, 1, 0, 0),
            ),
        ]
    )
    db_session.commit()


# ---------------------------------------------------------------------------
# 1. Skill catalog scope badges, deterministic project_type filtering & L3 recall
# ---------------------------------------------------------------------------


def test_catalog_annotates_official_project_scope_zh_and_en(db_session: Session, owner_project):
    user, _project = owner_project
    _seed_skill_mix(db_session, user.id)
    injector = SkillContextInjector()

    catalog_zh = injector.build_skill_catalog(db_session, user.id, language="zh")
    assert catalog_zh is not None
    assert "- **短篇写作** [仅短篇]:" in catalog_zh
    assert "- **短剧故事概要生成** [仅短剧剧本]:" in catalog_zh
    assert "- **短剧分集集纲生成** [仅短剧剧本]:" in catalog_zh
    assert "- **短剧剧本正文生成** [仅短剧剧本]:" in catalog_zh
    assert "- **短剧视觉与分镜** [仅短剧剧本]:" in catalog_zh
    assert "- **短剧视频提示词** [仅短剧剧本]:" in catalog_zh
    assert "- **短剧改编分析** [短剧改编]:" in catalog_zh
    assert "- **续写正文** [长篇正文]:" in catalog_zh
    assert "- **创建大纲** [长篇大纲]:" in catalog_zh
    # General official, user, community, and custom-renamed skills stay unbadged.
    assert "- **去AI味**:" in catalog_zh
    assert "- **短篇私房技**:" in catalog_zh
    assert "- **短剧式快节奏**:" in catalog_zh
    assert "- **我的自定义短剧**:" in catalog_zh
    # 2-step L2 -> L3 recall & anti-skip guidance.
    assert "禁止跳过 `load_skill` 直接猜路径调 `read_skill_resource`" in catalog_zh
    assert "references/题材-*.md" in catalog_zh
    assert "不要只停在 `load_skill`" in catalog_zh
    assert "短篇不是短剧" in catalog_zh

    catalog_en = injector.build_skill_catalog(db_session, user.id, language="en")
    assert catalog_en is not None
    assert "- **Write a Short Story** [Short Story only]:" in catalog_en
    assert "- **Short-Drama Synopsis** [Screenplay only]:" in catalog_en
    assert "- **Short-Drama Episode Outlines** [Screenplay only]:" in catalog_en
    assert "- **Write Short-Drama Episodes** [Screenplay only]:" in catalog_en
    assert "- **Short-Drama Visuals & Storyboard** [Screenplay only]:" in catalog_en
    assert "- **Short-Drama Video Prompts** [Screenplay only]:" in catalog_en
    assert "- **Short-Drama Adaptation Analysis** [Short-Drama Adaptation]:" in catalog_en
    assert "- **Continue the Draft** [Novel Draft]:" in catalog_en
    assert "- **Create an Outline** [Novel Outline]:" in catalog_en
    assert "- **Remove AI Tone**:" in catalog_en
    assert "Never skip `load_skill` to guess `read_skill_resource` paths" in catalog_en
    assert "do not stop after `load_skill`" in catalog_en
    # English header and official lines contain no leaked Chinese.
    header_end = catalog_en.index("- **")
    assert not text_contains_cjk(catalog_en[:header_end])
    for line in catalog_en.splitlines():
        if any(
            name in line
            for name in (
                "Write a Short Story",
                "Short-Drama Synopsis",
                "Continue the Draft",
                "Create an Outline",
                "Remove AI Tone",
            )
        ):
            assert not text_contains_cjk(line)


def _catalog_names(catalog: str) -> list[str]:
    return [
        line.strip()[4:].split("**", 1)[0]
        for line in catalog.splitlines()
        if line.strip().startswith("- **")
    ]


def test_catalog_project_type_filtering_is_deterministic_and_preserves_custom_skills(
    db_session: Session, owner_project
):
    user, _project = owner_project
    _seed_skill_mix(db_session, user.id)
    injector = SkillContextInjector()

    short_catalog = injector.build_skill_catalog(db_session, user.id, language="zh", project_type="short")
    short_catalog_repeat = injector.build_skill_catalog(db_session, user.id, language="zh", project_type="short")
    assert short_catalog is not None
    assert short_catalog == short_catalog_repeat  # deterministic for KV prefix cache
    short_names = _catalog_names(short_catalog)
    assert "短篇写作" in short_names
    assert "短剧改编分析" in short_names
    assert "去AI味" in short_names
    assert "短篇私房技" in short_names
    assert "短剧式快节奏" in short_names
    assert "我的自定义短剧" in short_names
    for screenplay_only in (
        "短剧故事概要生成",
        "短剧分集集纲生成",
        "短剧剧本正文生成",
        "短剧视觉与分镜",
        "短剧视频提示词",
    ):
        assert screenplay_only not in short_names

    screenplay_catalog = injector.build_skill_catalog(db_session, user.id, language="zh", project_type="screenplay")
    assert screenplay_catalog is not None
    screenplay_names = _catalog_names(screenplay_catalog)
    assert "短篇写作" not in screenplay_names
    assert "短剧故事概要生成" in screenplay_names
    assert "短剧视觉与分镜" in screenplay_names
    assert "短剧视频提示词" in screenplay_names
    assert "短篇私房技" in screenplay_names

    novel_catalog = injector.build_skill_catalog(db_session, user.id, language="zh", project_type="novel")
    assert novel_catalog is not None
    novel_names = _catalog_names(novel_catalog)
    assert "续写正文" in novel_names
    assert "创建大纲" in novel_names
    assert "短剧改编分析" in novel_names
    assert "短篇写作" not in novel_names
    assert "短剧故事概要生成" not in novel_names
    assert "短剧视觉与分镜" not in novel_names
    assert "短剧视频提示词" not in novel_names


def test_catalog_returns_none_when_only_other_type_official_skill_is_enabled(
    db_session: Session, owner_project
):
    user, _project = owner_project
    pub = PublicSkill(
        id="only-screenplay",
        name="短剧故事概要生成",
        description="短剧大纲",
        instructions="body",
        source="official",
        status="approved",
    )
    db_session.add(pub)
    db_session.commit()
    db_session.add(UserAddedSkill(user_id=user.id, public_skill_id=pub.id, is_active=True))
    db_session.commit()

    assert SkillContextInjector().build_skill_catalog(db_session, user.id, project_type="short") is None
    assert SkillContextInjector().build_skill_catalog(db_session, user.id, project_type="screenplay") is not None


@pytest.mark.usefixtures("writing_prompt_configs")
def test_service_prepare_loop_turn_filters_skill_catalog_by_project_type(
    db_session: Session, owner_project
):
    from agent.service import AgentService

    user, _novel_project = owner_project
    _seed_skill_mix(db_session, user.id)

    short_project = Project(name="短故事测试", owner_id=user.id, project_type="short")
    screenplay_project = Project(name="短剧测试", owner_id=user.id, project_type="screenplay")
    db_session.add_all([short_project, screenplay_project])
    db_session.commit()
    db_session.refresh(short_project)
    db_session.refresh(screenplay_project)

    service = AgentService()
    _, _, _, short_prompt = service._prepare_loop_turn(
        db_session,
        project_id=short_project.id,
        user_id=user.id,
        chat_session_id=None,
        selected_skill_ids=None,
        message="写一个短篇开篇",
        metadata=None,
        language="zh",
    )
    short_listed = _catalog_names(short_prompt)
    assert "短篇写作" in short_listed
    assert "短剧改编分析" in short_listed
    assert "短篇私房技" in short_listed
    for screenplay_only in (
        "短剧故事概要生成",
        "短剧分集集纲生成",
        "短剧剧本正文生成",
        "短剧视觉与分镜",
        "短剧视频提示词",
    ):
        assert screenplay_only not in short_listed

    _, _, _, screenplay_prompt = service._prepare_loop_turn(
        db_session,
        project_id=screenplay_project.id,
        user_id=user.id,
        chat_session_id=None,
        selected_skill_ids=None,
        message="写第一集剧本",
        metadata=None,
        language="zh",
    )
    screenplay_listed = _catalog_names(screenplay_prompt)
    assert "短篇写作" not in screenplay_listed
    assert "短剧故事概要生成" in screenplay_listed
    assert "短剧剧本正文生成" in screenplay_listed
    assert "短剧视觉与分镜" in screenplay_listed
    assert "短剧视频提示词" in screenplay_listed


# ---------------------------------------------------------------------------
# 2. Duplicate leading chapter title stripping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "raw", "expected"),
    [
        pytest.param(
            "第一章 重生归来",
            "第一章 重生归来\n\n　　林晚睁开眼。\n　　雨还在下。",
            "　　林晚睁开眼。\n　　雨还在下。",
            id="exact-chinese-title-with-blank-line",
        ),
        pytest.param(
            "第1章 重生归来",
            "第一章：重生归来\n　　林晚睁开眼。",
            "　　林晚睁开眼。",
            id="arabic-vs-chinese-numeral-and-colon",
        ),
        pytest.param(
            "第1章 重生归来",
            "\n# 第1章 重生归来\n\n林晚睁开眼。\n",
            "林晚睁开眼。\n",
            id="markdown-heading-wrapper-with-leading-blank-line",
        ),
        pytest.param(
            "第1章 重生归来",
            "**第1章 重生归来**\n林晚睁开眼。",
            "林晚睁开眼。",
            id="bold-wrapper",
        ),
        pytest.param(
            "第1章 重生归来",
            "　　《第一章 重生归来》\n\n林晚睁开眼。",
            "林晚睁开眼。",
            id="indented-book-bracket-wrapper",
        ),
        pytest.param(
            "第1章 重生归来",
            "第一章\n\n林晚睁开眼。",
            "林晚睁开眼。",
            id="bare-matching-chapter-number",
        ),
        pytest.param(
            "第1章",
            "第一章 重生归来\n\n林晚睁开眼。",
            "林晚睁开眼。",
            id="bare-file-title-with-subtitled-heading",
        ),
        pytest.param(
            "第1章 旧标题",
            "第1章 新标题\n林晚睁开眼。",
            "林晚睁开眼。",
            id="same-chapter-number-rephrased-short-subtitle",
        ),
        pytest.param(
            "重生踹渣男 - 第3章 退婚",
            "第三章 退婚\n\n她把婚书甩在桌上。",
            "她把婚书甩在桌上。",
            id="imported-book-prefixed-title",
        ),
        pytest.param(
            "雪夜",
            "雪夜\n\n她推开了门。",
            "她推开了门。",
            id="short-story-exact-title",
        ),
        pytest.param(
            "Chapter 1: The Rain",
            "Chapter 1 The Rain\n\nShe stood at the door.",
            "She stood at the door.",
            id="english-chapter-title",
        ),
    ],
)
def test_strip_duplicate_leading_chapter_title_positive_and_idempotent(title, raw, expected):
    cleaned = strip_duplicate_leading_chapter_title(raw, title, "draft")
    assert cleaned == expected
    assert strip_duplicate_leading_chapter_title(cleaned, title, "draft") == cleaned


@pytest.mark.parametrize(
    ("title", "file_type", "raw"),
    [
        pytest.param(
            "第1章 雨夜",
            "draft",
            "第一章的时候，他还没有重生。\n第二段正文。",
            id="prose-starting-with-chapter-phrase",
        ),
        pytest.param(
            "第1章 雨夜",
            "draft",
            "第一章：他冷笑一声，摔门而出。\n第二段正文。",
            id="prose-sentence-after-colon",
        ),
        pytest.param(
            "第1章 雨夜",
            "draft",
            "第二章 渡口\n林晚睁开眼。",
            id="different-chapter-number",
        ),
        pytest.param(
            "第1章 雨夜",
            "draft",
            "第一章 雨夜",
            id="single-line-only-never-empties-file",
        ),
        pytest.param(
            "第1章 雨夜",
            "outline",
            "第一章 雨夜\n\n细纲条目一。",
            id="non-draft-outline-untouched",
        ),
        pytest.param(
            "第1集 退婚",
            "script",
            "第1集 退婚\n1-1 客厅 日 内",
            id="non-draft-script-untouched",
        ),
        pytest.param(
            "啊",
            "draft",
            "啊\n第二段正文。",
            id="single-char-title-not-stripped",
        ),
    ],
)
def test_strip_duplicate_leading_chapter_title_preserves_safe_cases(title, file_type, raw):
    assert strip_duplicate_leading_chapter_title(raw, title, file_type) == raw


# ---------------------------------------------------------------------------
# 3. Single-newline blank-line drift guard
# ---------------------------------------------------------------------------

SINGLE_NEWLINE_REF = "　　第一段原文。\n　　第二段原文。\n　　第三段原文。\n　　第四段原文。"
DOUBLE_SPACED_REF = "　　第一段原文。\n\n　　第二段原文。\n\n　　第三段原文。\n\n　　第四段原文。"


def test_normalize_ai_draft_blank_lines_collapses_uniform_drift_against_single_newline_reference():
    drifted = "　　新一段。\n\n　　新二段。\n\n　　新三段。\n\n　　新四段。\n"
    fixed = normalize_ai_draft_blank_lines(drifted, "draft", reference=SINGLE_NEWLINE_REF)
    assert fixed == "　　新一段。\n　　新二段。\n　　新三段。\n　　新四段。\n"
    assert count_words(fixed) == count_words(drifted)
    assert normalize_ai_draft_blank_lines(fixed, "draft", reference=SINGLE_NEWLINE_REF) == fixed

    # CRLF line endings stay CRLF.
    drifted_crlf = "　　新一段。\r\n\r\n　　新二段。\r\n\r\n　　新三段。\r\n\r\n　　新四段。\r\n"
    fixed_crlf = normalize_ai_draft_blank_lines(drifted_crlf, "draft", reference=SINGLE_NEWLINE_REF)
    assert fixed_crlf == "　　新一段。\r\n　　新二段。\r\n　　新三段。\r\n　　新四段。\r\n"


def test_normalize_ai_draft_blank_lines_preserves_scene_breaks_and_non_matching_styles():
    # Sparse scene break (1 blank line out of 5 gaps = 20% < 80%) is preserved.
    with_scene_break = "　　一。\n　　二。\n　　三。\n\n　　四。\n　　五。\n　　六。"
    assert normalize_ai_draft_blank_lines(with_scene_break, "draft", reference=SINGLE_NEWLINE_REF) == with_scene_break

    # Double-spaced project stays double-spaced.
    drifted = "　　新一段。\n\n　　新二段。\n\n　　新三段。\n\n　　新四段。"
    assert normalize_ai_draft_blank_lines(drifted, "draft", reference=DOUBLE_SPACED_REF) == drifted
    # Brand-new project with no reference stays untouched.
    assert normalize_ai_draft_blank_lines(drifted, "draft", reference="") == drifted
    # Non-draft files stay untouched.
    assert normalize_ai_draft_blank_lines(drifted, "outline", reference=SINGLE_NEWLINE_REF) == drifted
    assert normalize_ai_draft_blank_lines(drifted, "script", reference=SINGLE_NEWLINE_REF) == drifted
    # English manuscripts stay untouched.
    en_ref = "First.\nSecond.\nThird.\nFourth."
    en_body = "One.\n\nTwo.\n\nThree.\n\nFour."
    assert normalize_ai_draft_blank_lines(en_body, "draft", reference=en_ref) == en_body


# ---------------------------------------------------------------------------
# 4. StreamAdapter + FileCRUD end-to-end integration (new chapter & replace)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_new_chapter_strips_duplicate_title_and_blank_lines_with_exact_word_count(
    db_session: Session, owner_project, stream_save_to_test_db
):
    user, project = owner_project
    ch1 = File(
        project_id=project.id,
        title="第一章 重生归来",
        content=SINGLE_NEWLINE_REF,
        file_type="draft",
        order=1,
    )
    ch2 = File(
        project_id=project.id,
        title="第二章 渡口",
        content="",
        file_type="draft",
        order=2,
    )
    db_session.add_all([ch1, ch2])
    db_session.commit()
    db_session.refresh(ch2)

    adapter = StreamAdapter(
        StreamAdapterConfig(project_id=project.id, user_id=user.id, process_file_markers=True)
    )
    pending = PendingFileWrite(
        file_id=ch2.id,
        file_type="draft",
        title=ch2.title,
        baseline_updated_at=ch2.updated_at.isoformat(),
    )
    streamed_body = (
        "第二章 渡口\n\n"
        '林晚说："别拦我。"\n\n'
        "　　渡口风大。\n\n"
        "　　船已经靠岸。\n\n"
        "　　她一步迈了上去。\n"
    )
    saved = await adapter._save_new_body(
        StreamResult(file_id=ch2.id, final_content=streamed_body, auto_completed=False),
        pending,
    )

    assert saved is True
    db_session.expire_all()
    persisted = db_session.get(File, ch2.id).content
    expected = (
        "　　林晚说：“别拦我。”\n"
        "　　渡口风大。\n"
        "　　船已经靠岸。\n"
        "　　她一步迈了上去。\n"
    )
    assert persisted == expected
    assert adapter._saved_file_word_counts[ch2.id] == count_words(expected)


@pytest.mark.asyncio
async def test_stream_chapter_replace_strips_duplicate_title_and_blank_lines_and_keeps_undo(
    db_session: Session, owner_project, stream_save_to_test_db
):
    user, project = owner_project
    ch1 = File(
        project_id=project.id,
        title="第一章 重生归来",
        content=SINGLE_NEWLINE_REF,
        file_type="draft",
        order=1,
    )
    db_session.add(ch1)
    db_session.commit()
    db_session.refresh(ch1)

    adapter = StreamAdapter(
        StreamAdapterConfig(project_id=project.id, user_id=user.id, process_file_markers=True)
    )
    pending = PendingFileWrite(
        file_id=ch1.id,
        file_type="draft",
        title=ch1.title,
        original_content_length=len(SINGLE_NEWLINE_REF),
        baseline_updated_at=ch1.updated_at.isoformat(),
        replace_tool_use_id="call-replace-1",
        replace_card={"id": ch1.id, "chapter": 1, "action": "replaced", "file_type": "draft", "title": ch1.title},
    )
    rewritten_body = (
        "第一章 重生归来\n\n"
        '林晚睁开眼："这一世绝不回头。"\n\n'
        "　　窗外细雨绵绵。\n\n"
        "　　她推开房门。\n\n"
        "　　楼下已经吵成一团。\n"
    )
    events = [
        ev
        async for ev in adapter._complete_chapter_replace(
            StreamResult(file_id=ch1.id, final_content=rewritten_body, auto_completed=False),
            pending,
        )
    ]

    db_session.expire_all()
    persisted = db_session.get(File, ch1.id).content
    expected = (
        "　　林晚睁开眼：“这一世绝不回头。”\n"
        "　　窗外细雨绵绵。\n"
        "　　她推开房门。\n"
        "　　楼下已经吵成一团。\n"
    )
    assert persisted == expected
    tool_results = [ev for ev in events if getattr(ev.type, "value", ev.type) == "tool_result"]
    assert len(tool_results) == 1
    card = tool_results[0].data["data"]
    assert card["body_saved"] is True
    assert card["new_word_count"] == count_words(expected)
    assert isinstance(card.get("undo"), dict)
    edit_ends = [ev for ev in events if getattr(ev.type, "value", ev.type) == "file_edit_end"]
    assert len(edit_ends) == 1
    assert edit_ends[0].data["content_changed"] is True
    assert edit_ends[0].data["new_content"] is None
    assert edit_ends[0].data["original_content"] is None
    assert edit_ends[0].data["new_length"] == len(expected)


def test_crud_without_normalize_quotes_keeps_body_verbatim(db_session: Session, owner_project):
    user, project = owner_project
    crud = FileCRUD(db_session, user_id=user.id)
    crud.create_file(project_id=project.id, title="第一章", file_type="draft", content=SINGLE_NEWLINE_REF, order=1)

    raw = "第二章 渡口\n\n第一段。\n\n第二段。\n\n第三段。\n\n第四段。"
    created = crud.create_file(
        project_id=project.id,
        title="第二章 渡口",
        file_type="draft",
        content=raw,
        order=2,
        normalize_quotes=False,
    )
    assert created["content"] == raw


# ---------------------------------------------------------------------------
# 5. Static prompt craft coverage
# ---------------------------------------------------------------------------


def test_prompts_reinforce_short_story_quotes_and_no_blank_line_obedience():
    assert "短篇写作" in GENRE_NORMS["short"]
    assert "短剧*" in GENRE_NORMS["short"]
    assert "“”" in GENRE_NORMS["short"]
    assert "Write a Short Story" in GENRE_NORMS_EN["short"]
    assert "Short-Drama" in GENRE_NORMS_EN["short"]
    assert "严禁擅自用 `「」`" in LOOP_WORKING_RULES
    assert "正文首行不重复章标题" in LOOP_WORKING_RULES
    assert "never repeat the chapter title on line 1" in LOOP_WORKING_RULES_EN
    assert "绝不要把文件名或「第N章 标题」重复写在正文开头" in OUTPUT_PROTOCOL
    assert "never repeat the file title or chapter number at the top of the body" in OUTPUT_PROTOCOL_EN
