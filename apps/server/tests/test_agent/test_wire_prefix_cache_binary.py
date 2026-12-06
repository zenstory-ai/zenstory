"""Unit tests for binary Redis client and raw-gzip ``zsgz2:`` wire_prefix_cache."""

from __future__ import annotations

import base64
import gzip
import json
import os

import pytest
import redis

from agent.loop import wire_prefix_cache
from services.infra import redis_client as redis_client_mod


class _FakeBinaryRedis:
    """In-memory binary Redis stand-in (decode_responses=False) storing raw bytes."""

    decode_responses = False

    def __init__(self) -> None:
        self.store: dict[str, tuple[bytes, int]] = {}
        self.deleted_keys: list[str] = []

    def get(self, key: str) -> bytes | None:
        entry = self.store.get(key)
        return entry[0] if entry is not None else None

    def setex(self, key: str, ttl: int, value: bytes | str) -> bool:
        raw = value.encode("utf-8") if isinstance(value, str) else bytes(value)
        self.store[key] = (raw, ttl)
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            self.deleted_keys.append(key)
            if self.store.pop(key, None) is not None:
                removed += 1
        return removed


@pytest.fixture
def fake_binary_redis(monkeypatch):
    client = _FakeBinaryRedis()
    monkeypatch.setenv("REDIS_URL", "redis://fake-binary-wire-prefix/0")
    monkeypatch.setattr(wire_prefix_cache, "get_binary_redis_client", lambda: client)
    wire_prefix_cache.reset_wire_prefix_cache_state()
    yield client
    wire_prefix_cache.reset_wire_prefix_cache_state()


def _sample_items() -> list[dict]:
    return [
        {"role": "user", "content": "<turn_context>焦点文件：第一章</turn_context>\n\n续写第一章"},
        {
            "id": "call-item-1",
            "type": "function_call",
            "call_id": "call_001",
            "name": "read_files",
            "arguments": '{"ids": ["file-1"]}',
        },
        {
            "type": "function_call_output",
            "call_id": "call_001",
            "output": json.dumps({"status": "success", "content": "雾夜港口钟声响起。" * 200}, ensure_ascii=False),
        },
        {
            "id": "rs-1",
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "衔接上一章伏笔"}],
            "encrypted_content": base64.b64encode(os.urandom(16_384)).decode("ascii"),
        },
        {
            "id": "msg-1",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "已完成第一章续写。", "annotations": []}],
        },
    ]


@pytest.mark.unit
def test_get_binary_redis_client_lazy_singleton_and_pool_config(monkeypatch):
    monkeypatch.setattr(redis_client_mod, "binary_redis_pool", None)
    monkeypatch.setattr(redis_client_mod, "_binary_redis_client", None)

    c1 = redis_client_mod.get_binary_redis_client()
    c2 = redis_client_mod.get_binary_redis_client()
    assert c1 is c2
    assert c1.connection_pool is redis_client_mod.binary_redis_pool
    assert c1.connection_pool.connection_kwargs["decode_responses"] is False
    assert (
        c1.connection_pool.connection_kwargs["socket_connect_timeout"]
        == redis_client_mod.REDIS_SOCKET_CONNECT_TIMEOUT
    )
    assert (
        c1.connection_pool.connection_kwargs["socket_timeout"]
        == redis_client_mod.REDIS_SOCKET_TIMEOUT
    )
    assert (
        c1.connection_pool.connection_kwargs["health_check_interval"]
        == redis_client_mod.REDIS_HEALTH_CHECK_INTERVAL
    )

    # Replacing binary_redis_pool rebuilds the client automatically
    replacement_pool = redis.ConnectionPool.from_url(
        redis_client_mod.REDIS_URL,
        **redis_client_mod._BINARY_REDIS_POOL_KWARGS,
    )
    monkeypatch.setattr(redis_client_mod, "binary_redis_pool", replacement_pool)
    c3 = redis_client_mod.get_binary_redis_client()
    assert c3 is not c1
    assert c3.connection_pool is replacement_pool


