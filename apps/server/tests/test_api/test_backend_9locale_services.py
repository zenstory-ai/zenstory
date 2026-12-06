"""Comprehensive 9-locale regression tests for backend services and core utilities."""

from __future__ import annotations

import json
import re
from datetime import date
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import unquote
from uuid import uuid4

import httpx
import pytest
from httpx import AsyncClient
from sqlmodel import Session, select

from agent.suggest_service import (
    ENGLISH_OUTPUT_RULE,
    FALLBACK_SUGGESTIONS,
    ZH_TW_OUTPUT_RULE,
    SuggestService,
)
from api.export import _export_filename_suffix
from api.files import _build_draft_chapters
from api.material_utils import _source_line, _text
from api.materials.import_ import _resolve_folder_title_candidates
from api.materials.preview import _localized_import_hints
from config.project_templates import (
    PROJECT_TEMPLATES_BY_LANG,
    _resolve_templates_for_lang,
    get_default_project_name,
)
from core.error_codes import ErrorCode
from core.i18n import SUPPORTED_LANGUAGES
from core.messages import MESSAGES, get_message
from models import File, Project, UserPersonaProfile
from models.material_models import Novel, StoryLine, WorldView
from models.subscription import SubscriptionPlan
from services import first_work_service
from services.infra import email_client
from services.project_service import create_project_with_default_folders
from services.subscription.creem_service import creem_service
from tests._factories import make_authed_user, make_pro_user, make_user

ALL_9_LOCALES = tuple(SUPPORTED_LANGUAGES)
_PLACEHOLDER_RE = re.compile(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}")


# =============================================================================
# 1. Email Client (Verification + Password Reset + Renewal Reminders) & Auth
# =============================================================================


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lang", "expected_html_lang", "expected_subject_fragment", "expected_reset_fragment"),
    [
        ("zh", "zh-CN", "验证您的邮箱", "重设你的 ZenStory 密码"),
        ("zh-TW", "zh-TW", "驗證你的電子郵件", "重新設定你的 ZenStory 密碼"),
        ("en", "en", "Verify Your Email", "Reset your ZenStory password"),
        ("id", "id", "Verifikasi Email Anda", "Atur ulang kata sandi"),
        ("pt", "pt-BR", "Verifique seu e-mail", "Redefina sua senha"),
        ("es", "es", "Verifica tu correo electrónico", "Restablece tu contraseña"),
        ("ja", "ja", "メールアドレスの確認", "パスワード再設定"),
        ("ko", "ko", "이메일을 인증해 주세요", "비밀번호 재설정"),
        ("vi", "vi", "Xác minh email", "Đặt lại mật khẩu"),
    ],
)
async def test_verification_and_reset_emails_cover_all_9_locales(
    monkeypatch: pytest.MonkeyPatch,
    lang: str,
    expected_html_lang: str,
    expected_subject_fragment: str,
    expected_reset_fragment: str,
):
    sent_payloads: list[dict] = []
    monkeypatch.setattr(email_client, "RESEND_API_KEY", "test-key")
    monkeypatch.setattr(
        email_client.resend.Emails,
        "send",
        lambda params: sent_payloads.append(params) or {"id": "mock-id"},
    )

    ok_reg = await email_client.send_verification_email(
        "writer@example.com",
        "123456",
        expiry_minutes=5,
        language=lang,
        purpose=email_client.EMAIL_PURPOSE_REGISTRATION,
    )
    ok_reset = await email_client.send_verification_email(
        "writer@example.com",
        "654321",
        expiry_minutes=10,
        language=lang,
        purpose=email_client.EMAIL_PURPOSE_PASSWORD_RESET,
    )

    assert ok_reg is True
    assert ok_reset is True
    reg_payload, reset_payload = sent_payloads
    assert f'<html lang="{expected_html_lang}">' in reg_payload["html"]
    assert expected_subject_fragment in reg_payload["subject"]
    assert "123456" in reg_payload["html"]
    assert f'<html lang="{expected_html_lang}">' in reset_payload["html"]
    assert expected_reset_fragment in reset_payload["subject"]
    assert "654321" in reset_payload["html"]

    if lang == "zh-TW":
        assert "验证码" not in reg_payload["html"]
        assert "账号" not in reg_payload["html"]
        assert "驗證碼" in reg_payload["html"]
        assert "驗證碼" in reset_payload["html"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lang", "expected_html_lang", "expected_date", "expected_action"),
    [
        ("zh", "zh-CN", "11月7日", "续费 Pro"),
        ("zh-TW", "zh-TW", "11月7日", "續訂 Pro"),
        ("en", "en", "November 7", "Renew Pro"),
        ("id", "id", "7 November", "Perpanjang Pro"),
        ("pt", "pt-BR", "7 de novembro", "Renovar Pro"),
        ("es", "es", "7 de noviembre", "Renovar Pro"),
        ("ja", "ja", "11月7日", "Proを更新"),
        ("ko", "ko", "11월 7일", "Pro 연장하기"),
        ("vi", "vi", "7 tháng 11", "Gia hạn Pro"),
    ],
)
def test_renewal_reminder_emails_cover_all_9_locales_and_plural_cases(
    monkeypatch: pytest.MonkeyPatch,
    lang: str,
    expected_html_lang: str,
    expected_date: str,
    expected_action: str,
):
    sent: list[dict] = []
    monkeypatch.setattr(email_client, "RESEND_API_KEY", "test-key")
    monkeypatch.setattr(
        email_client.resend.Emails,
        "send",
        lambda params: sent.append(params) or {"id": "mock-id"},
    )

    for stage in (email_client.RENEWAL_STAGE_BEFORE_EXPIRY, email_client.RENEWAL_STAGE_AFTER_EXPIRY):
        for used in (5, 11, 12):
            ok = email_client.send_renewal_reminder_email(
                email="pro@example.com",
                stage=stage,
                expires_on=date(2026, 11, 7),
                renew_url="https://app.zenstory.ai/dashboard/billing",
                language=lang,
                user_id="user-1",
                free_ai_lifetime_used=used,
                free_ai_lifetime_limit=12,
                free_ai_daily_limit=3,
            )
            assert ok is True

    assert len(sent) == 6
    first_before = sent[0]
    assert f'<html lang="{expected_html_lang}">' in first_before["html"]
    assert expected_date in first_before["subject"]
    assert expected_date in first_before["html"]
    assert expected_action in first_before["html"]

    # Singular checks for pt and es (used=11 -> remaining=1)
    if lang == "pt":
        assert "1 mensagem gratuita de IA restante" in sent[1]["html"]
        assert "7 mensagens gratuitas de IA restantes" in sent[0]["html"]
    elif lang == "es":
        assert "1 mensaje de IA de prueba gratuito disponible" in sent[1]["html"]
        assert "7 mensajes de IA de prueba gratuitos disponibles" in sent[0]["html"]
        assert "plan Gratis" in sent[0]["html"]
        assert "plan Gratis" in sent[3]["html"]
        assert "plan Gratuito" not in "".join(p["html"] for p in sent)
        assert sent[3]["subject"] == "Tu ZenStory Pro terminó"
    elif lang == "ja":
        all_ja_html = "".join(p["html"] for p in sent)
        assert "Freeプラン" in all_ja_html
        assert "無料版" not in all_ja_html
        assert "無料プラン" not in all_ja_html
        assert "通" not in all_ja_html
        assert "7回" in sent[0]["html"]
    elif lang == "ko":
        all_ko_html = "".join(p["html"] for p in sent)
        assert "무료 요금제" in all_ko_html
        assert "AI 대화" in all_ko_html
        assert "연장하면" in all_ko_html
        assert "Pro 연장하기" in all_ko_html
        assert "무료 플랜" not in all_ko_html
        assert "AI 메시지" not in all_ko_html
        assert "갱신" not in all_ko_html
    elif lang == "zh-TW":
        assert "續費" not in first_before["html"]
        assert "開通" not in first_before["html"]
        assert "續訂" in first_before["html"]


