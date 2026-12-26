"""Regression tests for 9-locale official skill translations, ActiveSkill lookup, and API language resolution."""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlmodel import Session

from agent.core.author_facing_text import text_contains_cjk
from agent.skills.active_skills import ActiveSkill, _skill_name_keys, find_active_skill
from config.official_skill_translations import (
    OFFICIAL_SKILL_EN,
    OFFICIAL_SKILL_ES,
    OFFICIAL_SKILL_ID,
    OFFICIAL_SKILL_JA,
    OFFICIAL_SKILL_KO,
    OFFICIAL_SKILL_PT,
    OFFICIAL_SKILL_TRANSLATIONS_BY_LANG,
    OFFICIAL_SKILL_VI,
    OFFICIAL_SKILL_ZH_TW,
    TRANSLATED_SKILL_LANGUAGES,
    localized_skill_text,
    official_names_matching,
)
from core.i18n import SUPPORTED_LANGUAGES
from models import PublicSkill
from services.features.user_preference_service import set_ui_language
from tests._factories import make_authed_user


def _seed_official_skill(
    db_session: Session,
    name: str,
    *,
    description: str | None = None,
    category: str = "writing",
) -> PublicSkill:
    skill = PublicSkill(
        name=name,
        description=description or f"{name}原始简介",
        instructions=f"Official instructions for {name}",
        category=category,
        tags=json.dumps(["official"]),
        source="official",
        status="approved",
        add_count=10,
    )
    db_session.add(skill)
    db_session.commit()
    db_session.refresh(skill)
    return skill


@pytest.mark.unit
def test_all_22_official_skills_have_complete_9locale_parity_and_zero_collisions():
    assert len(OFFICIAL_SKILL_EN) == 22
    assert set(TRANSLATED_SKILL_LANGUAGES) == set(SUPPORTED_LANGUAGES) - {"zh"}

    expected_keys = set(OFFICIAL_SKILL_EN.keys())
    for lang, table in OFFICIAL_SKILL_TRANSLATIONS_BY_LANG.items():
        assert set(table.keys()) == expected_keys, f"{lang} key set mismatch"
        seen_names: set[str] = set()
        for stored, (loc_name, loc_desc) in table.items():
            assert loc_name and loc_name.strip(), f"{lang}:{stored} empty name"
            assert loc_desc and loc_desc.strip(), f"{lang}:{stored} empty description"
            assert loc_name not in seen_names, f"{lang} duplicate display name {loc_name!r}"
            seen_names.add(loc_name)
            if lang != "zh-TW":
                assert loc_name != stored, f"{lang}:{stored} fell back to stored zh"
            if lang not in {"zh-TW", "ja"}:
                assert not text_contains_cjk(loc_name), f"{lang}:{stored} leaked CJK in name: {loc_name!r}"
                assert not text_contains_cjk(loc_desc), f"{lang}:{stored} leaked CJK in desc: {loc_desc!r}"

    # Verify zero cross-skill name collisions across ALL 9 locales (important for find_active_skill).
    owner_by_folded_name: dict[str, str] = {}
    for stored in expected_keys:
        variants = [stored] + [table[stored][0] for table in OFFICIAL_SKILL_TRANSLATIONS_BY_LANG.values()]
        for variant in variants:
            folded = " ".join(variant.split()).casefold()
            existing = owner_by_folded_name.get(folded)
            assert existing in (None, stored), f"Display name collision {variant!r}: {existing!r} vs {stored!r}"
            owner_by_folded_name[folded] = stored


