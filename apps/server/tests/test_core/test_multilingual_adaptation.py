"""Regression tests for 9-locale backend support and foreign-language adaptation fixes."""

import pytest

from agent.core.message_manager import truncate_persisted_thinking
from agent.skills.active_skills import ActiveSkill
from agent.stream_adapter import StreamAdapter
from agent.tools.mcp_tools import _chapter_title, _suggest_auto_current_phase_from_drafts
from api.material_utils import _source_line, _text
from api.materials.preview import _localized_import_hints
from config.official_skill_translations import (
    OFFICIAL_SKILL_EN,
    OFFICIAL_SKILL_TRANSLATIONS_BY_LANG,
    OFFICIAL_SKILL_ZH_TW,
    localized_skill_text,
    official_names_matching,
)
from config.project_templates import _resolve_templates_for_lang
from core.error_codes import ErrorCode, get_error_message
from core.i18n import (
    SUPPORTED_LANGUAGES,
    default_chat_session_title,
    new_chat_session_title,
    resolve_accept_language,
    resolve_user_language,
)
from core.messages import get_message
from models.user_preference import SUPPORTED_UI_LANGUAGES, UserPreference
from services.features.user_preference_service import (
    get_ui_language,
    normalize_ui_language,
    set_ui_language,
)
from services.material.export_service import _chapter_label, enum_label
from services.material.novel_text import split_novel_text
from utils.title_sequence import (
    extract_chapter_like_sequence_number,
    extract_chapter_sequence_in_text,
    extract_sequence_number,
)


@pytest.mark.parametrize("lang", sorted(SUPPORTED_LANGUAGES))
def test_all_9_locales_normalize_and_have_non_chinese_session_titles(lang: str):
    assert "ru" not in SUPPORTED_LANGUAGES
    assert "ru" not in SUPPORTED_UI_LANGUAGES
    assert len(SUPPORTED_LANGUAGES) == 9
    assert set(SUPPORTED_LANGUAGES) == set(SUPPORTED_UI_LANGUAGES)
    assert normalize_ui_language(lang) == lang
    default_title = default_chat_session_title(lang)
    new_title = new_chat_session_title(lang)
    assert default_title
    assert new_title
    if lang not in {"zh", "zh-TW"}:
        assert "默认对话" not in default_title
        assert "新对话" not in new_title


def test_zh_hant_variants_normalize_to_zh_tw():
    for raw in ("zh-TW", "zh_TW", "zh-HK", "zh-MO", "zh-Hant", "zh-Hant-TW"):
        assert normalize_ui_language(raw) == "zh-TW"
    for raw in ("zh", "zh-CN", "zh-SG", "zh-Hans"):
        assert normalize_ui_language(raw) == "zh"


def test_error_messages_and_templates_and_skills_never_leak_simplified_chinese_to_foreign_locales():
    for lang in ("en", "id", "pt", "es", "ja", "ko", "vi"):
        msg = get_error_message(ErrorCode.AUTH_INVALID_CREDENTIALS, lang)
        assert "用户名" not in msg
        api_msg = get_message("auth_login_success", lang)
        assert api_msg and "登录" not in api_msg
        templates = _resolve_templates_for_lang(lang)
        assert templates["novel"]["folders"][0]["title"] != "设定"
        name, summary = localized_skill_text(
            source="official",
            name="创建大纲",
            description="大纲摘要",
            language=lang,
        )
        assert name == OFFICIAL_SKILL_TRANSLATIONS_BY_LANG[lang]["创建大纲"][0]
        assert "创建" not in name
        assert summary == OFFICIAL_SKILL_TRANSLATIONS_BY_LANG[lang]["创建大纲"][1]
        assert summary != "大纲摘要"
        assert "创建大纲" in official_names_matching("outline", language=lang)
        assert "1" in _chapter_label(1, lang)
        assert enum_label("plot_type", "setup", lang) != "铺垫"
        assert _text(lang)["source"] != "参考来源"
        assert "《" not in _source_line("Demo", lang)
        assert _localized_import_hints("characters", lang)[0] != "角色"

    tw_name, tw_summary = localized_skill_text(
        source="official",
        name="创建大纲",
        description="大纲摘要",
        language="zh-TW",
    )
    assert tw_name == OFFICIAL_SKILL_ZH_TW["创建大纲"][0]
    assert tw_summary == OFFICIAL_SKILL_ZH_TW["创建大纲"][1]
    assert "创建大纲" in official_names_matching("建立大綱", language="zh-TW")