@pytest.mark.integration
async def test_auth_register_and_registration_email_honor_accept_language_fallback(
    client: AsyncClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
):
    import api.auth as auth_api
    from services.features import registration_recovery_service, verification_service

    captured_langs: list[str] = []

    async def fake_send_code(email: str, language: str = "zh"):
        captured_langs.append(language)
        return True, None

    monkeypatch.setattr(auth_api, "send_verification_code", fake_send_code)
    monkeypatch.setattr(auth_api, "clear_registration_verification", AsyncMock(return_value=True))
    monkeypatch.setattr(verification_service, "send_verification_code", fake_send_code)
    monkeypatch.setattr(
        verification_service,
        "clear_registration_verification",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(auth_api, "_is_auth_rate_limit_enabled", lambda: False)

    email1 = f"reg_ja_{uuid4().hex[:8]}@example.com"
    resp = await client.post(
        "/api/auth/register",
        json={"email": email1, "password": "StrongPassword123!"},
        headers={"Accept-Language": "ja,en;q=0.8"},
    )
    assert resp.status_code == 200
    assert captured_langs[-1] == "ja"

    # Correcting registration email without body.language falls back to Accept-Language
    email2 = f"reg_ko_{uuid4().hex[:8]}@example.com"
    monkeypatch.setattr(registration_recovery_service.verification_service, "send_verification_code", fake_send_code)
    resp2 = await client.post(
        "/api/auth/registration-email",
        json={
            "email": email1,
            "password": "StrongPassword123!",
            "new_email": email2,
        },
        headers={"Accept-Language": "ko-KR,ko;q=0.9"},
    )
    assert resp2.status_code == 200
    assert captured_langs[-1] == "ko"

    # Explicit request.language still wins over Accept-Language
    email3 = f"reg_pt_{uuid4().hex[:8]}@example.com"
    resp3 = await client.post(
        "/api/auth/register",
        json={"email": email3, "password": "StrongPassword123!", "language": "pt"},
        headers={"Accept-Language": "ja"},
    )
    assert resp3.status_code == 200
    assert captured_langs[-1] == "pt"


# =============================================================================
# 2. Project Templates & First-Work Starter Titles
# =============================================================================


@pytest.mark.unit
@pytest.mark.parametrize("lang", ALL_9_LOCALES)
def test_project_templates_cover_all_9_locales_consistently(lang: str):
    assert lang in PROJECT_TEMPLATES_BY_LANG
    templates = _resolve_templates_for_lang(lang)
    assert templates is PROJECT_TEMPLATES_BY_LANG[lang]
    assert set(templates.keys()) == {"novel", "short", "screenplay"}

    for project_type, tpl in templates.items():
        assert tpl["name"]
        assert tpl["description"]
        assert tpl["default_project_name"]
        folder_titles = [f["title"] for f in tpl["folders"]]
        assert set(folder_titles).issubset(set(tpl["file_type_mapping"].keys()))
        assert get_default_project_name(project_type, lang) == tpl["default_project_name"]

    if lang == "en":
        assert templates["novel"]["folders"][0]["title"] == "Worldbuilding"
        assert templates["screenplay"]["folders"][1]["title"] == "Worldbuilding"
        assert templates["novel"]["file_type_mapping"]["Worldbuilding"] == "lore"
        assert templates["novel"]["file_type_mapping"]["World Building"] == "lore"
    elif lang == "id":
        for ptype in ("novel", "short", "screenplay"):
            mat_folder = next(f for f in templates[ptype]["folders"] if f["id"] == "material-folder")
            assert mat_folder["title"] == "Referensi"
            assert templates[ptype]["file_type_mapping"]["Referensi"] == "snippet"
            assert templates[ptype]["file_type_mapping"]["Bahan"] == "snippet"
    elif lang == "ja":
        assert "マイ" not in templates["short"]["default_project_name"]
        assert templates["novel"]["default_project_name"] == "無題の小説"
        assert templates["short"]["default_project_name"] == "無題の短編"
        assert templates["screenplay"]["default_project_name"] == "無題のショートドラマ"
    elif lang not in {"zh", "zh-TW", "en"}:
        # Must be localized, not falling back to English
        assert templates["novel"]["folders"][0]["title"] not in {"World Building", "Worldbuilding"}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("lang", "expected_draft", "expected_script"),
    [
        ("zh", "正文", "剧本"),
        ("zh-TW", "正文", "劇本"),
        ("en", "Draft", "Script"),
        ("id", "Naskah", "Skrip"),
        ("pt", "Manuscrito", "Roteiro"),
        ("es", "Manuscrito", "Guion"),
        ("ja", "下書き", "脚本"),
        ("ko", "초고", "대본"),
        ("vi", "Bản thảo", "Kịch bản"),
    ],
)
def test_first_work_starter_file_titles_across_all_9_locales(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    lang: str,
    expected_draft: str,
    expected_script: str,
):
    monkeypatch.setenv("FIRST_WORK_ONBOARDING_ROLLOUT_PERCENT", "100")

    for preferred, expected_title in (("novel", expected_draft), ("screenplay", expected_script)):
        suffix = uuid4().hex[:8]
        user = make_user(db_session, f"fw_{lang}_{preferred}_{suffix}", email=f"fw_{suffix}@example.com")
        first_work_service.enroll_new_user(db_session, user)
        db_session.add(UserPersonaProfile(user_id=user.id, selected_personas="[]", skipped=True))
        db_session.commit()

        state = first_work_service.initialize_first_work(
            db_session,
            user.id,
            preferred_type=preferred,
            lang=lang,
        )
        assert state.status == "created"
        starter_file = db_session.get(File, state.file_id)
        assert starter_file is not None
        assert starter_file.title == expected_title


