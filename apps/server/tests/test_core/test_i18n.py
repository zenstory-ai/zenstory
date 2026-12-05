"""Tests for Accept-Language parsing and unified fallback behavior."""

import pytest

from api.materials.helpers import _resolve_lang
from core.i18n import get_accept_language, resolve_accept_language
from services.project_service import resolve_template_lang


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "zh"),
        ("", "zh"),
        ("   ", "zh"),
        ("zh-CN,zh;q=0.9,en;q=0.8", "zh"),
        ("zh-TW", "zh-TW"),
        ("zh-HK,zh;q=0.8", "zh-TW"),
        ("en-US,en;q=0.9", "en"),
        ("fr-FR,zh-CN;q=0.8", "zh"),
        ("fr-FR,fr;q=0.9", "en"),
        ("ja", "ja"),
        ("id-ID,en;q=0.8", "id"),
        ("pt-BR,pt;q=0.9", "pt"),
        ("ru-RU,ru;q=0.9", "en"),
        ("ko-KR,ko;q=0.9", "ko"),
        ("vi-VN,vi;q=0.9", "vi"),
        ("de-DE,es;q=0.8", "es"),
        ("de-DE,nl;q=0.9", "en"),
        ("sv-SE", "en"),
    ],
)
def test_accept_language_resolution_is_unified(header: str | None, expected: str):
    assert resolve_accept_language(header) == expected
    assert get_accept_language(header) == expected
    assert resolve_template_lang(header) == expected
    assert _resolve_lang(header) == expected