@pytest.mark.unit
def test_official_skill_native_polish_invariants():
    # English: no CN calques, locked names preserved
    en_all = "\n".join(f"{name}\n{desc}" for name, desc in OFFICIAL_SKILL_EN.values())
    for calque in (
        "fault-finding",
        "adaptation contract",
        "conflict engine",
        "outgoing pressure and handoff facts",
        "what can be acted is not said",
    ):
        assert calque not in en_all
    assert OFFICIAL_SKILL_EN["去AI味"][0] == "Remove AI Tone"
    assert OFFICIAL_SKILL_EN["创建大纲"][0] == "Create an Outline"
    assert OFFICIAL_SKILL_EN["短剧视觉与分镜"][0] == "Short-Drama Visuals & Storyboard"
    assert OFFICIAL_SKILL_EN["短剧视频提示词"][0] == "Short-Drama Video Prompts"
    assert "Seedance 2.6" in OFFICIAL_SKILL_EN["短剧视频提示词"][1]
    assert "chapter ends" in OFFICIAL_SKILL_EN["钩子设计"][1]

    # zh-TW: clean Taiwan terminology
    tw_all = "\n".join(f"{name}\n{desc}" for name, desc in OFFICIAL_SKILL_ZH_TW.values())
    assert OFFICIAL_SKILL_ZH_TW["去AI味"][0] == "去 AI 味"
    for forbidden in ("只讀", "找碴", "共情", "爽點", "指代"):
        assert forbidden not in tw_all
    assert "唯讀審稿診斷" in OFFICIAL_SKILL_ZH_TW["章节审稿"][1]

    # Indonesian: no Naturalisasi / berkas / keterampilan / suntingan / kail / hanya-baca
    id_all = "\n".join(f"{name}\n{desc}" for name, desc in OFFICIAL_SKILL_ID.values()).lower()
    for forbidden in ("naturalisasi", "berkas", "keterampilan", "suntingan", "kail", "hanya-baca"):
        assert forbidden not in id_all
    assert OFFICIAL_SKILL_ID["钩子设计"][0] == "Rancang Hook Cerita"
    assert "hook" in OFFICIAL_SKILL_ID["短剧剧本正文生成"][1].lower()
    assert "hanya baca" in OFFICIAL_SKILL_ID["章节审稿"][1].lower()

    # Portuguese: no Escalada / série curta
    pt_all = "\n".join(f"{name}\n{desc}" for name, desc in OFFICIAL_SKILL_PT.values())
    assert "Escalada" not in pt_all
    assert "série curta" not in pt_all.lower()
    assert OFFICIAL_SKILL_PT["短剧分集集纲生成"][0] == "Esboço de Episódios"
    assert OFFICIAL_SKILL_PT["创建大纲"][0] == "Criar Esboço da História"
    assert OFFICIAL_SKILL_PT["续写正文"][0] == "Continuar o Manuscrito"

    # Spanish: Esquema por Episodios & esquema detallado (no escaleta)
    es_all = "\n".join(f"{name}\n{desc}" for name, desc in OFFICIAL_SKILL_ES.values()).lower()
    assert "escaleta" not in es_all
    assert OFFICIAL_SKILL_ES["短剧分集集纲生成"][0] == "Esquema por Episodios"
    assert "el esquema detallado" in OFFICIAL_SKILL_ES["续写正文"][1]

    # Japanese: no Chinese calque AI感除去, locked 去AI味 name matches editor button
    ja_all = "\n".join(f"{name}\n{desc}" for name, desc in OFFICIAL_SKILL_JA.values())
    assert "AI感除去" not in ja_all
    assert OFFICIAL_SKILL_JA["去AI味"][0] == "AIっぽさ除去"
    assert "「AIっぽさ除去」" in OFFICIAL_SKILL_JA["润色修改"][1]

    # Korean: natural web-novel terminology & warm 해요체, unified 숏드라마 / 회차별 개요 / 회차
    ko_all = "\n".join(f"{name}\n{desc}" for name, desc in OFFICIAL_SKILL_KO.values())
    assert OFFICIAL_SKILL_KO["去AI味"][0] == "AI 문체 다듬기"
    assert OFFICIAL_SKILL_KO["世界观设定"][0] == "세계관 설계"
    assert OFFICIAL_SKILL_KO["创建大纲"][0] == "개요 만들기"
    assert "훅" in OFFICIAL_SKILL_KO["钩子设计"][0]
    assert "숏드라마" in OFFICIAL_SKILL_KO["短剧改编分析"][0]
    assert "회차별 개요" in OFFICIAL_SKILL_KO["短剧分集集纲生成"][0]
    assert OFFICIAL_SKILL_KO["章节审稿"][0] == "회차 정합성 검토"
    for forbidden in ("개고", "AI 투 제거", "습니다", "합니다", "숏폼 드라마", "화별 개요", "원고 화"):
        assert forbidden not in ko_all

    # Vietnamese: authentic web-novel terminology
    vi_all = "\n".join(f"{name}\n{desc}" for name, desc in OFFICIAL_SKILL_VI.values())
    assert OFFICIAL_SKILL_VI["去AI味"][0] == "Khử mùi AI"
    assert OFFICIAL_SKILL_VI["章节审稿"][0] == "Rà soát logic chương"
    assert "Đọc duyệt (chỉ xem)" in OFFICIAL_SKILL_VI["章节审稿"][1]
    assert "nội dung chính" in OFFICIAL_SKILL_VI["创建大纲"][1]
    assert "móc câu" in OFFICIAL_SKILL_VI["钩子设计"][0].lower()
    assert "dàn ý" in OFFICIAL_SKILL_VI["创建大纲"][0].lower()
    for forbidden in ("tác nhân", "Làm tự nhiên", "biên nhận", "chính văn", "chỉ-xem"):
        assert forbidden not in vi_all


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lang_tag", "expected_table"),
    [
        ("zh-TW", OFFICIAL_SKILL_ZH_TW),
        ("zh-Hant-HK", OFFICIAL_SKILL_ZH_TW),
        ("en-US", OFFICIAL_SKILL_EN),
        ("id-ID", OFFICIAL_SKILL_ID),
        ("pt-BR", OFFICIAL_SKILL_PT),
        ("es-MX", OFFICIAL_SKILL_ES),
        ("ja-JP", OFFICIAL_SKILL_JA),
        ("ko-KR", OFFICIAL_SKILL_KO),
        ("vi-VN", OFFICIAL_SKILL_VI),
        ("fr-FR", OFFICIAL_SKILL_EN),  # unsupported non-zh falls back to EN
    ],
)
def test_localized_skill_text_and_official_names_matching_all_locales(
    lang_tag: str,
    expected_table: dict[str, tuple[str, str]],
):
    for stored, (expected_name, expected_desc) in expected_table.items():
        name, desc = localized_skill_text(
            source="official",
            name=stored,
            description="原始简介",
            language=lang_tag,
        )
        assert name == expected_name
        assert desc == expected_desc

        matches = official_names_matching(expected_name, language=lang_tag)
        assert stored in matches

    # Searching "AI" in CJK/Korean locales should match 去AI味 without noisy English body hits like "detail".
    ai_matches = official_names_matching("AI", language=lang_tag)
    assert "去AI味" in ai_matches
    if lang_tag.startswith(("zh-TW", "zh-Hant", "ja", "ko")):
        assert "续写正文" not in ai_matches

    # Simplified Chinese keeps stored database strings untouched.
    zh_name, zh_desc = localized_skill_text(
        source="official",
        name="去AI味",
        description="原始简介",
        language="zh-CN",
    )
    assert (zh_name, zh_desc) == ("去AI味", "原始简介")