# =============================================================================
# 3. Material Preview / Import (zh-TW No-Duplicate-Folder Regression!) / Export
# =============================================================================


@pytest.mark.unit
@pytest.mark.parametrize("lang", ALL_9_LOCALES)
def test_material_preview_hints_and_utils_cover_all_9_locales(lang: str):
    templates = _resolve_templates_for_lang(lang)["novel"]
    folder_titles = {f["title"] for f in templates["folders"]}

    for entity_type in ("characters", "worldview", "goldenfingers", "storylines", "stories", "relationships"):
        folder_name, prefix = _localized_import_hints(entity_type, lang)
        assert folder_name in folder_titles, f"{lang}/{entity_type}: {folder_name} not in {folder_titles}"
        assert prefix

    labels = _text(lang)
    assert labels["source"]
    assert labels["worldview"]
    src_line = _source_line("Demo Novel", lang)
    assert labels["source"] in src_line
    if lang in {"zh", "zh-TW"}:
        assert "《Demo Novel》" in src_line
    elif lang == "ja":
        assert "『Demo Novel』" in src_line
    else:
        assert "《" not in src_line
        assert "*Demo Novel*" in src_line


@pytest.mark.unit
def test_resolve_folder_title_candidates_includes_all_9_locales():
    lore_candidates = _resolve_folder_title_candidates("novel", "lore")
    outline_candidates = _resolve_folder_title_candidates("novel", "outline")
    for lang in ALL_9_LOCALES:
        tpl = PROJECT_TEMPLATES_BY_LANG[lang]["novel"]
        lore_folder = next(f["title"] for f in tpl["folders"] if f["id"] == "lore-folder")
        outline_folder = next(f["title"] for f in tpl["folders"] if f["id"] == "outline-folder")
        assert lore_folder in lore_candidates
        assert outline_folder in outline_candidates