def test_active_skill_localized_display_works_for_official_added_skills():
    official = ActiveSkill(
        id="skill-1",
        name="创建大纲",
        description="原始中文摘要",
        instructions="中文指令",
        source="added",
        public_source="official",
        has_custom_name=False,
    )
    assert official.is_official is True
    assert official.localized_display("id")[0] == OFFICIAL_SKILL_TRANSLATIONS_BY_LANG["id"]["创建大纲"][0]
    assert official.localized_display("en")[0] == "Create an Outline"
    assert official.localized_display("zh-TW")[0] == OFFICIAL_SKILL_ZH_TW["创建大纲"][0]
    assert official.localized_display("zh")[0] == "创建大纲"

    custom = ActiveSkill(
        id="skill-2",
        name="创建大纲",
        description="desc",
        instructions="inst",
        source="added",
        public_source="official",
        has_custom_name=True,
    )
    assert custom.localized_display("en")[0] == "创建大纲"


@pytest.mark.parametrize(
    ("title", "expected_num"),
    [
        ("পর্ব ১: সামালু — অচেনা মানুষ", 1),
        ("অধ্যায় ২: নতুন দিন", 2),
        ("الفصل ١: البداية", 1),
        ("第1話 始まりの朝", 1),
        ("제1장 첫날", 1),
        ("1화 프롤로그", 1),
        ("제2회 만남", 2),
        ("巻1 序章", 1),
        ("Bab 3: Hujan", 3),
        ("Bagian 4: Rahasia", 4),
        ("Capítulo 2: El regreso", 2),
        ("Глава 5: Ночь", 5),
        ("Chương 6: Bắt đầu", 6),
        ("Chapitre 7: Le départ", 7),
        ("باب 1: آغاز", 1),
    ],
)
def test_title_sequence_recognizes_multilingual_chapter_and_episode_prefixes(title: str, expected_num: int):
    assert extract_sequence_number(title) == expected_num
    if not title.startswith("巻"):
        assert extract_chapter_like_sequence_number(title) == expected_num


def test_embedded_japanese_episode_sequence_extraction():
    assert extract_chapter_sequence_in_text("第3話まで執筆済み") == 3


def test_chapter_title_avoids_double_prefix_for_bengali_and_uses_language_labels():
    assert _chapter_title("পর্ব ১: সামালু — অচেনা মানুষ", 1, "章") == "পর্ব ১: সামালু — অচেনা মানুষ"
    assert _chapter_title("Hujan di Jakarta", 1, "章", language="id") == "Bab 1: Hujan di Jakarta"
    assert _chapter_title("El tercer año", 2, "章", language="es") == "Capítulo 2: El tercer año"
    assert _chapter_title("始まりの朝", 1, "章", language="ja") == "第1章 始まりの朝"
    assert _chapter_title("始まりの朝", 1, "集", language="ja") == "第1話 始まりの朝"
    assert _chapter_title("첫날", 1, "章", language="ko") == "제1장 첫날"
    assert _chapter_title("الفجر", 1, "章", language="ar") == "الفصل 1: الفجر"
    assert _chapter_title("নতুন সূচনা", 1, "章", language="bn") == "অধ্যায় 1: নতুন সূচনা"


def test_suggest_auto_current_phase_does_not_leak_chinese_for_non_cjk_or_japanese_drafts(db_session):
    from models import File
    from tests._factories import make_project, make_user

    user = make_user(db_session, "phase_i18n_user", email="phase_i18n@example.com")
    novel = make_project(db_session, user.id, name="English Novel", project_type="novel")
    db_session.add(File(project_id=novel.id, title="Chapter 3: Escape", file_type="draft", content="Body text."))
    drama = make_project(db_session, user.id, name="English Drama", project_type="screenplay")
    db_session.add(File(project_id=drama.id, title="Episode 2: Countdown", file_type="script", content="Scene 1."))
    ja_novel = make_project(db_session, user.id, name="日本語小説", project_type="novel")
    db_session.add(File(project_id=ja_novel.id, title="第1章 夜の始まり", file_type="draft", content="本文。"))
    zh_novel = make_project(db_session, user.id, name="中文小说", project_type="novel")
    db_session.add(File(project_id=zh_novel.id, title="第3章 逃离", file_type="draft", content="正文内容。"))
    db_session.commit()

    assert _suggest_auto_current_phase_from_drafts(db_session, novel.id) == "Drafted through Chapter 3"
    assert _suggest_auto_current_phase_from_drafts(db_session, drama.id) == "Drafted through Episode 2"
    assert _suggest_auto_current_phase_from_drafts(db_session, ja_novel.id) == "Drafted through Chapter 1"
    assert _suggest_auto_current_phase_from_drafts(db_session, zh_novel.id) == "已写至第3章"


