"""Admin live upstream quota & balance inspection (MiniMax M Plan + DeepSeek balance).

Fetches live quota windows from MiniMax's ``/v1/token_plan/remains`` for every
slot in ``llm_providers.minimax_key_pool()`` and prepaid balance from DeepSeek's
``/user/balance`` (or detects when ``DEEPSEEK_BASE_URL`` routes through MiniMax
using a shared or separate MiniMax key).

Never exposes raw API keys, key prefixes/suffixes, or auth headers in responses
or error strings.
"""

from __future__ import annotations

import hmac
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from agent.core import llm_failover, llm_providers
from services.usage.pricing import BEIJING_TZ_NAME
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

UPSTREAM_QUOTA_CACHE_TTL_SECONDS = 60
UPSTREAM_QUOTA_TIMEOUT_S = 8.0
_MIN_ELAPSED_FRACTION_FOR_PROJECTION = 0.05
_SECRET_TOKEN_RE = re.compile(r"(?:sk-[A-Za-z0-9_\-]{8,}|eyJ[A-Za-z0-9_\-.]{16,}|Bearer\s+\S+)")


def utcnow() -> datetime:
    return datetime.now(UTC)


def _sanitize_error(message: str, secrets: list[str]) -> str:
    cleaned = message.strip()
    for secret in secrets:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = _SECRET_TOKEN_RE.sub("[redacted]", cleaned)
    return cleaned[:240]


def _minimax_remains_url(base_url: str | None) -> str:
    raw = (base_url or llm_providers.MINIMAX.default_base_url).strip()
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    scheme = parsed.scheme or "https"
    host = (parsed.netloc or "api.minimaxi.com").strip()
    if host.lower() in {"api.minimax.io", "minimax.io"}:
        host = "www.minimax.io"
    return f"{scheme}://{host}/v1/token_plan/remains"


def _deepseek_balance_url(base_url: str | None) -> str:
    raw = (base_url or llm_providers.DEEPSEEK.default_base_url).strip()
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    scheme = parsed.scheme or "https"
    host = (parsed.netloc or "api.deepseek.com").strip()
    return f"{scheme}://{host}/user/balance"


def _host_of(base_url: str | None, default_url: str) -> str:
    raw = (base_url or default_url).strip()
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    return (parsed.hostname or "").lower()


def _ms_to_utc(value: Any) -> datetime | None:
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    return datetime.fromtimestamp(value / 1000.0, tz=UTC)


def _clamp_percent(value: Any) -> int | None:
    if not isinstance(value, (int, float)):
        return None
    return max(0, min(100, int(round(value))))