@pytest.mark.integration
@pytest.mark.parametrize(
    ("locale", "expected_lore_folder", "expected_outline_folder"),
    [
        ("zh-TW", "設定", "大綱"),
        ("ja", "世界観設定", "アウトライン"),
        ("ko", "세계관", "개요"),
    ],
)
async def test_material_import_reuses_localized_folders_without_duplicates(
    client: AsyncClient,
    db_session: Session,
    locale: str,
    expected_lore_folder: str,
    expected_outline_folder: str,
):
    """Critical regression: importing into a zh-TW / minor-locale project must NOT create duplicate Simplified Chinese folders."""
    user, headers = make_pro_user(
        db_session,
        f"mat_imp_{locale.replace('-', '_')}_{uuid4().hex[:6]}",
        features={"materials_library_access": True, "material_decompositions": 5, "export_formats": ["txt"]},
    )
    project = Project(name="Localized Work", owner_id=user.id, project_type="novel")
    create_project_with_default_folders(db_session, project, lang=locale)

    novel = Novel(user_id=user.id, title="Ref Novel")
    db_session.add(novel)
    db_session.commit()
    db_session.refresh(novel)

    wv = WorldView(novel_id=novel.id, power_system="Aura", world_structure="Realms")
    sl = StoryLine(novel_id=novel.id, title="Main Arc", description="Rise of hero")
    db_session.add_all([wv, sl])
    db_session.commit()
    db_session.refresh(wv)
    db_session.refresh(sl)

    req_headers = {**headers, "Accept-Language": locale}
    resp_wv = await client.post(
        "/api/v1/materials/import",
        headers=req_headers,
        json={
            "project_id": project.id,
            "novel_id": novel.id,
            "entity_type": "worldview",
            "entity_id": wv.id,
        },
    )
    assert resp_wv.status_code == 200
    assert resp_wv.json()["folder_name"] == expected_lore_folder

    resp_sl = await client.post(
        "/api/v1/materials/import",
        headers=req_headers,
        json={
            "project_id": project.id,
            "novel_id": novel.id,
            "entity_type": "storylines",
            "entity_id": sl.id,
        },
    )
    assert resp_sl.status_code == 200
    assert resp_sl.json()["folder_name"] == expected_outline_folder

    folders = db_session.exec(
        select(File).where(
            File.project_id == project.id,
            File.file_type == "folder",
            File.is_deleted.is_(False),
        )
    ).all()
    folder_titles = [f.title for f in folders]
    # Exactly the 5 default folders — no duplicate Simplified Chinese folders ("设定", "大纲") created!
    assert len(folders) == 5
    assert "设定" not in folder_titles
    assert "大纲" not in folder_titles