def test_truncate_persisted_thinking_localizes_marker():
    long_text = "x" * 100
    en_out = truncate_persisted_thinking(long_text, max_chars=60, language="en")
    assert "thinking truncated for storage" in en_out
    assert "思考过程" not in en_out

    tw_out = truncate_persisted_thinking(long_text, max_chars=60, language="zh-TW")
    assert "思考過程過長" in tw_out

    zh_out = truncate_persisted_thinking(long_text, max_chars=60, language="zh")
    assert "思考过程过长" in zh_out


def test_client_safe_skill_payload_preserves_localized_display_name():
    payload = StreamAdapter._client_safe_skill_payload(
        "load_skill",
        {
            "skill_name": "创建大纲",
            "display_name": "Create Outline",
            "source_scope": "official",
            "content": "secret prompt",
        },
    )
    assert payload["skill_name"] == "Create Outline"
    assert payload["display_name"] == "Create Outline"
    assert "content" not in payload


@pytest.mark.parametrize(
    ("h1", "h2"),
    [
        ("পর্ব ১: প্রথম দিন", "পর্ব ২: দ্বিতীয় দিন"),
        ("Episode 1: Dawn", "Episode 2: Dusk"),
        ("Episodio 1: Inicio", "Episodio 2: Vuelta"),
        ("Episódio 1: Começo", "Episódio 2: Retorno"),
        ("Серия 1: Начало", "Серия 2: Тень"),
        ("Tập 1: Khởi đầu", "Tập 2: Bí mật"),
        ("1화 시작", "2화 비밀"),
        ("제1회 만남", "제2회 이별"),
        ("第1場 序幕", "第2場 轉折"),
    ],
)
def test_novel_text_splits_all_ui_advertised_multilingual_headings(h1: str, h2: str):
    body = "This is a long enough body paragraph to stay above the chapter minimum length threshold. " * 4
    chapters = split_novel_text(f"{h1}\n{body}\n\n{h2}\n{body}")
    assert len(chapters) == 2
    assert chapters[0]["chapter_number"] == 1
    assert chapters[1]["chapter_number"] == 2