@pytest.mark.unit
def test_active_skill_lookup_and_name_keys_support_all_9_locales():
    skills = [
        ActiveSkill(
            id=f"official-{idx}",
            name=stored,
            description="desc",
            instructions="inst",
            source="added",
            public_source="official",
            has_custom_name=False,
        )
        for idx, stored in enumerate(OFFICIAL_SKILL_EN)
    ]

    for skill in skills:
        keys = _skill_name_keys(skill)
        assert skill.name.casefold() in keys
        for lang, table in OFFICIAL_SKILL_TRANSLATIONS_BY_LANG.items():
            loc_name = table[skill.name][0]
            assert loc_name.casefold() in keys
            matched = find_active_skill(skills, loc_name)
            assert matched is not None and matched.id == skill.id, f"Failed lookup for {lang}:{loc_name!r}"
            # Case-insensitive lookup
            matched_lower = find_active_skill(skills, loc_name.lower())
            assert matched_lower is not None and matched_lower.id == skill.id

    # Custom-renamed official skill does NOT get alias-matched by foreign display names.
    custom_renamed = ActiveSkill(
        id="official-custom",
        name="我的定制去AI味",
        description="desc",
        instructions="inst",
        source="added",
        public_source="official",
        has_custom_name=True,
    )
    assert find_active_skill([custom_renamed], "Khử mùi AI") is None
    assert find_active_skill([custom_renamed], "AI 문체 다듬기") is None