@pytest.mark.unit
@pytest.mark.parametrize("lang", ALL_9_LOCALES)
def test_material_export_service_covers_all_9_locales(lang: str):
    from services.material.export_service import (
        _chapter_label,
        _trial_coverage_note,
        build_material_export_filename,
        enum_label,
    )

    filename = build_material_export_filename("Demo", lang=lang)
    assert filename.startswith("Demo_") and filename.endswith(".txt")
    ch_label = _chapter_label(3, lang)
    assert "3" in ch_label
    assert enum_label("plot_type", "setup", lang)
    assert enum_label("archetype", "protagonist", lang)
    assert enum_label("golden_finger_type", "system", lang)

    note_partial = _trial_coverage_note(json.dumps({"chapter_count": 2, "source_chapter_count": 10}), lang)
    note_limit = _trial_coverage_note(json.dumps({"trial_chapter_limit": 3}), lang)
    assert note_partial and "2" in note_partial and "10" in note_partial
    assert note_limit and "3" in note_limit

    if lang == "zh-TW":
        assert "這份試讀素材" in note_partial
        assert "这份" not in note_partial
    elif lang == "id":
        from services.material.export_service import _EXPORT_TEXT

        assert _EXPORT_TEXT["id"]["fallback_title"] == "referensi"
        assert _EXPORT_TEXT["id"]["synopsis"] == "Sinopsis Referensi"
        assert _EXPORT_TEXT["id"]["storylines"] == "Jalur Cerita"
        assert _EXPORT_TEXT["id"]["stories"] == "Alur Cerita"
        assert _EXPORT_TEXT["id"]["plots"] == "Plot"
        assert _EXPORT_TEXT["id"]["golden_fingers"] == "Kekuatan Khusus"
        assert note_partial.startswith("Referensi uji coba ini")
        assert note_limit.startswith("Referensi uji coba ini")
        assert "Bahan" not in note_partial
    elif lang == "pt":
        from services.material.export_service import _EXPORT_TEXT

        assert enum_label("story_type", "romance", "pt") == "Romântico"
        assert _EXPORT_TEXT["pt"]["golden_fingers"] == "Poderes Especiais"
        assert _EXPORT_TEXT["pt"]["storylines"] == "Arcos Narrativos"
        assert _EXPORT_TEXT["pt"]["relationships"] == "Relacionamentos"
    elif lang == "es":
        from services.material.export_service import _EXPORT_TEXT

        assert _EXPORT_TEXT["es"]["golden_fingers"] == "Poderes Especiales"
        assert _EXPORT_TEXT["es"]["storylines"] == "Arcos Narrativos"
    elif lang == "ja":
        from services.material.export_service import _EXPORT_TEXT

        assert _EXPORT_TEXT["ja"]["power_system"] == "能力・戦力体系"
        assert _EXPORT_TEXT["ja"]["stories"] == "プロットライン"
        assert _EXPORT_TEXT["ja"]["plots"] == "プロット要素"
    elif lang == "ko":
        from services.material.export_service import _EXPORT_TEXT

        assert _EXPORT_TEXT["ko"]["stories"] == "플롯라인"
        assert _EXPORT_TEXT["ko"]["plots"] == "사건"
        assert _EXPORT_TEXT["ko"]["evolution"] == "변화 이력"
    elif lang == "vi":
        from services.material.export_service import _EXPORT_TEXT

        assert _EXPORT_TEXT["vi"]["stories"] == "Mạch tình tiết"
        assert _EXPORT_TEXT["vi"]["plots"] == "Tình tiết"

    if lang not in {"zh", "zh-TW"}:
        assert "这份" not in note_partial
        assert "铺垫" not in enum_label("plot_type", "setup", lang)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("lang", "project_type", "expected_suffix"),
    [
        ("zh", "novel", "正文"),
        ("zh-TW", "screenplay", "劇本"),
        ("en", "novel", "Draft"),
        ("en", "screenplay", "Script"),
        ("id", "novel", "Naskah"),
        ("pt", "novel", "Manuscrito"),
        ("es", "screenplay", "Guion"),
        ("ja", "novel", "本文"),
        ("ko", "novel", "원고"),
        ("vi", "screenplay", "Kịch bản"),
    ],
)
async def test_draft_export_filename_suffix_localized_across_9_locales(
    client: AsyncClient,
    db_session: Session,
    lang: str,
    project_type: str,
    expected_suffix: str,
):
    assert _export_filename_suffix(lang, is_script=(project_type == "screenplay")) == expected_suffix

    _, headers = make_authed_user(db_session)
    req_headers = {**headers, "Accept-Language": lang}
    create_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Work", "description": "", "project_type": project_type},
        headers=req_headers,
    )
    assert create_resp.status_code == 200
    pid = create_resp.json()["id"]
    file_type = "script" if project_type == "screenplay" else "draft"
    await client.post(
        f"/api/v1/projects/{pid}/files",
        json={"title": "Ep 1", "content": "Hello world", "file_type": file_type},
        headers=req_headers,
    )
    export_resp = await client.get(f"/api/v1/projects/{pid}/export/drafts", headers=req_headers)
    assert export_resp.status_code == 200
    cd = export_resp.headers["content-disposition"]
    decoded = unquote(cd.split("UTF-8''")[1].split(";")[0].strip())
    assert decoded == f"Work_{expected_suffix}.txt"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lang", "expected_fallback"),
    [
        ("zh", "正文"),
        ("zh-TW", "正文"),
        ("en", "Draft"),
        ("id", "Naskah"),
        ("pt", "Manuscrito"),
        ("es", "Manuscrito"),
        ("ja", "下書き"),
        ("ko", "초고"),
        ("vi", "Bản thảo"),
    ],
)
def test_build_draft_chapters_localizes_fallback_title(lang: str, expected_fallback: str):
    chapters = _build_draft_chapters("", "Just a paragraph with no headings.", lang=lang)
    assert len(chapters) == 1
    assert chapters[0][0] == expected_fallback


# =============================================================================
# 4. Suggest Service (9-Locale Fallbacks & zh-TW Output Rule)
# =============================================================================


