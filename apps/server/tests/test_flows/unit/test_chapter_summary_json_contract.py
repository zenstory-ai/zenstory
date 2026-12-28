"""Wire-level JSON contract for chapter summaries and its safe failover boundary."""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import httpx2
import openai
import pytest

from agent.core import llm_failover, llm_providers
from core.error_codes import ErrorCode
from flows.atomic_tasks.summaries import chapter_summary_tasks as chapter_mod
from flows.utils.clients import llm as llm_mod
from flows.utils.decorators import prefect as prefect_decorators
from flows.utils.helpers.exceptions import LLMNonRetryableError, LLMOutputError, ValidationError


def _ok(content: str = '{"summary": "synthetic summary long enough for validation"}', *, model: str = "wire-model"):
    usage = SimpleNamespace(model_dump=lambda: {"prompt_tokens": 11, "completion_tokens": 7})
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=usage,
        model=model,
    )


class _SyncEndpoint:
    def __init__(self) -> None:
        self.script: list[object] = []
        self.calls: list[dict] = []

        def create(**kwargs):
            self.calls.append(kwargs)
            outcome = self.script.pop(0) if self.script else _ok()
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        self.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def _status_error(status_code: int) -> openai.InternalServerError:
    response = httpx.Response(status_code, request=httpx.Request("POST", "https://llm.test"))
    return openai.InternalServerError(f"status {status_code}", response=response, body=None)


