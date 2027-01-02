"""Tests for SkillMdService (env config, language dispatch, Agent Skills YAML spec, and CLI contract)."""

import os
from unittest.mock import patch

import pytest
import yaml

from services.skill_md_service import SkillMdService, skill_md_service

ALLOWED_TOP_LEVEL = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
REQUIRED_METADATA_KEYS = (
    "version",
    "api_base",
    "auth_method",
    "auth_header",
    "auth_prefix",
    "rate_limit",
    "triggers",
    "capabilities",
    "file_types",
)


def _parse_frontmatter(content: str) -> tuple[dict, str]:
    assert content.startswith("---\n")
    _, fm_raw, body = content.split("---\n", 2)
    return yaml.safe_load(fm_raw), body


@pytest.mark.unit
@pytest.mark.parametrize(
    ("env", "expected_version", "expected_base"),
    [
        ({}, "1.0.0", "https://api.zenstory.ai/api/v1"),
        ({"APP_VERSION": "2.5.0"}, "2.5.0", "https://api.zenstory.ai/api/v1"),
        ({"API_BASE_URL": "https://custom.api.com/v1"}, "1.0.0", "https://custom.api.com/v1"),
        (
            {"APP_VERSION": "3.0.0-beta+build.123", "API_BASE_URL": "https://api.example.com/测试"},
            "3.0.0-beta+build.123",
            "https://api.example.com/测试",
        ),
    ],
)
def test_initialization_and_env_propagation(env, expected_version, expected_base):
    with patch.dict(os.environ, env, clear=True):
        service = SkillMdService()
        assert (service.app_version, service.api_base) == (expected_version, expected_base)
        for lang in ("zh", "en"):
            content = service.generate_skill_md(lang=lang)
            fm, _ = _parse_frontmatter(content)
            assert fm["metadata"]["version"] == expected_version
            assert fm["metadata"]["api_base"] == expected_base
            assert expected_base in content


@pytest.mark.unit
@pytest.mark.parametrize("lang", ["zh", "zh-CN", "zh-TW", "", None])
def test_chinese_and_empty_languages_return_chinese(lang):
    content = SkillMdService().generate_skill_md(lang=lang)
    assert "小说写作" in content and "## 认证说明" in content


@pytest.mark.unit
@pytest.mark.parametrize("lang", ["en", "EN", "id", "ja", "fr"])
def test_non_chinese_languages_return_english(lang):
    content = SkillMdService().generate_skill_md(lang=lang)
    assert "## Authentication" in content and "## 认证说明" not in content


@pytest.mark.unit
@pytest.mark.parametrize("lang", ["zh", "en"])
def test_agent_skills_spec_and_document_contract(lang):
    content = SkillMdService().generate_skill_md(lang=lang)
    fm, body = _parse_frontmatter(content)

    assert set(fm) <= ALLOWED_TOP_LEVEL
    assert {"name", "description", "metadata"} <= set(fm)
    assert fm["name"] == "zenstory"
    assert isinstance(fm["description"], str) and 0 < len(fm["description"]) <= 1024 and "ZenStory" in fm["description"]

    metadata = fm["metadata"]
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in metadata.items())
    for key in REQUIRED_METADATA_KEYS:
        assert key in metadata
    assert metadata["auth_header"] == "X-Agent-API-Key"
    assert metadata["auth_prefix"] == "eg_"
    assert "read=2000/hour" in metadata["rate_limit"]
    assert "writing_context" in metadata["capabilities"]
    assert "ai_chat" not in metadata["capabilities"]
    for file_type in ("outline", "draft", "character", "lore", "material"):
        assert file_type in metadata["file_types"]

    # CLI guidance precedes raw HTTP authentication and never suggests passing keys on argv.
    assert "npx zenstory login\n" in body
    assert "npx zenstory login --key" not in body
    assert "Paste API key:" in body
    assert "npx zenstory skill install" in body
    assert ("重新生成" if lang == "zh" else "regenerate it") in body
    assert ("设置 → API 密钥" if lang == "zh" else "Settings → API Keys") in body
    assert ("设置 → Agent" if lang == "zh" else "Settings → Agent") not in body
    assert ("### 5. 关键词搜索" if lang == "zh" else "### 5. Keyword Search") in body
    assert ("语义搜索" if lang == "zh" else "Semantic Search") not in body
    auth_heading = "## 认证说明" if lang == "zh" else "## Authentication"
    assert body.index("npx zenstory login") < body.index(auth_heading)

    # Route table, error codes, and curl/JSON examples are present.
    assert "# ZenStory" in body
    assert "/api/v1/agent/projects" in body and "/api/v1/agent/files" in body
    assert "/api/v1/agent/projects/{project_id}/search" in body
    assert "AUTH_UNAUTHORIZED" in body and "NOT_FOUND" in body
    assert body.count("curl -X") >= 3 and '"title":' in body


@pytest.mark.unit
@pytest.mark.parametrize("lang", ["zh", "en"])
def test_self_hosted_login_command_carries_api_base(lang):
    with patch.dict(os.environ, {"API_BASE_URL": "https://zenstory.example.com/api/v1/"}):
        _, body = _parse_frontmatter(SkillMdService().generate_skill_md(lang=lang))
    assert "npx zenstory login --api-base https://zenstory.example.com/api/v1\n" in body


@pytest.mark.unit
def test_singleton_and_bilingual_structural_parity():
    assert isinstance(skill_md_service, SkillMdService)
    zh = skill_md_service.generate_skill_md(lang="zh")
    en = skill_md_service.generate_skill_md(lang="en")
    assert en == skill_md_service.generate_skill_md(lang="en")
    assert "小说写作" in zh and "Novel Writing" in en
    assert abs(zh.count("\n## ") - en.count("\n## ")) <= 1