@pytest.mark.unit
@pytest.mark.parametrize("lang", ALL_9_LOCALES)
def test_suggest_service_fallbacks_cover_all_9_locales(lang: str):
    svc = object.__new__(SuggestService)
    assert lang in FALLBACK_SUGGESTIONS
    items = svc._get_fallback_suggestions(3, language=lang)
    assert len(items) == 3
    assert all(isinstance(item, str) and len(item.strip()) >= 3 for item in items)
    if lang not in {"zh", "zh-TW", "en"}:
        assert items != FALLBACK_SUGGESTIONS["en"][:3]
        assert items != FALLBACK_SUGGESTIONS["zh"][:3]
    if lang == "zh-TW":
        assert items != FALLBACK_SUGGESTIONS["zh"][:3]
        assert "劇情" in items[0]


@pytest.mark.unit
def test_suggest_service_system_prompt_adds_zh_tw_rule():
    svc = object.__new__(SuggestService)
    base = "BASE PROMPT"

    tw_prompt = svc._build_system_prompt(base, language="zh-TW")
    hk_prompt = svc._build_system_prompt(base, language="zh-HK")
    zh_prompt = svc._build_system_prompt(base, language="zh-CN")
    ja_prompt = svc._build_system_prompt(base, language="ja")

    assert ZH_TW_OUTPUT_RULE in tw_prompt
    assert ENGLISH_OUTPUT_RULE not in tw_prompt
    assert ZH_TW_OUTPUT_RULE in hk_prompt
    assert zh_prompt == base
    assert ENGLISH_OUTPUT_RULE in ja_prompt


# =============================================================================
# 5. core/messages.py, 4 Converted APIExceptions, & Creem USD plan_display_name
# =============================================================================


@pytest.mark.unit
def test_core_messages_cover_all_9_locales_with_matching_keys_and_placeholders():
    zh_keys = set(MESSAGES["zh"].keys())
    assert set(MESSAGES.keys()) == set(ALL_9_LOCALES)

    for lang in ALL_9_LOCALES:
        assert set(MESSAGES[lang].keys()) == zh_keys
        for key in zh_keys:
            expected_placeholders = set(_PLACEHOLDER_RE.findall(MESSAGES["zh"][key]))
            actual_placeholders = set(_PLACEHOLDER_RE.findall(MESSAGES[lang][key]))
            assert actual_placeholders == expected_placeholders, f"Placeholder mismatch for {lang}.{key}"
            assert get_message(key, lang) == MESSAGES[lang][key]

    # zh-TW variants resolve cleanly to zh-TW
    assert get_message("auth_login_success", "zh-HK") == MESSAGES["zh-TW"]["auth_login_success"]
    # Unsupported locale falls back safely to en
    assert get_message("auth_login_success", "fr-FR") == MESSAGES["en"]["auth_login_success"]

    # Round 2 native message polish invariants
    for key in (
        "feedback_submitted_success",
        "material_upload_started",
        "material_retry_started",
        "file_title_too_long",
        "unknown_file",
    ):
        assert key in zh_keys

    # zh-TW unifies 電子郵件 -> 信箱
    tw_auth_blob = "\n".join(v for k, v in MESSAGES["zh-TW"].items() if k.startswith(("auth_", "verification_")))
    assert "電子郵件" not in tw_auth_blob
    assert "信箱" in tw_auth_blob

    # en: no comma splices, concise export_start_success
    assert MESSAGES["en"]["auth_register_success"] == "Registration successful. Check your email for the verification code."
    assert MESSAGES["en"]["export_start_success"] == "Export started"
    for key in (
        "auth_register_success",
        "auth_verification_resent",
        "verification_resend_cooldown",
        "verification_send_failed",
        "verification_email_failed",
        "verification_too_many_attempts",
        "verification_incorrect",
    ):
        assert ", please" not in MESSAGES["en"][key].lower()
        assert ", {count}" not in MESSAGES["en"][key]

    # pt & es: singular-safe verification_incorrect & LatAm reset message
    assert MESSAGES["pt"]["verification_incorrect"] == "Código de verificação incorreto (tentativas restantes: {count})"
    assert MESSAGES["es"]["verification_incorrect"] == "Código de verificación incorrecto (intentos restantes: {count})"
    assert MESSAGES["es"]["auth_password_reset_success"] == "Tu contraseña se restableció."

    # vi: natural export_start_success & no ", vui lòng" comma splices
    assert MESSAGES["vi"]["export_start_success"] == "Đã bắt đầu xuất tệp"
    for value in MESSAGES["vi"].values():
        assert ", vui lòng" not in value


# =============================================================================
# 6. Round-2 Regressions: 9-Locale Folder Auto-Repair, Upload Helpers & Stored Lang
# =============================================================================


