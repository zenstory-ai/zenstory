"""Unit tests for admin live upstream quota & balance inspection."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from agent.core import llm_failover, llm_providers
from services.usage import admin_upstream_quota_service as svc

NOW = datetime(2026, 12, 15, 6, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in list(svc.os.environ):
        if key.startswith(("MINIMAX_API_KEY", "MINIMAX_KEY_WEIGHT_", "MINIMAX_SECONDARY_", "MINIMAX_BASE_URL", "DEEPSEEK_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "minimax")
    monkeypatch.setenv("LLM_BACKUP_PROVIDER", "deepseek")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr(svc, "utcnow", lambda: NOW)
    llm_providers.reset_key_routing_state()
    llm_failover.reset_failover_state()
    yield
    llm_providers.reset_key_routing_state()
    llm_failover.reset_failover_state()


def _minimax_payload(
    *,
    weekly_remaining: int = 70,
    interval_remaining: int = 91,
    weekly_start_ms: int = 1_796_964_751_091,
    weekly_end_ms: int = 1_797_569_551_091,
    weekly_remains_ms: int = 253_370_953,
    interval_start_ms: int = 1_797_312_604_283,
    interval_end_ms: int = 1_797_330_604_283,
    interval_remains_ms: int = 14_424_145,
) -> dict:
    return {
        "model_remains": [
            {
                "model_name": "general",
                "start_time": interval_start_ms,
                "end_time": interval_end_ms,
                "remains_time": interval_remains_ms,
                "current_interval_status": 1,
                "current_interval_remaining_percent": interval_remaining,
                "weekly_start_time": weekly_start_ms,
                "weekly_end_time": weekly_end_ms,
                "weekly_remains_time": weekly_remains_ms,
                "current_weekly_status": 1,
                "current_weekly_remaining_percent": weekly_remaining,
            }
        ],
        "base_resp": {"status_code": 0, "status_msg": "success"},
    }


@pytest.mark.unit
def test_minimax_three_key_pool_and_official_deepseek_balance(monkeypatch):
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-mm-secret-1")
    monkeypatch.setenv("MINIMAX_SECONDARY_API_KEY", "sk-mm-secret-2")
    monkeypatch.setenv("MINIMAX_API_KEY_3", "sk-mm-secret-3")
    monkeypatch.setenv("MINIMAX_KEY_WEIGHT_1", "50")
    monkeypatch.setenv("MINIMAX_KEY_WEIGHT_2", "50")
    monkeypatch.setenv("MINIMAX_KEY_WEIGHT_3", "0")  # drained
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-official-secret")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    # Mark secondary as cooling down so we verify cooling_down propagation.
    providers = llm_providers.configured_providers(routing_key="cool-probe")
    sec_provider = next(
        p for p in [providers[0], *llm_providers.other_keys(providers[0])] if p.key_slot == "secondary"
    )
    llm_failover._with_store(lambda store: store.set(llm_failover._cooldown_key(sec_provider), "1", 300))

    seen_calls: list[tuple[str, str]] = []

    def fake_fetch(url: str, api_key: str, *, timeout_s: float = 8.0):
        seen_calls.append((url, api_key))
        if api_key == "sk-mm-secret-1":
            return _minimax_payload(weekly_remaining=70, interval_remaining=91)
        if api_key == "sk-mm-secret-2":
            return _minimax_payload(weekly_remaining=65, interval_remaining=93)
        if api_key == "sk-mm-secret-3":
            return _minimax_payload(weekly_remaining=100, interval_remaining=100)
        if api_key == "sk-ds-official-secret":
            return {
                "is_available": True,
                "balance_infos": [
                    {
                        "currency": "CNY",
                        "total_balance": "128.50",
                        "granted_balance": "0.00",
                        "topped_up_balance": "128.50",
                    }
                ],
            }
        raise AssertionError(f"unexpected call {url} / {api_key}")

    monkeypatch.setattr(svc, "_fetch_json", fake_fetch)
    result = svc.get_upstream_quotas()

    assert result["timezone"] == "Asia/Shanghai"
    assert result["primary_provider"] == "minimax"
    assert result["backup_provider"] == "deepseek"
    assert len(result["accounts"]) == 4

    primary, secondary, key3, ds = result["accounts"]
    assert primary["provider"] == "minimax"
    assert primary["key_slot"] == "primary"
    assert primary["role"] == "primary"
    assert primary["weight_percent"] == 50.0
    assert primary["active"] is True
    assert primary["cooling_down"] is False
    assert primary["status"] == "ok"
    weekly, interval = primary["windows"]
    assert weekly["window"] == "weekly"
    assert weekly["used_percent"] == 30
    assert weekly["remaining_percent"] == 70
    assert weekly["elapsed_percent"] == 58.1
    assert weekly["projected_used_percent"] == 51.6
    assert interval["window"] == "5h"
    assert interval["used_percent"] == 9
    assert interval["projected_used_percent"] is None

    assert secondary["cooling_down"] is True
    assert secondary["windows"][0]["used_percent"] == 35

    assert key3["key_slot"] == "key_3"
    assert key3["active"] is False
    assert key3["weight_percent"] == 0.0

    assert ds["provider"] == "deepseek"
    assert ds["role"] == "backup"
    assert ds["kind"] == "prepaid_balance"
    assert ds["status"] == "ok"
    assert ds["is_available"] is True
    assert ds["balances"] == [
        {
            "currency": "CNY",
            "total_balance": "128.50",
            "granted_balance": "0.00",
            "topped_up_balance": "128.50",
        }
    ]

    # Ensure no raw secret appears anywhere in the serialized response.
    serialized = str(result)
    for secret in ("sk-mm-secret-1", "sk-mm-secret-2", "sk-mm-secret-3", "sk-ds-official-secret"):
        assert secret not in serialized


@pytest.mark.unit
def test_deepseek_sharing_minimax_key_reports_shared_account_without_extra_fetch(monkeypatch):
    monkeypatch.setenv("MINIMAX_API_KEY", "shared-mm-key-value")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "shared-mm-key-value")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.minimaxi.com/v1")

    calls: list[str] = []

    def fake_fetch(url: str, api_key: str, *, timeout_s: float = 8.0):
        calls.append(url)
        return _minimax_payload()

    monkeypatch.setattr(svc, "_fetch_json", fake_fetch)
    result = svc.get_upstream_quotas()

    assert len(calls) == 1
    assert calls[0] == "https://api.minimaxi.com/v1/token_plan/remains"
    ds = next(acc for acc in result["accounts"] if acc["provider"] == "deepseek")
    assert ds["kind"] == "shared_account"
    assert ds["status"] == "shared"
    assert ds["shared_with_provider"] == "minimax"
    assert ds["shared_with_slot"] == "primary"


@pytest.mark.unit
def test_error_sanitization_strips_api_keys_and_low_elapsed_omits_projection(monkeypatch):
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-secret-abc123456789")
    monkeypatch.setenv("MINIMAX_SECONDARY_API_KEY", "sk-secret-second987654")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-custom-proxy-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://proxy.example.com/v1")

    def fake_fetch(url: str, api_key: str, *, timeout_s: float = 8.0):
        if api_key == "sk-secret-abc123456789":
            # Only 1% elapsed into the week -> projection must stay None.
            return _minimax_payload(
                weekly_remaining=98,
                weekly_start_ms=1_000_000_000_000,
                weekly_end_ms=1_000_604_800_000,
                weekly_remains_ms=598_752_000,
            )
        raise httpx.ConnectError(f"auth failed for Bearer {api_key} / sk-secret-second987654")

    monkeypatch.setattr(svc, "_fetch_json", fake_fetch)
    result = svc.get_upstream_quotas()

    primary, secondary, ds = result["accounts"]
    assert primary["windows"][0]["projected_used_percent"] is None
    assert secondary["status"] == "error"
    assert "sk-secret-second987654" not in (secondary["error"] or "")
    assert "[redacted]" in (secondary["error"] or "")
    assert ds["kind"] == "unsupported"
    assert ds["status"] == "unsupported"


@pytest.mark.unit
@pytest.mark.parametrize("host_url", ["https://evilminimaxi.com/v1", "https://evildeepseek.com/v1"])
def test_lookalike_hosts_are_rejected_as_unsupported(monkeypatch, host_url):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-lookalike-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", host_url)

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("must not call lookalike host")

    monkeypatch.setattr(svc, "_fetch_json", fail_if_called)
    result = svc.get_upstream_quotas()
    assert len(result["accounts"]) == 1
    assert result["accounts"][0]["status"] == "unsupported"
