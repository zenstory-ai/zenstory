"""Tests for verification code generation, sending, validation, fail-closed Redis handling, and TTL helpers."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.messages import get_message
from services.features.verification_service import (
    generate_verification_code,
    get_code_ttl,
    get_remaining_cooldown,
    send_verification_code,
    verify_code,
)
from tests._factories import FakeRedis

_MOD = "services.features.verification_service"


def test_generate_verification_code_lengths_and_random_choice():
    assert len(code := generate_verification_code()) == 6 and code.isdigit()
    for length in (4, 6, 8, 10):
        c = generate_verification_code(length)
        assert len(c) == length and c.isdigit()

    with patch(f"{_MOD}.secrets.choice", side_effect=list("001234")) as choose:
        assert generate_verification_code(6) == "001234"
    assert choose.call_count == 6 and all(c.args == ("0123456789",) for c in choose.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["zh", "en"])
async def test_send_verification_code_success_and_language(language: str):
    email = "test@example.com"
    with (
        patch(f"{_MOD}.get_resend_cooldown_ttl", return_value=0) as m_cd,
        patch(f"{_MOD}.store_verification_code", return_value=True) as m_store,
        patch(f"{_MOD}.set_resend_cooldown", return_value=True) as m_set_cd,
        patch(f"{_MOD}.reset_verification_attempts", return_value=True) as m_reset,
        patch(f"{_MOD}.send_verification_email", new_callable=AsyncMock, return_value=True) as m_email,
    ):
        assert await send_verification_code(email, language=language) == (True, None)
        m_cd.assert_called_once_with(email)
        m_store.assert_called_once()
        m_set_cd.assert_called_once()
        m_reset.assert_called_once()
        assert m_email.call_args.kwargs["language"] == language


@pytest.mark.asyncio
async def test_send_verification_code_cooldown_storage_and_fail_closed_redis():
    email = "test@example.com"
    with patch(f"{_MOD}.get_resend_cooldown_ttl", return_value=45) as m_cd:
        assert await send_verification_code(email, language="zh") == (False, "验证码发送过于频繁,请在 45 秒后重试")
        m_cd.assert_called_once_with(email)

    with patch(f"{_MOD}.get_resend_cooldown_ttl", return_value=0), patch(f"{_MOD}.store_verification_code", return_value=False):
        ok, err = await send_verification_code(email, language="zh")
        assert ok is False and err and ("发送失败" in err or "failed" in err)

    with (
        patch("services.infra.redis_client.get_redis_client", side_effect=ConnectionError("redis down")),
        patch(f"{_MOD}.store_verification_code", return_value=True) as m_store,
        patch(f"{_MOD}.send_verification_email", new_callable=AsyncMock, return_value=True) as m_email,
    ):
        assert await send_verification_code("redis-down@example.com", language="zh") == (
            False,
            get_message("verification_send_failed", "zh"),
        )
        m_store.assert_not_called()
        m_email.assert_not_called()

    # Partial Redis failure after storing code cleans up and aborts before sending email.
    for fail_step, expect_del_cd in (("cooldown", False), ("attempts", True)):
        with (
            patch(f"{_MOD}.get_resend_cooldown_ttl", return_value=0),
            patch(f"{_MOD}.store_verification_code", return_value=True),
            patch(f"{_MOD}.set_resend_cooldown", return_value=(fail_step != "cooldown")),
            patch(f"{_MOD}.reset_verification_attempts", return_value=(fail_step != "attempts")),
            patch(f"{_MOD}.delete_verification_code", return_value=True) as m_del_code,
            patch(f"{_MOD}.delete_resend_cooldown", return_value=True) as m_del_cd,
            patch(f"{_MOD}.send_verification_email", new_callable=AsyncMock) as m_email,
        ):
            assert await send_verification_code("partial@example.com", language="zh") == (
                False,
                get_message("verification_send_failed", "zh"),
            )
            m_del_code.assert_called_once_with("partial@example.com")
            assert m_del_cd.call_count == (1 if expect_del_cd else 0)
            m_email.assert_not_called()


@pytest.mark.asyncio
async def test_send_verification_code_email_failure_clears_code_and_cooldown():
    email = "delivery-failed@example.com"
    fake_redis = FakeRedis()
    with (
        patch("services.infra.redis_client.get_redis_client", return_value=fake_redis),
        patch(f"{_MOD}.send_verification_email", new_callable=AsyncMock, return_value=False),
    ):
        ok, err = await send_verification_code(email, language="zh")
        assert ok is False and err and ("邮件" in err or "email" in err.lower())
        assert f"verification:{email}" not in fake_redis.store
        assert f"resend_cooldown:{email}" not in fake_redis.store


@pytest.mark.asyncio
async def test_verify_code_success_incorrect_lockout_missing_and_fail_closed():
    email = "test@example.com"
    with (
        patch(f"{_MOD}.get_verification_attempts", return_value=0),
        patch(f"{_MOD}.get_verification_code", return_value="123456"),
        patch(f"{_MOD}.consume_verification_code", return_value=True) as m_consume,
        patch(f"{_MOD}.reset_verification_attempts", return_value=True) as m_reset,
    ):
        assert await verify_code(email, "123456") == (True, None)
        m_consume.assert_called_once_with(email, "123456")
        m_reset.assert_called_once_with(email)

    with (
        patch(f"{_MOD}.get_verification_attempts") as m_att,
        patch(f"{_MOD}.get_verification_code", return_value="123456"),
        patch(f"{_MOD}.increment_verification_attempts") as m_inc,
    ):
        for attempt in range(5):
            m_att.return_value, m_inc.return_value = attempt, attempt + 1
            ok, err = await verify_code(email, "654321", language="zh")
            assert ok is False and err and "{" not in err
            if attempt == 0:
                assert err == "验证码错误,还剩 4 次尝试机会"
        # Concurrent wrong-code INCR pushing above max reports lockout, not generic error.
        m_att.return_value, m_inc.return_value = 4, 6
        assert await verify_code(email, "000000", language="zh") == (False, get_message("verification_too_many_attempts", "zh"))

    with patch(f"{_MOD}.get_verification_attempts", return_value=5):
        ok, err = await verify_code(email, "123456", language="zh")
        assert ok is False and err and ("次数过多" in err or "too many" in err.lower())

    for lang in ("zh", "en"):
        with patch(f"{_MOD}.get_verification_attempts", return_value=0), patch(f"{_MOD}.get_verification_code", return_value=None):
            ok, err = await verify_code(email, "123456", language=lang)
            assert ok is False and err
            if lang == "zh":
                assert "过期" in err or "不存在" in err

    expected_err = get_message("verification_verify_error", "zh")
    with patch(f"{_MOD}.get_verification_attempts", return_value=None), patch(f"{_MOD}.get_verification_code") as m_code:
        assert await verify_code(email, "123456", language="zh") == (False, expected_err)
        m_code.assert_not_called()
    with (
        patch(f"{_MOD}.get_verification_attempts", return_value=0),
        patch(f"{_MOD}.get_verification_code", return_value="123456"),
        patch(f"{_MOD}.increment_verification_attempts", return_value=None),
    ):
        assert await verify_code(email, "000000", language="zh") == (False, expected_err)


@pytest.mark.parametrize(
    ("fn", "ttl_return", "expected"),
    [
        (get_remaining_cooldown, 45, 45),
        (get_remaining_cooldown, -2, 0),
        (get_remaining_cooldown, -1, 0),
        (get_remaining_cooldown, RuntimeError("down"), 0),
        (get_code_ttl, 180, 180),
        (get_code_ttl, -2, 0),
        (get_code_ttl, RuntimeError("down"), 0),
    ],
)
def test_ttl_helpers(fn, ttl_return, expected: int):
    mock_client = MagicMock()
    if isinstance(ttl_return, Exception):
        mock_client.ttl.side_effect = ttl_return
    else:
        mock_client.ttl.return_value = ttl_return
    with patch("services.infra.redis_client.get_redis_client", return_value=mock_client):
        assert fn("test@example.com") == expected