def _build_window_snapshot(
    window: str,
    *,
    status: Any,
    remaining_percent: Any,
    start_ms: Any,
    end_ms: Any,
    remains_ms: Any,
    include_projection: bool,
) -> dict[str, Any]:
    rem_pct = _clamp_percent(remaining_percent)
    used_pct = (100 - rem_pct) if rem_pct is not None else None
    starts_at = _ms_to_utc(start_ms)
    resets_at = _ms_to_utc(end_ms)
    remains_seconds = (
        max(0, int(remains_ms // 1000)) if isinstance(remains_ms, (int, float)) and remains_ms >= 0 else None
    )

    elapsed_percent: float | None = None
    projected_used_percent: float | None = None
    if (
        isinstance(start_ms, (int, float))
        and isinstance(end_ms, (int, float))
        and end_ms > start_ms
        and isinstance(remains_ms, (int, float))
    ):
        total_ms = float(end_ms - start_ms)
        elapsed_ms = max(0.0, min(total_ms, total_ms - float(remains_ms)))
        elapsed_fraction = elapsed_ms / total_ms
        elapsed_percent = round(elapsed_fraction * 100.0, 1)
        if (
            include_projection
            and used_pct is not None
            and elapsed_fraction >= _MIN_ELAPSED_FRACTION_FOR_PROJECTION
        ):
            projected_used_percent = round(used_pct / elapsed_fraction, 1)

    return {
        "window": window,
        "status": int(status) if isinstance(status, int) else None,
        "used_percent": used_pct,
        "remaining_percent": rem_pct,
        "starts_at": starts_at.isoformat() if starts_at else None,
        "resets_at": resets_at.isoformat() if resets_at else None,
        "remains_seconds": remains_seconds,
        "elapsed_percent": elapsed_percent,
        "projected_used_percent": projected_used_percent,
    }


def _fetch_json(url: str, api_key: str, *, timeout_s: float = UPSTREAM_QUOTA_TIMEOUT_S) -> dict[str, Any]:
    with httpx.Client(timeout=timeout_s) as client:
        resp = client.get(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("Unexpected non-object JSON payload")
        return payload


def _parse_minimax_remains(payload: dict[str, Any], secrets: list[str]) -> tuple[str, list[dict[str, Any]], str | None]:
    base_resp = payload.get("base_resp")
    if isinstance(base_resp, dict):
        code = base_resp.get("status_code")
        if code not in (None, 0):
            msg = _sanitize_error(str(base_resp.get("status_msg") or "upstream error"), secrets)
            return "error", [], f"MiniMax status {code}: {msg}"

    remains = payload.get("model_remains")
    if not isinstance(remains, list) or not remains:
        return "error", [], "MiniMax response missing model_remains"

    entry = next(
        (item for item in remains if isinstance(item, dict) and item.get("model_name") == "general"),
        remains[0],
    )
    if not isinstance(entry, dict):
        return "error", [], "Invalid model_remains entry"

    windows = [
        _build_window_snapshot(
            "weekly",
            status=entry.get("current_weekly_status"),
            remaining_percent=entry.get("current_weekly_remaining_percent"),
            start_ms=entry.get("weekly_start_time"),
            end_ms=entry.get("weekly_end_time"),
            remains_ms=entry.get("weekly_remains_time"),
            include_projection=True,
        ),
        _build_window_snapshot(
            "5h",
            status=entry.get("current_interval_status"),
            remaining_percent=entry.get("current_interval_remaining_percent"),
            start_ms=entry.get("start_time"),
            end_ms=entry.get("end_time"),
            remains_ms=entry.get("remains_time"),
            include_projection=False,
        ),
    ]
    return "ok", windows, None


def _parse_deepseek_balance(payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]], bool | None, str | None]:
    raw_infos = payload.get("balance_infos")
    if not isinstance(raw_infos, list):
        return "error", [], None, "DeepSeek response missing balance_infos"
    balances: list[dict[str, Any]] = []
    for item in raw_infos:
        if not isinstance(item, dict):
            continue
        currency = str(item.get("currency") or "").strip()
        total = str(item.get("total_balance") or "").strip()
        if not currency or not total:
            continue
        granted = item.get("granted_balance")
        topped_up = item.get("topped_up_balance")
        balances.append(
            {
                "currency": currency,
                "total_balance": total,
                "granted_balance": str(granted).strip() if granted is not None else None,
                "topped_up_balance": str(topped_up).strip() if topped_up is not None else None,
            }
        )
    is_available = payload.get("is_available")
    return "ok", balances, bool(is_available) if isinstance(is_available, bool) else None, None


def _role_for(provider_name: str, primary_provider: str, backup_provider: str | None) -> str:
    if provider_name == primary_provider:
        return "primary"
    if backup_provider and provider_name == backup_provider:
        return "backup"
    return "standby"


def _fetch_minimax_account(
    *,
    provider_name: str,
    role: str,
    key_slot: str,
    env_name: str,
    api_key: str,
    weight: int | None,
    weight_percent: float | None,
    active: bool,
    cooling_down: bool,
    remains_url: str,
    secrets: list[str],
) -> dict[str, Any]:
    base = {
        "provider": provider_name,
        "role": role,
        "key_slot": key_slot,
        "env_name": env_name,
        "weight": weight,
        "weight_percent": weight_percent,
        "active": active,
        "cooling_down": cooling_down,
        "kind": "windowed_plan",
        "status": "ok",
        "shared_with_provider": None,
        "shared_with_slot": None,
        "windows": [],
        "balances": [],
        "is_available": None,
        "error": None,
    }
    try:
        payload = _fetch_json(remains_url, api_key)
        status, windows, err = _parse_minimax_remains(payload, secrets)
        base["status"] = status
        base["windows"] = windows
        base["error"] = err
    except httpx.HTTPStatusError as exc:
        base["status"] = "error"
        base["error"] = _sanitize_error(f"HTTP {exc.response.status_code}", secrets)
        log_with_context(
            logger,
            30,
            "Admin upstream quota fetch failed",
            provider=provider_name,
            key_slot=key_slot,
            status_code=exc.response.status_code,
        )
    except Exception as exc:  # noqa: BLE001 - admin diagnostics must fail soft per account
        base["status"] = "error"
        base["error"] = _sanitize_error(f"{type(exc).__name__}: {exc}", secrets)
        log_with_context(
            logger,
            30,
            "Admin upstream quota fetch failed",
            provider=provider_name,
            key_slot=key_slot,
            error_type=type(exc).__name__,
        )
    return base


def _fetch_deepseek_balance_account(
    *,
    role: str,
    api_key: str,
    balance_url: str,
    secrets: list[str],
) -> dict[str, Any]:
    base = {
        "provider": "deepseek",
        "role": role,
        "key_slot": llm_providers.KEY_SLOT_PRIMARY,
        "env_name": llm_providers.DEEPSEEK.api_key_env,
        "weight": None,
        "weight_percent": None,
        "active": True,
        "cooling_down": False,
        "kind": "prepaid_balance",
        "status": "ok",
        "shared_with_provider": None,
        "shared_with_slot": None,
        "windows": [],
        "balances": [],
        "is_available": None,
        "error": None,
    }
    try:
        payload = _fetch_json(balance_url, api_key)
        status, balances, is_available, err = _parse_deepseek_balance(payload)
        base["status"] = status
        base["balances"] = balances
        base["is_available"] = is_available
        base["error"] = err
    except httpx.HTTPStatusError as exc:
        base["status"] = "error"
        base["error"] = _sanitize_error(f"HTTP {exc.response.status_code}", secrets)
        log_with_context(
            logger,
            30,
            "Admin upstream balance fetch failed",
            provider="deepseek",
            status_code=exc.response.status_code,
        )
    except Exception as exc:  # noqa: BLE001 - admin diagnostics must fail soft per account
        base["status"] = "error"
        base["error"] = _sanitize_error(f"{type(exc).__name__}: {exc}", secrets)
        log_with_context(
            logger,
            30,
            "Admin upstream balance fetch failed",
            provider="deepseek",
            error_type=type(exc).__name__,
        )
    return base


def get_upstream_quotas() -> dict[str, Any]:
    """Fetch live quota/balance snapshots for all configured MiniMax and DeepSeek credentials."""
    primary_provider = (os.getenv("LLM_PRIMARY_PROVIDER") or llm_providers.DEEPSEEK.name).strip().lower()
    backup_raw = (os.getenv("LLM_BACKUP_PROVIDER") or "").strip().lower()
    backup_provider = backup_raw or None

    mm_pool = llm_providers.minimax_key_pool()
    ds_key = (os.getenv(llm_providers.DEEPSEEK.api_key_env) or "").strip()
    secrets = [entry.api_key for entry in mm_pool] + ([ds_key] if ds_key else [])

    cooling_slots = llm_failover.cooling_key_slots(
        llm_providers.MINIMAX.name, [entry.slot for entry in mm_pool]
    )
    total_active_weight = sum(entry.weight for entry in mm_pool if entry.weight > 0)
    mm_remains_url = _minimax_remains_url(os.getenv(llm_providers.MINIMAX.base_url_env))
    mm_role = _role_for(llm_providers.MINIMAX.name, primary_provider, backup_provider)
    ds_role = _role_for(llm_providers.DEEPSEEK.name, primary_provider, backup_provider)

    tasks: list[tuple[int, Any]] = []
    results: dict[int, dict[str, Any]] = {}
    order = 0

    for entry in mm_pool:
        active = entry.weight > 0
        weight_pct = (
            round(entry.weight / total_active_weight * 100.0, 1)
            if active and total_active_weight > 0
            else 0.0
        )
        idx = order
        order += 1
        tasks.append(
            (
                idx,
                lambda e=entry, act=active, wp=weight_pct: _fetch_minimax_account(
                    provider_name="minimax",
                    role=mm_role,
                    key_slot=e.slot,
                    env_name=e.env_name,
                    api_key=e.api_key,
                    weight=e.weight,
                    weight_percent=wp,
                    active=act,
                    cooling_down=e.slot in cooling_slots,
                    remains_url=mm_remains_url,
                    secrets=secrets,
                ),
            )
        )

    if ds_key:
        ds_base_url = os.getenv(llm_providers.DEEPSEEK.base_url_env)
        ds_host = _host_of(ds_base_url, llm_providers.DEEPSEEK.default_base_url)
        idx = order
        order += 1
        if ds_host.endswith("minimaxi.com") or ds_host.endswith("minimax.io"):
            shared_entry = next(
                (e for e in mm_pool if hmac.compare_digest(e.api_key, ds_key)),
                None,
            )
            if shared_entry is not None:
                results[idx] = {
                    "provider": "deepseek",
                    "role": ds_role,
                    "key_slot": llm_providers.KEY_SLOT_PRIMARY,
                    "env_name": llm_providers.DEEPSEEK.api_key_env,
                    "weight": None,
                    "weight_percent": None,
                    "active": True,
                    "cooling_down": shared_entry.slot in cooling_slots,
                    "kind": "shared_account",
                    "status": "shared",
                    "shared_with_provider": "minimax",
                    "shared_with_slot": shared_entry.slot,
                    "windows": [],
                    "balances": [],
                    "is_available": None,
                    "error": None,
                }
            else:
                ds_mm_remains_url = _minimax_remains_url(ds_base_url)
                tasks.append(
                    (
                        idx,
                        lambda url=ds_mm_remains_url: _fetch_minimax_account(
                            provider_name="deepseek",
                            role=ds_role,
                            key_slot=llm_providers.KEY_SLOT_PRIMARY,
                            env_name=llm_providers.DEEPSEEK.api_key_env,
                            api_key=ds_key,
                            weight=None,
                            weight_percent=None,
                            active=True,
                            cooling_down=False,
                            remains_url=url,
                            secrets=secrets,
                        ),
                    )
                )
        elif ds_host.endswith("deepseek.com"):
            ds_balance_url = _deepseek_balance_url(ds_base_url)
            tasks.append(
                (
                    idx,
                    lambda url=ds_balance_url: _fetch_deepseek_balance_account(
                        role=ds_role,
                        api_key=ds_key,
                        balance_url=url,
                        secrets=secrets,
                    ),
                )
            )
        else:
            results[idx] = {
                "provider": "deepseek",
                "role": ds_role,
                "key_slot": llm_providers.KEY_SLOT_PRIMARY,
                "env_name": llm_providers.DEEPSEEK.api_key_env,
                "weight": None,
                "weight_percent": None,
                "active": True,
                "cooling_down": False,
                "kind": "unsupported",
                "status": "unsupported",
                "shared_with_provider": None,
                "shared_with_slot": None,
                "windows": [],
                "balances": [],
                "is_available": None,
                "error": None,
            }

    if tasks:
        max_workers = min(8, len(tasks))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [(idx, executor.submit(fn)) for idx, fn in tasks]
            for idx, fut in futures:
                results[idx] = fut.result()

    accounts = [results[i] for i in range(order)]
    return {
        "fetched_at": utcnow().isoformat(),
        "timezone": BEIJING_TZ_NAME,
        "primary_provider": primary_provider,
        "backup_provider": backup_provider,
        "accounts": accounts,
    }