@pytest.mark.integration
@pytest.mark.parametrize(
    ("locale", "expected_material", "expected_draft", "expected_outline"),
    [
        ("zh", "素材", "正文", "大纲"),
        ("zh-TW", "素材", "正文", "大綱"),
        ("en", "Materials", "Drafts", "Outlines"),
        ("id", "Referensi", "Naskah", "Kerangka"),
        ("pt", "Materiais", "Manuscritos", "Esboços"),
        ("es", "Materiales", "Manuscritos", "Esquemas"),
        ("ja", "資料", "下書き", "アウトライン"),
        ("ko", "자료", "초고", "개요"),
        ("vi", "Tư liệu", "Bản thảo", "Dàn ý"),
    ],
)
def test_9locale_folder_auto_repair_and_upload_folder_ensurers(
    db_session: Session,
    locale: str,
    expected_material: str,
    expected_draft: str,
    expected_outline: str,
):
    from types import SimpleNamespace

    from agent.tools.file_ops.crud import FileCRUD, resolve_logical_folder_alias
    from api.files import _build_upload_snippets, _ensure_draft_folder, _ensure_material_folder

    user = make_user(db_session, f"repair_{locale.replace('-', '_')}_{uuid4().hex[:6]}")
    project = Project(name=f"Project {locale}", owner_id=user.id, project_type="novel")
    create_project_with_default_folders(db_session, project, lang=locale)

    # 1. resolve_logical_folder_alias resolves custom-id localized top-level folders across all 9 locales
    custom_project = Project(name=f"Custom {locale}", owner_id=user.id, project_type="novel")
    db_session.add(custom_project)
    db_session.flush()
    custom_outline = File(
        id=f"custom-outline-{uuid4().hex[:8]}",
        project_id=custom_project.id,
        title=expected_outline,
        file_type="folder",
        parent_id=None,
    )
    db_session.add(custom_outline)
    db_session.commit()
    assert (
        resolve_logical_folder_alias(db_session, custom_project.id, "novel", "outline")
        == custom_outline.id
    )

    # 2. Hard-delete material, draft, and outline folders -> auto-repair recreates them in project's locale!
    for suffix in ("material-folder", "draft-folder", "outline-folder"):
        row = db_session.get(File, f"{project.id}-{suffix}")
        if row is not None:
            db_session.delete(row)
    db_session.commit()

    repaired_mat = _ensure_material_folder(db_session, project.id)
    assert repaired_mat.title == expected_material

    repaired_draft = _ensure_draft_folder(db_session, project.id)
    assert repaired_draft.title == expected_draft

    crud = FileCRUD(
        db_session,
        user.id,
        request_context=SimpleNamespace(language=locale),
    )
    created = crud.create_file(
        project.id,
        "Story Outline",
        file_type="outline",
        content="Outline body",
        parent_id=f"{project.id}-outline-folder",
    )
    assert created["parent_id"] == f"{project.id}-outline-folder"
    repaired_outline = db_session.get(File, f"{project.id}-outline-folder")
    assert repaired_outline is not None
    assert repaired_outline.title == expected_outline

    # 3. Empty-root project falls back cleanly to fallback_lang / request_context.language
    empty_project = Project(name=f"Empty {locale}", owner_id=user.id, project_type="novel")
    db_session.add(empty_project)
    db_session.commit()
    fallback_mat = _ensure_material_folder(db_session, empty_project.id, fallback_lang=locale)
    fallback_draft = _ensure_draft_folder(db_session, empty_project.id, fallback_lang=locale)
    assert fallback_mat.title == expected_material
    assert fallback_draft.title == expected_draft

    # 4. _build_upload_snippets localizes empty base title across all 9 locales
    snippets = _build_upload_snippets("", "Short reference body", lang=locale)
    assert snippets[0][0]
    if locale not in {"zh", "zh-TW", "en", "pt", "es"}:
        assert snippets[0][0] != "material"
    if locale == "id":
        assert snippets[0][0] == "referensi"


@pytest.mark.integration
async def test_material_preview_export_and_feedback_honor_stored_ui_language(
    client: AsyncClient,
    db_session: Session,
):
    from services.features.user_preference_service import set_ui_language

    user, headers = make_pro_user(
        db_session,
        f"mat_pref_{uuid4().hex[:6]}",
        features={"materials_library_access": True, "material_decompositions": 5, "export_formats": ["txt"]},
    )
    set_ui_language(db_session, user.id, "id")
    db_session.commit()

    novel = Novel(user_id=user.id, title="Demo ID", synopsis="Ringkasan singkat")
    db_session.add(novel)
    db_session.commit()
    db_session.refresh(novel)

    wv = WorldView(novel_id=novel.id, power_system="Aura", world_structure="Kerajaan")
    db_session.add(wv)
    db_session.commit()
    db_session.refresh(wv)

    # No Accept-Language header -> must fall back to stored ui_language ("id")!
    preview_resp = await client.get(
        f"/api/v1/materials/{novel.id}/worldview/{wv.id}/preview",
        headers=headers,
    )
    assert preview_resp.status_code == 200
    assert preview_resp.json()["suggested_folder_name"] == "Dunia Cerita"

    export_resp = await client.get(f"/api/v1/materials/{novel.id}/export", headers=headers)
    assert export_resp.status_code == 200
    assert "Sinopsis Referensi" in export_resp.text
    assert "Bahan" not in export_resp.text

    fb_resp = await client.post(
        "/api/v1/feedback",
        data={"issue_text": "Test masukan", "source_page": "dashboard"},
        headers=headers,
    )
    assert fb_resp.status_code == 200
    assert fb_resp.json()["message"] == get_message("feedback_submitted_success", "id")