def _configure(
    monkeypatch: pytest.MonkeyPatch,
    *,
    primary: str,
    primary_model: str,
    backup: str | None = None,
    backup_model: str | None = None,
) -> dict[str, _SyncEndpoint]:
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", primary)
    monkeypatch.setenv("LLM_PRIMARY_MODEL", primary_model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-deepseek")
    monkeypatch.setenv("MINIMAX_API_KEY", "synthetic-minimax")
    if backup is None:
        monkeypatch.delenv("LLM_BACKUP_PROVIDER", raising=False)
        monkeypatch.delenv("LLM_BACKUP_MODEL", raising=False)
    else:
        monkeypatch.setenv("LLM_BACKUP_PROVIDER", backup)
        monkeypatch.setenv("LLM_BACKUP_MODEL", backup_model or "")
    endpoints = {"primary": _SyncEndpoint(), "backup": _SyncEndpoint()}
    monkeypatch.setattr(
        llm_providers,
        "get_sync_client",
        lambda provider, **_kwargs: endpoints[provider.slot].client,
    )
    llm_failover.reset_failover_state()
    return endpoints


def _json_call(**kwargs):
    return llm_failover.create_chat_completion(
        call_site="material",
        messages=[{"role": "user", "content": "synthetic"}],
        response_format={"type": "json_object"},
        **kwargs,
    )


@contextmanager
def _fake_session():
    yield MagicMock()


@pytest.mark.unit
def test_chapter_summary_task_uses_low_reasoning_without_json_object_lock(monkeypatch):
    seen: dict = {}
    logger = MagicMock()
    response = llm_mod.LLMResponse(
        content='{"summary": "这是一个完全合成的章节摘要。它只用于验证任务不再通过 response_format 锁死 DeepSeek，而是使用低思考强度交由主模型路由与现有 JSON 修复校验处理。为了通过现有长度校验，这里补充一段无意义的测试文字。"}',
        usage={},
        model="test-model",
        finish_reason="stop",
    )

    monkeypatch.setattr(prefect_decorators, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_db_session", _fake_session)
    monkeypatch.setattr(chapter_mod, "create_chapter_summary_prompt", lambda: "return JSON")
    monkeypatch.setattr(
        chapter_mod.ChaptersService,
        "get_chapter_core_fields",
        lambda *_args: {"content": "synthetic chapter", "title": "title", "number": 1},
    )

    def call_material_llm(**kwargs):
        seen.update(kwargs)
        return response

    monkeypatch.setattr(chapter_mod, "call_material_llm", call_material_llm)
    monkeypatch.setattr(
        chapter_mod,
        "get_material_llm_client",
        lambda: llm_mod.MaterialLLMClient.__new__(llm_mod.MaterialLLMClient),
    )

    result = chapter_mod.generate_chapter_summary_task.fn(31)

    assert result["chapter_id"] == 31
    assert "response_format" not in seen
    assert seen["reasoning_effort"] == "low"


@pytest.mark.unit
def test_chapter_summary_routes_to_minimax_primary_and_fails_over_to_deepseek(monkeypatch):
    endpoints = _configure(
        monkeypatch,
        primary="minimax",
        primary_model="MiniMax-M3.1-Flash",
        backup="deepseek",
        backup_model="deepseek-flash",
    )
    valid_json = '{"summary": "这是一段用于验证章节摘要主用路由与备源切换的合成摘要内容，包含足够的长度以通过现有章节摘要数据校验器，没有任何真实作品正文。"}'
    endpoints["primary"].script = [_ok(content=valid_json, model="MiniMax-M3.1-Flash"), _status_error(503)]
    endpoints["backup"].script = [_ok(content=valid_json, model="deepseek-flash")]

    logger = MagicMock()
    monkeypatch.setattr(prefect_decorators, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_db_session", _fake_session)
    monkeypatch.setattr(chapter_mod, "create_chapter_summary_prompt", lambda: "return JSON")
    monkeypatch.setattr(
        chapter_mod.ChaptersService,
        "get_chapter_core_fields",
        lambda *_args: {"content": "synthetic chapter", "title": "title", "number": 1},
    )
    import flows.database_session as dbs
    import services.usage.llm_usage_service as usage_mod

    monkeypatch.setattr(dbs, "create_prefect_session", _fake_session)
    monkeypatch.setattr(usage_mod, "resolve_material_owner", lambda *_a, **_kw: ("user-1", 10))
    monkeypatch.setattr(llm_mod, "_trial_output_limit", lambda *_a, **_kw: None)
    monkeypatch.setattr(llm_mod, "_meter_material_call", MagicMock())
    client = llm_mod.MaterialLLMClient.__new__(llm_mod.MaterialLLMClient)
    client.max_tokens = 2048
    client.temperature = 0.2
    monkeypatch.setattr(llm_mod, "_material_llm_client", client)

    # 1) Normal call goes to MiniMax primary with reasoning_effort="low"
    res1 = chapter_mod.generate_chapter_summary_task.fn(31)
    assert res1["chapter_id"] == 31
    assert len(endpoints["primary"].calls) == 1
    assert endpoints["primary"].calls[0]["reasoning_effort"] == "low"
    assert "response_format" not in endpoints["primary"].calls[0]
    assert endpoints["backup"].calls == []

    # 2) Primary 503 fails over cleanly to DeepSeek backup
    res2 = chapter_mod.generate_chapter_summary_task.fn(32)
    assert res2["chapter_id"] == 32
    assert len(endpoints["backup"].calls) == 1
    assert endpoints["backup"].calls[0]["reasoning_effort"] == "low"


@pytest.mark.unit
def test_deepseek_json_request_reaches_sdk_unchanged(monkeypatch):
    endpoints = _configure(monkeypatch, primary="deepseek", primary_model="deepseek-flash")

    _response, provider = _json_call()

    assert provider.slot == "primary"
    assert endpoints["primary"].calls[0]["response_format"] == {"type": "json_object"}


@pytest.mark.unit
def test_json_request_skips_unsupported_primary_for_eligible_backup(monkeypatch):
    endpoints = _configure(
        monkeypatch,
        primary="minimax",
        primary_model="MiniMax-M3.1-Flash",
        backup="deepseek",
        backup_model="deepseek-flash",
    )

    _response, provider = _json_call()

    assert provider.slot == "backup"
    assert endpoints["primary"].calls == []
    assert endpoints["backup"].calls[0]["response_format"] == {"type": "json_object"}


@pytest.mark.unit
def test_json_request_does_not_fall_back_to_unsupported_backup(monkeypatch):
    endpoints = _configure(
        monkeypatch,
        primary="deepseek",
        primary_model="deepseek-flash",
        backup="minimax",
        backup_model="MiniMax-M3.1-Flash",
    )
    failure = _status_error(503)
    endpoints["primary"].script = [failure]

    with pytest.raises(openai.InternalServerError) as raised:
        _json_call()

    assert raised.value is failure
    assert endpoints["backup"].calls == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("primary", "primary_model"),
    [
        ("minimax", "MiniMax-M3.1-Flash"),
        ("deepseek", "unverified-deepseek-model"),
    ],
)
def test_json_request_fails_before_sdk_and_maps_to_fatal_material_error(
    monkeypatch,
    primary,
    primary_model,
):
    endpoints = _configure(monkeypatch, primary=primary, primary_model=primary_model)
    meter = MagicMock()
    monkeypatch.setattr(llm_mod, "_meter_material_call", meter)
    client = llm_mod.MaterialLLMClient.__new__(llm_mod.MaterialLLMClient)
    client.max_tokens = 100
    client.temperature = 0.2

    with pytest.raises(LLMNonRetryableError) as raised:
        client.chat_completion(
            [{"role": "user", "content": "synthetic"}],
            response_format={"type": "json_object"},
        )

    assert raised.value.error_code == ErrorCode.MATERIAL_LLM_UNAVAILABLE
    assert endpoints["primary"].calls == []
    meter.assert_not_called()


@pytest.mark.unit
def test_json_request_fails_over_between_two_eligible_slots(monkeypatch):
    endpoints = _configure(
        monkeypatch,
        primary="deepseek",
        primary_model="deepseek-flash",
        backup="deepseek",
        backup_model="deepseek-flash",
    )
    endpoints["primary"].script = [_status_error(503)]

    _response, provider = _json_call(max_tokens=87)

    assert provider.slot == "backup"
    assert endpoints["primary"].calls[0]["response_format"] == {"type": "json_object"}
    assert endpoints["backup"].calls[0]["response_format"] == {"type": "json_object"}
    assert endpoints["backup"].calls[0]["max_tokens"] == 87


@pytest.mark.unit
def test_non_json_requests_keep_original_provider_order(monkeypatch):
    endpoints = _configure(
        monkeypatch,
        primary="minimax",
        primary_model="MiniMax-M3.1-Flash",
        backup="deepseek",
        backup_model="deepseek-flash",
    )

    _response, provider = llm_failover.create_chat_completion(
        call_site="material",
        messages=[{"role": "user", "content": "synthetic"}],
    )

    assert provider.slot == "primary"
    assert "response_format" not in endpoints["primary"].calls[0]
    assert endpoints["backup"].calls == []


@pytest.mark.unit
def test_selected_backup_model_and_usage_are_metered_once(monkeypatch):
    endpoints = _configure(
        monkeypatch,
        primary="minimax",
        primary_model="MiniMax-M3.1-Flash",
        backup="deepseek",
        backup_model="deepseek-flash",
    )
    sdk_response = _ok(model="deepseek-wire-response")
    endpoints["backup"].script = [sdk_response]
    meter = MagicMock()
    monkeypatch.setattr(llm_mod, "_meter_material_call", meter)
    client = llm_mod.MaterialLLMClient.__new__(llm_mod.MaterialLLMClient)
    client.max_tokens = 100
    client.temperature = 0.2

    response = client.chat_completion(
        [{"role": "user", "content": "synthetic"}],
        response_format={"type": "json_object"},
    )

    assert response.model == "deepseek-wire-response"
    meter.assert_called_once()
    assert meter.call_args.kwargs["model"] == "deepseek-flash"
    assert meter.call_args.kwargs["usage"] is sdk_response.usage
    assert endpoints["primary"].calls == []


@pytest.mark.unit
def test_json_format_survives_real_sdk_serialization_and_budget_guard(monkeypatch):
    from services.usage import model_call_guard

    _configure(monkeypatch, primary="deepseek", primary_model="deepseek-flash")
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "synthetic-response",
                "object": "chat.completion",
                "created": 1,
                "model": "deepseek-flash",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": '{"summary":"synthetic"}'},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            },
        )

    reserve = MagicMock(return_value=None)
    settle = MagicMock()
    monkeypatch.setattr(model_call_guard, "reserve_model_call", reserve)
    monkeypatch.setattr(model_call_guard, "settle_model_call", settle)
    with openai.OpenAI(
        api_key="synthetic-only",
        base_url="https://llm.test/v1",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
    ) as sdk_client:
        monkeypatch.setattr(
            llm_providers,
            "get_sync_client",
            lambda *_args, **_kwargs: model_call_guard.install_sync_cost_guard(sdk_client),
        )
        response, _provider = _json_call()

    assert len(requests) == 1
    assert requests[0]["model"] == "deepseek-flash"
    assert requests[0]["response_format"] == {"type": "json_object"}
    reserve.assert_called_once()
    assert reserve.call_args.args[0]["response_format"] == {"type": "json_object"}
    settle.assert_called_once_with(None, response.usage)


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw_content",
    [
        "演出事故发生后，原定歌手无法登台，导演陈亭亭将备用伴唱苏阳推上台救场。苏阳提出改歌清唱并凭借实力赢得全场掌声，同时借此契机开启逆袭。",
        "```\n演出事故发生后，原定歌手无法登台，导演陈亭亭将备用伴唱苏阳推上台救场。苏阳提出改歌清唱并凭借实力赢得全场掌声，同时借此契机开启逆袭。\n```",
    ],
)
def test_chapter_summary_accepts_validated_plain_text_on_stop_without_leaking_content(
    monkeypatch,
    raw_content,
):
    logger = MagicMock()
    response = llm_mod.LLMResponse(
        content=raw_content,
        usage={},
        model="MiniMax-M3.1-Flash",
        finish_reason="stop",
    )
    monkeypatch.setattr(prefect_decorators, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_db_session", _fake_session)
    monkeypatch.setattr(chapter_mod, "create_chapter_summary_prompt", lambda: "return JSON")
    monkeypatch.setattr(
        chapter_mod.ChaptersService,
        "get_chapter_core_fields",
        lambda *_args: {"content": "synthetic chapter", "title": "title", "number": 1},
    )
    monkeypatch.setattr(chapter_mod, "call_material_llm", lambda **_kwargs: response)
    monkeypatch.setattr(
        chapter_mod,
        "get_material_llm_client",
        lambda: llm_mod.MaterialLLMClient.__new__(llm_mod.MaterialLLMClient),
    )

    result = chapter_mod.generate_chapter_summary_task.fn(41)

    assert result["chapter_id"] == 41
    assert "苏阳" in result["summary"]
    assert "```" not in result["summary"]
    logged = " ".join(str(call) for call in logger.warning.call_args_list)
    assert "苏阳" not in logged


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_content", "finish_reason"),
    [
        (
            "演出事故发生后，原定歌手无法登台，导演陈亭亭将备用伴唱苏阳推上台救场。苏阳提出改歌清唱并凭借实力赢得全场掌声，同时借此契机开启逆袭。",
            "length",
        ),
        ('{"summary": "malformed json without closing', "length"),
        ("太短的纯文本", "stop"),
        (
            "这是一段超过五十个字的异常输出文本，末尾夹杂了孤立的闭合花括号 }，不能被当成合法的纯文本章节摘要直接接收，以免把半残结构写进数据库。",
            "stop",
        ),
    ],
)
def test_chapter_summary_rejects_truncated_malformed_or_short_plain_text(
    monkeypatch,
    raw_content,
    finish_reason,
):
    logger = MagicMock()
    response = llm_mod.LLMResponse(
        content=raw_content,
        usage={},
        model="MiniMax-M3.1-Flash",
        finish_reason=finish_reason,
    )
    monkeypatch.setattr(prefect_decorators, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_db_session", _fake_session)
    monkeypatch.setattr(chapter_mod, "create_chapter_summary_prompt", lambda: "return JSON")
    monkeypatch.setattr(
        chapter_mod.ChaptersService,
        "get_chapter_core_fields",
        lambda *_args: {"content": "synthetic chapter", "title": "title", "number": 1},
    )
    monkeypatch.setattr(chapter_mod, "call_material_llm", lambda **_kwargs: response)
    monkeypatch.setattr(
        chapter_mod,
        "get_material_llm_client",
        lambda: llm_mod.MaterialLLMClient.__new__(llm_mod.MaterialLLMClient),
    )

    with pytest.raises(LLMOutputError):
        chapter_mod.generate_chapter_summary_task.fn(42)


def _summary_task_returning(
    monkeypatch, raw_content: str, *, finish_reason: str = "stop", chapter: str = "章" * 3000
) -> MagicMock:
    logger = MagicMock()
    response = llm_mod.LLMResponse(
        content=raw_content, usage={}, model="MiniMax-M3.1-Flash", finish_reason=finish_reason
    )
    monkeypatch.setattr(prefect_decorators, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_run_logger", lambda: logger)
    monkeypatch.setattr(chapter_mod, "get_db_session", _fake_session)
    monkeypatch.setattr(chapter_mod, "create_chapter_summary_prompt", lambda: "return JSON")
    monkeypatch.setattr(
        chapter_mod.ChaptersService,
        "get_chapter_core_fields",
        lambda *_args: {"content": chapter, "title": "title", "number": 1},
    )
    monkeypatch.setattr(chapter_mod, "call_material_llm", lambda **_kwargs: response)
    monkeypatch.setattr(
        chapter_mod,
        "get_material_llm_client",
        lambda: llm_mod.MaterialLLMClient.__new__(llm_mod.MaterialLLMClient),
    )
    return logger


@pytest.mark.unit
@pytest.mark.parametrize(("length", "warned"), [(500, False), (501, True), (2000, True)])
def test_chapter_summary_keeps_an_overlong_json_summary(monkeypatch, length, warned):
    summary = "摘" * length
    logger = _summary_task_returning(monkeypatch, json.dumps({"summary": summary}, ensure_ascii=False))

    result = chapter_mod.generate_chapter_summary_task.fn(43)

    assert result["summary"] == summary
    logged = " ".join(str(call) for call in logger.warning.call_args_list)
    assert (f"summary_length={length}" in logged) is warned
    assert "摘摘" not in logged


@pytest.mark.unit
def test_chapter_summary_rejects_a_runaway_json_summary(monkeypatch):
    _summary_task_returning(monkeypatch, json.dumps({"summary": "摘" * 2001}, ensure_ascii=False))

    with pytest.raises(ValidationError):
        chapter_mod.generate_chapter_summary_task.fn(44)


@pytest.mark.unit
def test_chapter_summary_keeps_the_stricter_limit_for_plain_text(monkeypatch):
    _summary_task_returning(monkeypatch, "摘" * 501)

    with pytest.raises(LLMOutputError):
        chapter_mod.generate_chapter_summary_task.fn(45)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("finish_reason", "chapter_length"),
    [("content_filter", 3000), ("stop", 800)],
    ids=["cut-off-reply", "echoed-chapter"],
)
def test_chapter_summary_over_the_soft_limit_must_be_complete_and_shorter_than_the_chapter(
    monkeypatch, finish_reason, chapter_length
):
    _summary_task_returning(
        monkeypatch,
        json.dumps({"summary": "摘" * 800}, ensure_ascii=False),
        finish_reason=finish_reason,
        chapter="章" * chapter_length,
    )

    with pytest.raises(ValidationError):
        chapter_mod.generate_chapter_summary_task.fn(46)