@pytest.mark.integration
@pytest.mark.parametrize(
    ("locale", "expected_name", "search_term"),
    [
        ("zh", "去AI味", "AI"),
        ("zh-TW", "去 AI 味", "去 AI 味"),
        ("en", "Remove AI Tone", "Remove AI"),
        ("id", "Hilangkan Gaya AI", "Hilangkan"),
        ("pt", "Humanizar Texto", "Humanizar"),
        ("es", "Humanizar texto", "Humanizar"),
        ("ja", "AIっぽさ除去", "AIっぽさ"),
        ("ko", "AI 문체 다듬기", "문체 다듬기"),
        ("vi", "Khử mùi AI", "Khử mùi"),
    ],
)
async def test_skills_and_public_skills_endpoints_localize_and_search_all_9_locales(
    client: AsyncClient,
    db_session: Session,
    locale: str,
    expected_name: str,
    search_term: str,
):
    _, headers = make_authed_user(db_session)
    skill = _seed_official_skill(db_session, "去AI味")
    _seed_official_skill(db_session, "续写正文")

    lang_headers = {**headers, "Accept-Language": locale}

    # 1. GET /api/v1/skills + search
    skills_resp = await client.get("/api/v1/skills", headers=lang_headers)
    assert skills_resp.status_code == 200
    by_id = {item["id"]: item for item in skills_resp.json()["skills"]}
    assert by_id[skill.id]["name"] == expected_name

    skills_search = await client.get(f"/api/v1/skills?search={search_term}", headers=lang_headers)
    assert skills_search.status_code == 200
    assert [item["id"] for item in skills_search.json()["skills"]] == [skill.id]

    # 2. GET /api/v1/skills/my-skills
    my_resp = await client.get("/api/v1/skills/my-skills", headers=lang_headers)
    assert my_resp.status_code == 200
    my_by_pub = {item["public_skill_id"]: item for item in my_resp.json()["added_skills"]}
    assert my_by_pub[skill.id]["name"] == expected_name

    # 3. GET /api/v1/public-skills + search + detail
    pub_list = await client.get(f"/api/v1/public-skills?search={search_term}", headers=lang_headers)
    assert pub_list.status_code == 200
    assert [item["id"] for item in pub_list.json()["skills"]] == [skill.id]
    assert pub_list.json()["skills"][0]["name"] == expected_name

    pub_detail = await client.get(f"/api/v1/public-skills/{skill.id}", headers=lang_headers)
    assert pub_detail.status_code == 200
    assert pub_detail.json()["name"] == expected_name


@pytest.mark.integration
async def test_authenticated_skills_endpoints_fall_back_to_stored_ui_language_without_accept_language(
    client: AsyncClient,
    db_session: Session,
):
    user, headers = make_authed_user(db_session)
    set_ui_language(db_session, user.id, "ko")
    db_session.commit()

    skill = _seed_official_skill(db_session, "去AI味")

    # No Accept-Language header: should resolve to stored account ui_language ("ko").
    assert (await client.get("/api/v1/skills", headers=headers)).json()["skills"][0]["name"] == "AI 문체 다듬기"
    assert (await client.get("/api/v1/skills/my-skills", headers=headers)).json()["added_skills"][0]["name"] == "AI 문체 다듬기"
    assert (await client.get("/api/v1/public-skills", headers=headers)).json()["skills"][0]["name"] == "AI 문체 다듬기"
    assert (await client.get(f"/api/v1/public-skills/{skill.id}", headers=headers)).json()["name"] == "AI 문체 다듬기"

    # PUT /api/v1/skills/{id} toggling official skill also resolves stored ui_language.
    toggled = await client.put(
        f"/api/v1/skills/{skill.id}",
        headers=headers,
        json={"is_active": False},
    )
    assert toggled.status_code == 200
    assert toggled.json()["name"] == "AI 문체 다듬기"

    # Explicit Accept-Language overrides stored preference.
    vi_detail = await client.get(
        f"/api/v1/public-skills/{skill.id}",
        headers={**headers, "Accept-Language": "vi-VN"},
    )
    assert vi_detail.status_code == 200
    assert vi_detail.json()["name"] == "Khử mùi AI"