@pytest.mark.integration
async def test_converted_api_exceptions_return_error_codes(
    client: AsyncClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
):
    import api.activation as activation_api
    import api.subscription as subscription_api

    _, headers = make_authed_user(db_session)

    # 1. api/payments.py 404 -> ERR_NOT_FOUND
    r_pay = await client.get("/api/v1/payments/orders/nonexistent-order-id", headers=headers)
    assert r_pay.status_code == 404
    assert r_pay.json()["error_code"] == ErrorCode.NOT_FOUND

    # 2. api/activation.py 429 -> ERR_AUTH_RATE_LIMIT_EXCEEDED
    monkeypatch.setattr(activation_api, "check_rate_limit", lambda *_a, **_kw: (False, 0))
    r_act = await client.post(
        "/api/v1/activation/events",
        headers=headers,
        json={"event_name": "dashboard_viewed"},
    )
    assert r_act.status_code == 429
    assert r_act.json()["error_code"] == ErrorCode.AUTH_RATE_LIMIT_EXCEEDED

    # 3. api/subscription.py 429 -> ERR_AUTH_RATE_LIMIT_EXCEEDED
    monkeypatch.setattr(subscription_api, "check_rate_limit", lambda *_a, **_kw: (False, 0))
    r_sub_429 = await client.post(
        "/api/v1/subscription/upgrade-funnel-events",
        headers=headers,
        json={"action": "expose", "source": "chat_quota_blocked", "surface": "modal"},
    )
    assert r_sub_429.status_code == 429
    assert r_sub_429.json()["error_code"] == ErrorCode.AUTH_RATE_LIMIT_EXCEEDED

    # 4. api/subscription.py 400 -> ERR_VALIDATION_ERROR
    monkeypatch.setattr(subscription_api, "check_rate_limit", lambda *_a, **_kw: (True, 0))
    monkeypatch.setattr(
        subscription_api.upgrade_funnel_event_service,
        "record_event",
        MagicMock(side_effect=ValueError("invalid funnel action")),
    )
    r_sub_400 = await client.post(
        "/api/v1/subscription/upgrade-funnel-events",
        headers=headers,
        json={"action": "expose", "source": "chat_quota_blocked", "surface": "modal"},
    )
    assert r_sub_400.status_code == 400
    assert r_sub_400.json()["error_code"] == ErrorCode.VALIDATION_ERROR


@pytest.mark.integration
async def test_creem_usd_order_uses_english_plan_display_name(
    client: AsyncClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CREEM_ENABLED", "true")
    monkeypatch.setenv("CREEM_TEST_MODE", "true")
    monkeypatch.setenv("CREEM_API_KEY", "creem_test_secretkey1234567890")
    monkeypatch.setenv("CREEM_WEBHOOK_SECRET", "whsec_test_signing_secret_123456")
    monkeypatch.setenv("CREEM_PRODUCT_ID_PRO_MONTH", "prod_month_test_123")
    monkeypatch.setenv("CREEM_PRODUCT_ID_PRO_YEAR", "prod_year_test_456")
    monkeypatch.setenv("CREEM_RETURN_URL", "https://app-preview.zenstory.ai/dashboard/billing/payment-return")
    monkeypatch.setenv("ZPAY_ENABLED", "false")

    plan = db_session.exec(select(SubscriptionPlan).where(SubscriptionPlan.name == "pro")).first()
    if not plan:
        plan = SubscriptionPlan(
            name="pro",
            display_name="专业版",
            display_name_en="Pro",
            price_monthly_cents=4900,
            price_yearly_cents=39900,
            price_monthly_usd_cents=999,
            price_yearly_usd_cents=7900,
            features={"ai_conversations_per_day": -1, "max_projects": -1},
            is_active=True,
        )
        db_session.add(plan)
    else:
        plan.display_name = "专业版"
        plan.display_name_en = "Pro"
        plan.price_monthly_usd_cents = 999
        plan.price_yearly_usd_cents = 7900
        db_session.add(plan)
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "id": "ch_test_usd_name",
                "object": "checkout",
                "product": body["product_id"],
                "units": 1,
                "status": "pending",
                "checkout_url": "https://creem.io/test/checkout/prod_month_test_123/ch_test_usd_name",
                "success_url": body["success_url"],
                "mode": "test",
            },
        )

    monkeypatch.setattr(creem_service, "http_transport", httpx.MockTransport(handler))
    _, headers = make_authed_user(db_session)

    resp = await client.post(
        "/api/v1/payments/orders",
        headers=headers,
        json={"plan_name": "pro", "cycle": "month", "payment_method": "card"},
    )
    assert resp.status_code == 200
    order = resp.json()["order"]
    assert order["currency"] == "USD"
    assert order["plan_display_name"] == "Pro"
    assert order["plan_display_name"] != "专业版"
