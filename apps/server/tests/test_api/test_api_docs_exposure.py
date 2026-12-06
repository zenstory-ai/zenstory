"""Regression tests ensuring Swagger/ReDoc/OpenAPI stay disabled in hosted environments."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main as app_main
from services.skill_md_service import SkillMdService


@pytest.mark.unit
@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, True),
        ({"ENVIRONMENT": "development"}, True),
        ({"ENVIRONMENT": "test"}, True),
        ({"ENVIRONMENT": "production"}, False),
        ({"ENVIRONMENT": "prod"}, False),
        ({"ENVIRONMENT": "staging"}, False),
        ({"RAILWAY_ENVIRONMENT": "production"}, False),
        ({"RAILWAY_ENVIRONMENT_NAME": "staging"}, False),
        ({"APP_ENV": "production"}, False),
        ({"ENVIRONMENT": "production", "ENABLE_API_DOCS": "true"}, True),
        ({"ENVIRONMENT": "staging", "ENABLE_API_DOCS": "1"}, True),
        ({"ENVIRONMENT": "development", "ENABLE_API_DOCS": "false"}, False),
        ({"ENVIRONMENT": "development", "ENABLE_API_DOCS": "0"}, False),
    ],
)
def test_is_api_docs_enabled_matrix(env: dict[str, str], expected: bool):
    assert app_main._is_api_docs_enabled(env) is expected


@pytest.mark.unit
def test_hosted_fastapi_kwargs_disable_docs_redoc_and_openapi():
    kwargs = app_main._fastapi_docs_kwargs({"ENVIRONMENT": "production"})
    assert kwargs == {"docs_url": None, "redoc_url": None, "openapi_url": None}

    hosted_app = FastAPI(title="hosted-check", **kwargs)
    client = TestClient(hosted_app)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


@pytest.mark.unit
def test_root_endpoint_hides_docs_field_when_disabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(app_main, "_API_DOCS_ENABLED", False)
    assert "docs" not in app_main.read_root()

    monkeypatch.setattr(app_main, "_API_DOCS_ENABLED", True)
    assert app_main.read_root()["docs"] == "/docs"


@pytest.mark.unit
def test_skill_md_does_not_point_to_api_swagger_docs():
    service = SkillMdService()
    expected_suffix = {
        "zh": "工作台文档：https://zenstory.ai/zh/workbench",
        "en": "workbench docs: https://zenstory.ai/workbench",
    }
    for lang, suffix in expected_suffix.items():
        content = service.generate_skill_md(lang=lang)
        assert "/docs" not in content
        assert content.strip().endswith(suffix)