@pytest.mark.unit
def test_binary_zsgz2_round_trip_and_byte_savings(fake_binary_redis):
    items = _sample_items()
    history_meta = {"last_prompt_tokens": 42000, "compacted": False}
    fingerprints = {"project_files": "abc123"}

    stored = wire_prefix_cache.store_wire_prefix(
        session_id="sess-bin-1",
        project_id="proj-1",
        user_id="user-1",
        last_assistant_message_id="msg-20",
        system_prompt="static system prompt",
        provider_key="minimax:MiniMax-M3.1-Flash:primary:responses",
        items=items,
        history_meta=history_meta,
        context_fingerprints=fingerprints,
        ttl_seconds=1200,
    )
    assert stored is True

    raw_bytes, ttl = fake_binary_redis.store["agent:wire_prefix:sess-bin-1"]
    assert ttl == 1200
    assert isinstance(raw_bytes, bytes)
    assert raw_bytes.startswith(wire_prefix_cache.WIRE_PREFIX_CACHE_BINARY_GZIP_PREFIX)

    # Verify raw gzip immediately follows b"zsgz2:" without Base64 encoding
    gzip_payload = raw_bytes[len(wire_prefix_cache.WIRE_PREFIX_CACHE_BINARY_GZIP_PREFIX) :]
    assert gzip_payload.startswith(b"\x1f\x8b")
    envelope = json.loads(gzip.decompress(gzip_payload).decode("utf-8"))
    assert envelope["items"] == items

    # Measure byte savings vs legacy Base64 zsgz1: encoding of the exact same envelope
    legacy_encoded, legacy_bytes, _raw = wire_prefix_cache._encode_wire_prefix_payload(
        envelope, binary=False
    )
    assert isinstance(legacy_encoded, str)
    assert legacy_encoded.startswith(wire_prefix_cache.WIRE_PREFIX_CACHE_GZIP_PREFIX)
    binary_bytes = len(raw_bytes)
    assert binary_bytes < legacy_bytes * 0.76, (
        f"Expected ~25% reduction eliminating Base64 overhead, got binary={binary_bytes} vs legacy={legacy_bytes}"
    )

    # Round-trip load
    entry = wire_prefix_cache.load_wire_prefix_entry(
        session_id="sess-bin-1",
        project_id="proj-1",
        user_id="user-1",
        last_message_id="msg-20",
        system_prompt="static system prompt",
        provider_key="minimax:MiniMax-M3.1-Flash:primary:responses",
    )
    assert entry is not None
    assert entry.items == items
    assert entry.history_meta == history_meta
    assert entry.context_fingerprints == fingerprints


@pytest.mark.unit
def test_binary_reader_transparently_reads_legacy_zsgz1_and_plain_json_and_rejects_corrupt(
    fake_binary_redis,
):
    items = _sample_items()
    envelope = {
        "schema_version": wire_prefix_cache.WIRE_PREFIX_CACHE_SCHEMA_VERSION,
        "project_id": "proj-1",
        "user_id": "user-1",
        "last_assistant_message_id": "msg-legacy",
        "system_prompt_sha256": wire_prefix_cache.system_prompt_sha256("sys"),
        "provider_key": "minimax:MiniMax-M3.1-Flash:primary",
        "tools_sha256": wire_prefix_cache.tools_schema_sha256(),
        "reasoning_effort": wire_prefix_cache.effective_reasoning_effort(),
        "items": items,
    }
    common_kwargs = {
        "project_id": "proj-1",
        "user_id": "user-1",
        "last_message_id": "msg-legacy",
        "system_prompt": "sys",
        "provider_key": "minimax:MiniMax-M3.1-Flash:primary",
    }

    # 1. Legacy zsgz1: stored as bytes (as returned by decode_responses=False Redis client)
    legacy_str, _, _ = wire_prefix_cache._encode_wire_prefix_payload(envelope, binary=False)
    fake_binary_redis.setex("agent:wire_prefix:sess-legacy-b64", 900, legacy_str.encode("ascii"))
    assert wire_prefix_cache.load_wire_prefix(session_id="sess-legacy-b64", **common_kwargs) == items

    # 2. Legacy plain UTF-8 JSON bytes
    raw_json_bytes = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fake_binary_redis.setex("agent:wire_prefix:sess-legacy-json", 900, raw_json_bytes)
    assert wire_prefix_cache.load_wire_prefix(session_id="sess-legacy-json", **common_kwargs) == items

    # 3. Corrupted zsgz2: payloads fail open cleanly
    for bad in (
        b"zsgz2:not-a-gzip-stream",
        b"zsgz2:" + gzip.compress(b"\xff\xfe\xfd"),
        b"zsgz1:!!!not-valid-base64!!!",
        b"",
    ):
        fake_binary_redis.setex("agent:wire_prefix:sess-bad", 900, bad)
        assert wire_prefix_cache.load_wire_prefix(session_id="sess-bad", **common_kwargs) is None
