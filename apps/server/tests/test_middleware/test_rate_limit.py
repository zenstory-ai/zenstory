"""Tests for rate limit IP extraction, Beijing daily resets, concurrency locks, and Redis/memory backends."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier, BrokenBarrierError, Event
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import middleware.rate_limit as rate_limit_module
from middleware.rate_limit import (
    _rate_limit_store,
    check_rate_limit,
    get_client_ip,
    require_agent_rate_limit,
    require_user_beijing_daily_rate_limit,
    require_user_rate_limit,
)
from tests._factories import FakeRedis


def _build_request(*, headers: dict[str, str] | None = None, client_host: str = "127.0.0.1") -> Request:
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()],
            "client": (client_host, 12345),
            "server": ("testserver", 80),
        }
    )


@pytest.fixture(autouse=True)
def _clear_rate_limit_store(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "memory")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("RATE_LIMIT_REDIS_PREFIX", raising=False)
    monkeypatch.setattr(rate_limit_module, "_redis_retry_after_monotonic", 0.0)
    monkeypatch.setattr(rate_limit_module, "_rate_limit_last_prune_monotonic", 0.0)
    _rate_limit_store.clear()
    rate_limit_module._rate_limit_store_expirations.clear()
    yield
    _rate_limit_store.clear()
    rate_limit_module._rate_limit_store_expirations.clear()


@pytest.fixture
def _client_ip_env(monkeypatch):
    for var in ("TRUSTED_PROXY_HOPS", "CLIENT_IP_CLOUDFLARE", "CLOUDFLARE_IP_RANGES"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


@pytest.mark.unit
@pytest.mark.parametrize(
    ("env", "headers", "client_host", "expected"),
    [
        ({}, {"X-Real-IP": "198.51.100.8", "X-Forwarded-For": "203.0.113.1, 70.41.3.18"}, "10.0.0.9", "70.41.3.18"),
        ({}, {"X-Forwarded-For": "1.2.3.4, 198.51.100.9"}, "10.0.0.9", "198.51.100.9"),
        ({"TRUSTED_PROXY_HOPS": "2"}, {"X-Forwarded-For": "1.2.3.4, 198.51.100.9, 10.1.1.1"}, "10.0.0.9", "198.51.100.9"),
        ({"TRUSTED_PROXY_HOPS": "3"}, {"X-Forwarded-For": "198.51.100.9, 10.1.1.1"}, "10.0.0.9", "198.51.100.9"),
        ({"TRUSTED_PROXY_HOPS": "0"}, {"X-Forwarded-For": "198.51.100.9"}, "10.0.0.9", "10.0.0.9"),
        ({}, {}, "10.0.0.9", "10.0.0.9"),
        ({}, {}, "192.0.2.77", "192.0.2.77"),
        ({}, {"CF-Connecting-IP": "198.51.100.77", "X-Forwarded-For": "198.51.100.77, 172.70.1.2"}, "10.0.0.9", "198.51.100.77"),
        ({}, {"CF-Connecting-IP": "1.2.3.4", "X-Forwarded-For": "198.51.100.9"}, "10.0.0.9", "198.51.100.9"),
        ({"CLIENT_IP_CLOUDFLARE": "always"}, {"CF-Connecting-IP": "1.2.3.4", "X-Forwarded-For": "198.51.100.9"}, "10.0.0.9", "1.2.3.4"),
        ({"CLIENT_IP_CLOUDFLARE": "off"}, {"CF-Connecting-IP": "1.2.3.4", "X-Forwarded-For": "172.70.1.2"}, "10.0.0.9", "172.70.1.2"),
        ({}, {"X-Forwarded-For": "[2001:db8::1]"}, "10.0.0.9", "2001:db8::1"),
        ({}, {"X-Forwarded-For": "198.51.100.12:443"}, "10.0.0.9", "198.51.100.12"),
        ({}, {"X-Forwarded-For": "not-an-ip"}, "10.0.0.9", "10.0.0.9"),
    ],
)
def test_get_client_ip_resolution(_client_ip_env, env, headers, client_host, expected):
    for k, v in env.items():
        _client_ip_env.setenv(k, v)
    assert get_client_ip(_build_request(headers=headers, client_host=client_host)) == expected


@pytest.mark.unit
def test_check_rate_limit_ip_and_non_ip_scopes_and_header_spoof_guards():
    req = _build_request(headers={"X-Forwarded-For": "198.51.100.10"})
    assert check_rate_limit(req, "auth_login_ip", 1, 60) == (True, 0)
    assert check_rate_limit(req, "auth_login_ip", 1, 60) == (False, 0)

    r1 = _build_request(headers={"X-Forwarded-For": "198.51.100.11"})
    r2 = _build_request(headers={"X-Forwarded-For": "198.51.100.12"})
    assert check_rate_limit(r1, "auth_login_id:a@b.com", 1, 60, include_client_ip=False) == (True, 0)
    assert check_rate_limit(r2, "auth_login_id:a@b.com", 1, 60, include_client_ip=False) == (False, 0)

    enforce_user = require_user_rate_limit("agent_stream", 1, 60)
    user = SimpleNamespace(id="same-user")
    assert enforce_user(_build_request(headers={"X-Agent-API-Key": "aaaa-1"}), current_user=user) == 0
    with pytest.raises(HTTPException) as exc:
        enforce_user(_build_request(headers={"X-Agent-API-Key": "bbbb-2"}), current_user=user)
    assert exc.value.status_code == 429

    enforce_agent = require_agent_rate_limit("agent_read", 1, 60)
    ctx = (None, "same-user", SimpleNamespace(id="validated-key-id"))
    assert enforce_agent(_build_request(headers={"X-Agent-API-Key": "attacker-1"}), context=ctx) == 0
    with pytest.raises(HTTPException) as exc2:
        enforce_agent(_build_request(headers={"X-Agent-API-Key": "attacker-2"}), context=ctx)
    assert exc2.value.status_code == 429


@pytest.mark.unit
def test_beijing_daily_limit_midnight_reset_utc_midnight_idle_days_and_late_old_day(monkeypatch):
    enforce = require_user_beijing_daily_rate_limit("agent_suggest_daily", 1)
    user, req = SimpleNamespace(id="same-user"), _build_request()

    monkeypatch.setattr(rate_limit_module, "utcnow", lambda: datetime(2026, 10, 5, 15, 59, 59, tzinfo=UTC))
    assert enforce(req, current_user=user) == 0
    with pytest.raises(HTTPException):
        enforce(req, current_user=user)

    # 16:00 UTC == 00:00 Beijing resets; 00:00 UTC == 08:00 Beijing does NOT reset.
    monkeypatch.setattr(rate_limit_module, "utcnow", lambda: datetime(2026, 10, 5, 16, 0, 0, tzinfo=UTC))
    assert enforce(req, current_user=user) == 0
    assert set(_rate_limit_store) == {"agent_suggest_daily:user_same-user:beijing_day:2026-10-06"}

    monkeypatch.setattr(rate_limit_module, "utcnow", lambda: datetime(2026, 10, 6, 0, 0, 0, tzinfo=UTC))
    with pytest.raises(HTTPException):
        enforce(req, current_user=user)

    # Idle days skip cleanly with exact Retry-After to next Beijing midnight (10:00 UTC -> 16:00 UTC = 21600s).
    monkeypatch.setattr(rate_limit_module, "utcnow", lambda: datetime(2026, 10, 10, 10, 0, 0, tzinfo=UTC))
    assert enforce(req, current_user=user) == 0
    with pytest.raises(HTTPException) as exc:
        enforce(req, current_user=user)
    assert exc.value.headers == {"Retry-After": "21600"}

    # A late old-day request must preserve an already-populated newer-day bucket.
    _rate_limit_store.clear()
    old_key = "agent_suggest_daily:user_same-user:beijing_day:2026-10-05"
    new_key = "agent_suggest_daily:user_same-user:beijing_day:2026-10-06"
    _rate_limit_store[new_key] = [datetime(2026, 10, 5, 16, 0, tzinfo=UTC).timestamp()]
    monkeypatch.setattr(rate_limit_module, "utcnow", lambda: datetime(2026, 10, 5, 15, 59, 59, tzinfo=UTC))
    assert require_user_beijing_daily_rate_limit("agent_suggest_daily", 2)(req, current_user=user) == 1
    assert len(_rate_limit_store[old_key]) == 1 and len(_rate_limit_store[new_key]) == 1


@pytest.mark.unit
def test_beijing_daily_memory_limit_and_cleanup_concurrency_locks(monkeypatch):
    monkeypatch.setattr(rate_limit_module, "utcnow", lambda: datetime(2026, 10, 5, 16, 0, 0, tzinfo=UTC))
    user, req = SimpleNamespace(id="same-user"), _build_request()
    rate_key = "agent_suggest_daily:user_same-user:beijing_day:2026-10-06"
    barrier1 = Barrier(2)

    class _InterleavingBucket(list):
        def __len__(self):
            size = super().__len__()
            if size == 0:
                try:
                    barrier1.wait(timeout=0.1)
                except BrokenBarrierError:
                    pass
            return size

    _rate_limit_store[rate_key] = _InterleavingBucket()
    enforce1 = require_user_beijing_daily_rate_limit("agent_suggest_daily", 1)

    def _invoke():
        try:
            return "allowed", enforce1(req, current_user=user)
        except HTTPException:
            return "blocked", 0

    with ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(lambda _: _invoke(), range(2)))
    assert [s for s, _ in results].count("allowed") == 1 and [s for s, _ in results].count("blocked") == 1
    assert all(rem >= 0 for _, rem in results) and len(_rate_limit_store[rate_key]) == 1

    # Concurrent midnight cleanup + concurrent generic bucket insertion share one lock.
    stale_key = "agent_suggest_daily:user_same-user:beijing_day:2026-10-05"
    barrier2 = Barrier(2)

    class _CleanupStore(defaultdict):
        def __iter__(self):
            keys = list(super().keys())
            if stale_key in keys:
                try:
                    barrier2.wait(timeout=0.1)
                except BrokenBarrierError:
                    pass
            return iter(keys)

    store2 = _CleanupStore(list)
    store2[stale_key] = [1.0]
    monkeypatch.setattr(rate_limit_module, "_rate_limit_store", store2)
    enforce2 = require_user_beijing_daily_rate_limit("agent_suggest_daily", 2)
    with ThreadPoolExecutor(max_workers=2) as ex:
        res2 = list(ex.map(lambda _: enforce2(req, current_user=user), range(2)))
    assert sorted(res2) == [0, 1] and stale_key not in store2 and len(store2[rate_key]) == 2

    scan_started, generic_inserted = Event(), Event()

    class _MutationDetectingStore(defaultdict):
        def __missing__(self, key):
            val = super().__missing__(key)
            if key == "generic_concurrent":
                generic_inserted.set()
            return val

        def __iter__(self):
            keys = list(super().keys())
            scan_started.set()
            generic_inserted.wait(timeout=0.1)
            if list(super().keys()) != keys:
                raise RuntimeError("dictionary changed size during iteration")
            return iter(keys)

    store3 = _MutationDetectingStore(list)
    store3[stale_key] = [1.0]
    monkeypatch.setattr(rate_limit_module, "_rate_limit_store", store3)
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_daily = ex.submit(enforce2, req, current_user=user)
        assert scan_started.wait(timeout=1)
        f_generic = ex.submit(check_rate_limit, req, "generic_concurrent", 2, 60, include_client_ip=False)
        assert f_daily.result(timeout=1) == 1 and f_generic.result(timeout=1) == (True, 1)
    assert stale_key not in store3 and len(store3[rate_key]) == 1 and len(store3["generic_concurrent"]) == 1


@pytest.mark.unit
def test_redis_backend_daily_ttl_repair_prefix_and_fallback_cooldown(monkeypatch):
    fake_redis = FakeRedis()
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "redis")
    monkeypatch.setenv("REDIS_URL", "redis://example:6379/0")
    monkeypatch.setattr(rate_limit_module, "get_redis_client", lambda: fake_redis)

    # Beijing daily Redis key + midnight TTL + next-day rollover.
    enforce = require_user_beijing_daily_rate_limit("agent_suggest_daily", 1)
    user, req = SimpleNamespace(id="same-user"), _build_request()
    monkeypatch.setattr(rate_limit_module, "utcnow", lambda: datetime(2026, 10, 5, 15, 59, 30, tzinfo=UTC))
    assert enforce(req, current_user=user) == 0
    with pytest.raises(HTTPException) as exc:
        enforce(req, current_user=user)
    old_key = rate_limit_module._build_redis_rate_key("agent_suggest_daily:user_same-user:beijing_day:2026-10-05")
    assert fake_redis.ttls[old_key] == 30 and exc.value.headers == {"Retry-After": "30"}

    monkeypatch.setattr(rate_limit_module, "utcnow", lambda: datetime(2026, 10, 5, 16, 0, 0, tzinfo=UTC))
    assert enforce(req, current_user=user) == 0
    new_key = rate_limit_module._build_redis_rate_key("agent_suggest_daily:user_same-user:beijing_day:2026-10-06")
    assert fake_redis.ttls[new_key] == 86400 and _rate_limit_store == {}

    # Generic check_rate_limit uses Redis without touching memory store.
    req_ip = _build_request(headers={"X-Forwarded-For": "198.51.100.20"})
    assert check_rate_limit(req_ip, "auth_login_ip", 1, 60) == (True, 0)
    assert check_rate_limit(req_ip, "auth_login_ip", 1, 60) == (False, 0)
    assert _rate_limit_store == {}

    # Missing TTL repair on non-first requests.
    class _NoTTLRedis(FakeRedis):
        def __init__(self):
            super().__init__()
            self.expire_calls: list[tuple[str, int]] = []

        def expire(self, key: str, ttl: int) -> bool:
            self.expire_calls.append((key, ttl))
            return super().expire(key, ttl)

        def ttl(self, key: str) -> int:
            return -1

    no_ttl = _NoTTLRedis()
    monkeypatch.setattr(rate_limit_module, "get_redis_client", lambda: no_ttl)
    req40 = _build_request(headers={"X-Forwarded-For": "198.51.100.40"})
    assert check_rate_limit(req40, "auth_login_ip", 3, 60)[0] is True
    assert check_rate_limit(req40, "auth_login_ip", 3, 60)[0] is True
    assert len(no_ttl.expire_calls) >= 2

    # Custom prefix.
    monkeypatch.setenv("RATE_LIMIT_REDIS_PREFIX", "zenstory_rl")
    assert rate_limit_module._build_redis_rate_key("auth_login_ip:198.51.100.50") == "zenstory_rl:auth_login_ip:198.51.100.50"

    # Redis error fallback + auto cooldown skipping second attempt.
    calls = {"n": 0}

    def _boom():
        calls["n"] += 1
        raise RuntimeError("redis unavailable")

    monkeypatch.setenv("RATE_LIMIT_BACKEND", "auto")
    monkeypatch.setenv("RATE_LIMIT_REDIS_ERROR_COOLDOWN_SECONDS", "60")
    monkeypatch.setattr(rate_limit_module, "get_redis_client", _boom)
    req32 = _build_request(headers={"X-Forwarded-For": "198.51.100.32"})
    assert check_rate_limit(req32, "auth_login_ip", 2, 60) == (True, 1)
    assert check_rate_limit(req32, "auth_login_ip", 2, 60) == (True, 0)
    assert calls["n"] == 1

    # Auto mode with missing REDIS_URL never calls get_redis_client.
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr(rate_limit_module, "_redis_retry_after_monotonic", 0.0)
    monkeypatch.setattr(rate_limit_module, "get_redis_client", lambda: (_ for _ in ()).throw(AssertionError("unexpected")))
    req31 = _build_request(headers={"X-Forwarded-For": "198.51.100.31"})
    assert check_rate_limit(req31, "auth_login_ip", 1, 60) == (True, 0)
    assert check_rate_limit(req31, "auth_login_ip", 1, 60) == (False, 0)


@pytest.mark.unit
def test_memory_rate_limit_per_bucket_pruning_and_hard_cap_reclaim(monkeypatch):
    clock = {"wall": 1_000.0, "monotonic": 0.0}
    monkeypatch.setattr(rate_limit_module, "time", SimpleNamespace(time=lambda: clock["wall"], monotonic=lambda: clock["monotonic"]))
    monkeypatch.setattr(rate_limit_module, "_RATE_LIMIT_MEMORY_MAX_KEYS", 10, raising=False)
    monkeypatch.setattr(rate_limit_module, "_RATE_LIMIT_PRUNE_INTERVAL_SECONDS", 10.0, raising=False)

    assert check_rate_limit(_build_request(client_host="198.51.100.1"), "login", 5, 10) == (True, 4)
    assert check_rate_limit(_build_request(client_host="198.51.100.2"), "login", 5, 100) == (True, 4)
    clock.update(wall=1_011.0, monotonic=11.0)
    assert check_rate_limit(_build_request(client_host="198.51.100.3"), "login", 5, 60) == (True, 4)
    assert set(_rate_limit_store) == {"login:198.51.100.2", "login:198.51.100.3"}

    _rate_limit_store.clear()
    rate_limit_module._rate_limit_store_expirations.clear()
    clock.update(wall=2_000.0, monotonic=0.0)
    monkeypatch.setattr(rate_limit_module, "_RATE_LIMIT_MEMORY_MAX_KEYS", 32, raising=False)
    monkeypatch.setattr(rate_limit_module, "_rate_limit_last_prune_monotonic", 0.0, raising=False)
    for i in range(1, 33):
        assert check_rate_limit(_build_request(client_host=f"198.51.100.{i}"), "login", 2, 60) == (True, 1)
    overflow = _build_request(client_host="198.51.100.100")
    assert check_rate_limit(overflow, "login", 2, 60) == (False, 0) and "login:198.51.100.100" not in _rate_limit_store
    clock.update(wall=2_061.0, monotonic=11.0)
    assert check_rate_limit(overflow, "login", 2, 60) == (True, 1) and set(_rate_limit_store) == {"login:198.51.100.100"}


@pytest.mark.unit
def test_redis_rate_limit_lua_script_has_zero_client_memory_leak(monkeypatch):
    """Regression: stateless Script must never retain Redis clients via reference cycles."""
    import gc
    import weakref

    import redis

    import services.infra.redis_client as redis_client_mod

    # 1. Verify get_redis_client() reuses a singleton for the same ConnectionPool
    #    and rebuilds automatically if redis_pool is swapped.
    pool_a = redis.ConnectionPool(host="127.0.0.1", port=6379)
    pool_b = redis.ConnectionPool(host="127.0.0.1", port=6379)
    monkeypatch.setattr(redis_client_mod, "redis_pool", pool_a)
    c1 = redis_client_mod.get_redis_client()
    c2 = redis_client_mod.get_redis_client()
    assert c1 is c2
    monkeypatch.setattr(redis_client_mod, "redis_pool", pool_b)
    c3 = redis_client_mod.get_redis_client()
    assert c3 is not c1 and c3.connection_pool is pool_b

    # 2. Even if callers pass 500 distinct redis.Redis instances (e.g. non-singleton
    #    clients), _check_rate_limit_redis must execute via the stateless Script with
    #    zero retained references after GC.
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "redis")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    refs: list[weakref.ref] = []
    evalsha_calls = 0
    current: dict[str, object | None] = {"client": None}
    monkeypatch.setattr(rate_limit_module, "get_redis_client", lambda: current["client"])

    for idx in range(500):
        client = redis.Redis(connection_pool=pool_a)

        def _fake_evalsha(_sha, _numkeys, *_args):
            nonlocal evalsha_calls
            evalsha_calls += 1
            return 1

        client.evalsha = _fake_evalsha  # type: ignore[method-assign]
        refs.append(weakref.ref(client))
        current["client"] = client
        assert rate_limit_module._check_rate_limit_redis(f"leak:{idx}", 10, 60) == (True, 9)
        current["client"] = None
        del client

    gc.collect()
    alive = sum(1 for r in refs if r() is not None)
    assert evalsha_calls == 500
    assert alive == 0