def test_retired_ru_ui_locale_falls_back_safely_to_english_without_blocking_russian_writing(db_session):
    from models import User
    from services.core.auth_service import hash_password

    assert normalize_ui_language("ru") is None
    assert normalize_ui_language("ru-RU") is None
    assert resolve_accept_language("ru-RU,ru;q=0.9") == "en"

    # Legacy persisted ui_language="ru" must safely fall back to English (never crash or revert to zh).
    user = User(
        username="legacy_ru_user",
        email="legacy_ru_user@example.com",
        hashed_password=hash_password("testpassword123"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.add(UserPreference(user_id=user.id, ui_language="ru"))
    db_session.commit()

    assert get_ui_language(db_session, user.id) == "en"
    assert resolve_user_language(db_session, user.id, None) == "en"
    assert set_ui_language(db_session, user.id, "ru") is None
    # Backfilling with only_if_unset migrates legacy unsupported preference cleanly.
    assert set_ui_language(db_session, user.id, "en", only_if_unset=True) == "en"
    db_session.commit()
    assert db_session.get(UserPreference, user.id).ui_language == "en"

    # Russian manuscript writing and chapter parsing remain fully supported.
    body = "Это достаточно длинный абзац текста на русском языке для проверки корректного разбиения на главы. " * 3
    ru_chapters = split_novel_text(f"Глава 1: Начало\n{body}\n\nГлава 2: Продолжение\n{body}")
    assert len(ru_chapters) == 2
    assert ru_chapters[0]["chapter_number"] == 1
    assert ru_chapters[1]["chapter_number"] == 2


def test_official_skill_translations_en_and_zh_tw_parity_including_all_20_skills():
    assert set(OFFICIAL_SKILL_EN.keys()) == set(OFFICIAL_SKILL_ZH_TW.keys())
    for stored_name in ("场景描写", "代入感强化", "对话生成", "反转设计", "冲突设计"):
        en_name, en_desc = localized_skill_text(
            source="official",
            name=stored_name,
            description="原始简介",
            language="id",
        )
        assert en_name != stored_name
        assert en_desc and en_desc != "原始简介"

        tw_name, tw_desc = localized_skill_text(
            source="official",
            name=stored_name,
            description="原始简介",
            language="zh-TW",
        )
        assert tw_name == OFFICIAL_SKILL_ZH_TW[stored_name][0]
        assert tw_desc == OFFICIAL_SKILL_ZH_TW[stored_name][1]


@pytest.mark.asyncio
async def test_agent_service_passes_language_to_request_context_for_load_skill(db_session, monkeypatch):
    """Regression: AgentService must forward request language to AgentRequestContext so load_skill localizes skill_matched."""
    import json
    from unittest.mock import patch

    from agent.core.workflow_events import StreamEvent, StreamEventType
    from agent.service import AgentService
    from agent.tools.mcp_tools import _load_skill_sync
    from models import Project, PublicSkill, User
    from services.core.auth_service import hash_password

    user = User(
        username="skill_lang_user",
        email="skill_lang_user@example.com",
        hashed_password=hash_password("testpassword123"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    project = Project(name="My Drama", owner_id=user.id, project_type="screenplay")
    db_session.add(project)
    skill = PublicSkill(
        name="短剧剧本正文生成",
        description="把短剧分集集纲写成能拍的剧本正文",
        instructions="写短剧正文时先给钩子。",
        source="official",
        status="approved",
        category="writing",
    )
    db_session.add(skill)
    db_session.commit()

    captured_languages: list[str] = []

    async def fake_loop(writing_state, **_kwargs):
        req_ctx = writing_state["request_context"]
        captured_languages.append(req_ctx.language)
        # Execute real _load_skill_sync against the forwarded request_context!
        req_ctx.session = db_session
        tool_out = _load_skill_sync({"name": "Write Short-Drama Episodes"}, req_ctx)
        yield StreamEvent(
            type=StreamEventType.TOOL_USE,
            data={"id": "call-skill-1", "name": "load_skill", "status": "complete", "input": {"name": "Write Short-Drama Episodes"}},
        )
        yield StreamEvent(
            type=StreamEventType.TOOL_RESULT,
            data={"tool_use_id": "call-skill-1", "name": "load_skill", "result": tool_out},
        )
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": "Done"})

    monkeypatch.setattr("agent.service.run_loop_agent_streaming", fake_loop)
    monkeypatch.setattr("agent.service.MessageManager.build_system_prompt", lambda self, **_kwargs: "System prompt")

    service = AgentService()
    events: list[str] = []
    with patch("agent.service.should_offload_session_work", return_value=False):
        async for chunk in service.process_stream(
            session=db_session,
            project_id=project.id,
            message="Write episode 1",
            user_id=user.id,
            language="id",
        ):
            events.append(chunk)

    assert captured_languages == ["id"]
    matched = []
    for raw in events:
        if "event: skill_matched" in raw:
            for line in raw.splitlines():
                if line.startswith("data: "):
                    matched.append(json.loads(line[6:]))
    assert len(matched) == 1
    assert matched[0]["skill_name"] == OFFICIAL_SKILL_TRANSLATIONS_BY_LANG["id"]["短剧剧本正文生成"][0]


def test_zh_tw_skill_catalog_and_lookup_and_renewal_reminder_legacy_ru_fallback(db_session):
    from agent.skills.active_skills import find_active_skill, load_active_skills
    from agent.skills.context_injector import SkillContextInjector
    from models import PublicSkill, User
    from services.core.auth_service import hash_password
    from services.subscription.renewal_reminder_service import _resolve_reminder_language

    user = User(
        username="zhtw_skill_user",
        email="zhtw_skill_user@example.com",
        hashed_password=hash_password("testpassword123"),
        email_verified=True,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()

    skill = PublicSkill(
        name="反转设计",
        description="用已有证据改变人物方案",
        instructions="写反转前先埋证据。",
        source="official",
        status="approved",
        category="plot",
    )
    db_session.add(skill)
    db_session.commit()

    active = load_active_skills(db_session, user.id)
    assert find_active_skill(active, "反轉設計") is not None
    assert find_active_skill(active, "Design Twists") is not None

    catalog = SkillContextInjector().build_skill_catalog(db_session, user.id, language="zh-TW")
    assert catalog is not None
    assert "**反轉設計**" in catalog
    assert "**反转设计**" not in catalog

    # Legacy DB ui_language="ru" must fall back to English in renewal reminder emails too.
    assert _resolve_reminder_language(db_session, user.id, "ru") == "en"
