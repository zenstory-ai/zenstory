"""Short-TTL Redis cache of the exact wire-format prefix for active loop sessions.

Why this exists:
- DB chat persistence intentionally normalizes Turn N for UI rendering: ``<turn_context>``
  is not persisted, ``call_id``s are synthesized as ``h{row.id}_{i}``, tool outputs are
  reshaped into UI cards, ``<file>`` bodies are stripped, and ``reasoning_content`` plus
  intra-round continuation notes are omitted.
- When Turn N+1 arrives within the provider's KV-cache window (~20 min on MiniMax),
  replaying from DB diverges at the very first token of Turn N, wasting 100% of Turn N's
  cached tokens (and breaking pre-run compaction prefix reuse).
- Caching the exact ``completed_items`` from ``run_native_streaming_agent`` in Redis for a short
  TTL preserves a byte-identical prefix across consecutive turns while failing open cleanly
  to ``load_loop_history`` whenever anything changes (new/deleted/mutated DB rows, system
  prompt change, provider/model/key switch, TTL expiry, size cap, or Redis outage).

Privacy: raw ``items`` payloads are never logged.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import os
import time
import zlib
from dataclasses import dataclass
from typing import Any

from agent.core.output_truncation import is_interrupted_round_note
from config import agent_runtime
from services.infra import redis_client as _redis_client_mod
from services.infra.redis_client import (
    agent_wire_prefix_cache_key,
    get_binary_redis_client,
    get_redis_client,
)
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

WIRE_PREFIX_CACHE_SCHEMA_VERSION = 1
# Binary raw-gzip prefix written via the decode_responses=False Redis client (zero Base64 overhead).
WIRE_PREFIX_CACHE_BINARY_GZIP_PREFIX = b"zsgz2:"
# Legacy ASCII-safe gzip+base64 prefix kept readable during rolling deploys and for text-mode test fakes.
WIRE_PREFIX_CACHE_GZIP_PREFIX = "zsgz1:"
_WIRE_PREFIX_CACHE_GZIP_PREFIX_BYTES = WIRE_PREFIX_CACHE_GZIP_PREFIX.encode("ascii")
_WIRE_PREFIX_CACHE_GZIP_LEVEL = 6

_DEFAULT_TEXT_REDIS_GETTER = _redis_client_mod.get_redis_client
_DEFAULT_BINARY_REDIS_GETTER = _redis_client_mod.get_binary_redis_client

_REDIS_RETRY_AFTER_S = 30.0
_redis_down_until = 0.0


@dataclass
class WirePrefixEntry:
    """Validated Redis wire-prefix cache hit with optional history & context metadata."""

    items: list[dict[str, Any]]
    history_meta: dict[str, Any] | None = None
    context_fingerprints: dict[str, Any] | None = None


SHORT_SHA256_LEN = 12


def short_sha256(digest: Any, length: int = SHORT_SHA256_LEN) -> str:
    """Compact hex prefix of a SHA-256 digest for structured diagnostic logs."""
    if not isinstance(digest, str):
        return ""
    cleaned = digest.strip()
    return cleaned[:length] if cleaned else ""


def system_prompt_sha256(system_prompt: str) -> str:
    """Deterministic SHA-256 hex digest of the static system prompt."""
    return hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()


def tools_schema_sha256(tools: Any | None = None) -> str:
    """Deterministic SHA-256 hex digest of the registered SDK tool schemas."""
    if tools is None:
        from agent.tools.registry import get_exposed_tools

        tools = get_exposed_tools()
    serialized = json.dumps(tools, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def effective_reasoning_effort(provider: Any | None = None) -> str:
    """Normalized reasoning effort identity for wire-prefix cache validation."""
    requested = agent_runtime.AGENT_REASONING_EFFORT
    resolver = getattr(provider, "reasoning_effort_for", None)
    effort = resolver(requested) if callable(resolver) else requested
    if isinstance(effort, str) and effort.strip():
        return effort.strip().lower()
    return "default"


def provider_cache_key(provider: Any) -> str | None:
    """Canonical ``provider:model:key_slot[:responses]`` identity for cache-affinity validation."""
    name = getattr(provider, "name", None)
    model = getattr(provider, "model", None)
    key_slot = getattr(provider, "key_slot", None)
    if not isinstance(name, str) or not name or not isinstance(model, str) or not model:
        return None
    slot = key_slot if isinstance(key_slot, str) and key_slot else "primary"
    if getattr(provider, "uses_responses_api", False) is True:
        return f"{name}:{model}:{slot}:responses"
    return f"{name}:{model}:{slot}"


def wire_prefix_cache_key(session_id: str) -> str:
    """Redis key for ``session_id``'s wire-prefix envelope."""
    return agent_wire_prefix_cache_key(session_id)


def _redis_available() -> bool:
    return bool(os.getenv("REDIS_URL")) and time.monotonic() >= _redis_down_until


def _mark_redis_down(operation: str, session_id: str, exc: BaseException) -> None:
    global _redis_down_until
    _redis_down_until = time.monotonic() + _REDIS_RETRY_AFTER_S
    log_with_context(
        logger,
        30,  # WARNING
        "Agent wire prefix cache: Redis unavailable, failing open",
        operation=operation,
        session_id=session_id,
        error_type=type(exc).__name__,
    )


def _effective_ttl(ttl_seconds: int | None) -> int:
    return agent_runtime.AGENT_WIRE_PREFIX_CACHE_TTL_SECONDS if ttl_seconds is None else ttl_seconds


def _effective_max_bytes(max_bytes: int | None) -> int:
    return agent_runtime.AGENT_WIRE_PREFIX_CACHE_MAX_BYTES if max_bytes is None else max_bytes


def is_well_formed_wire_prefix(items: Any) -> bool:
    """Verify SDK wire items are structurally safe to replay as a Turn N+1 prefix.

    Checks that ``items`` is a non-empty list of dicts, every ``function_call`` has a
    unique non-empty ``call_id`` answered by a matching ``function_call_output`` before
    any subsequent non-tool item or end of list, no orphan ``function_call_output``
    appears, and the tail is an assistant message or the system note that closes an
    interrupted round (never a dangling ``function_call``, ``reasoning``,
    ``function_call_output`` or other user item).
    """
    if not isinstance(items, list) or not items:
        return False
    pending_call_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            return False
        item_type = item.get("type")
        if item_type == "function_call":
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id or call_id in pending_call_ids:
                return False
            pending_call_ids.add(call_id)
        elif item_type == "function_call_output":
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id or call_id not in pending_call_ids:
                return False
            pending_call_ids.remove(call_id)
        elif pending_call_ids:
            return False
    if pending_call_ids:
        return False
    last = items[-1]
    if is_interrupted_round_note(last):
        return True
    return last.get("role") == "assistant" and last.get("type") in (None, "message")


def _client_is_binary(client: Any, *, default: bool) -> bool:
    """Infer whether ``client`` stores/returns raw ``bytes`` (``decode_responses=False``)."""
    pool = getattr(client, "connection_pool", None)
    conn_kwargs = getattr(pool, "connection_kwargs", None)
    if isinstance(conn_kwargs, dict) and "decode_responses" in conn_kwargs:
        return not bool(conn_kwargs["decode_responses"])
    decode_attr = getattr(client, "decode_responses", None)
    if isinstance(decode_attr, bool):
        return not decode_attr
    return default


def _resolve_redis_client() -> tuple[Any, bool]:
    """Return ``(client, is_binary)`` for wire-prefix cache operations.

    Uses ``get_binary_redis_client()`` (``decode_responses=False``) in production so payloads
    are stored as raw ``b"zsgz2:" + gzip_bytes`` without Base64 expansion. When a test
    explicitly monkeypatches only the legacy ``get_redis_client`` hook with a text-mode fake,
    gracefully honor that fake so existing unit tests continue to work unmodified.
    """
    if get_binary_redis_client is not _DEFAULT_BINARY_REDIS_GETTER:
        client = get_binary_redis_client()
        return client, _client_is_binary(client, default=True)
    if _redis_client_mod.get_binary_redis_client is not _DEFAULT_BINARY_REDIS_GETTER:
        client = _redis_client_mod.get_binary_redis_client()
        return client, _client_is_binary(client, default=True)
    if get_redis_client is not _DEFAULT_TEXT_REDIS_GETTER:
        client = get_redis_client()
        return client, _client_is_binary(client, default=False)
    if _redis_client_mod.get_redis_client is not _DEFAULT_TEXT_REDIS_GETTER:
        client = _redis_client_mod.get_redis_client()
        return client, _client_is_binary(client, default=False)
    client = get_binary_redis_client()
    return client, _client_is_binary(client, default=True)


def _encode_wire_prefix_payload(
    envelope: dict[str, Any],
    *,
    binary: bool = True,
) -> tuple[bytes | str, int, int]:
    """Serialize and gzip-compress the wire-prefix envelope.

    When ``binary=True`` (default production path), emits raw ``b"zsgz2:" + gzip_bytes``
    avoiding Base64's +33% Redis RAM & egress overhead. When ``binary=False`` (text-mode
    clients), emits legacy ``"zsgz1:" + base64(gzip_bytes)``.

    Returns ``(encoded_payload, stored_bytes, raw_bytes)``.
    """
    serialized = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    raw_bytes = serialized.encode("utf-8")
    compressed = gzip.compress(raw_bytes, compresslevel=_WIRE_PREFIX_CACHE_GZIP_LEVEL)
    if binary:
        encoded_bytes = WIRE_PREFIX_CACHE_BINARY_GZIP_PREFIX + compressed
        return encoded_bytes, len(encoded_bytes), len(raw_bytes)
    encoded_str = WIRE_PREFIX_CACHE_GZIP_PREFIX + base64.b64encode(compressed).decode("ascii")
    return encoded_str, len(encoded_str), len(raw_bytes)


def _decode_wire_prefix_payload(raw: Any) -> tuple[str, int] | None:
    """Decode binary ``zsgz2:``, legacy Base64 ``zsgz1:``, raw gzip bytes, or legacy plain-JSON values.

    Returns ``(json_text, stored_bytes)`` or ``None`` if empty or corrupted.
    """
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(raw)
        if not raw_bytes:
            return None
        stored_bytes = len(raw_bytes)
        if raw_bytes.startswith(WIRE_PREFIX_CACHE_BINARY_GZIP_PREFIX):
            compressed = raw_bytes[len(WIRE_PREFIX_CACHE_BINARY_GZIP_PREFIX) :]
            try:
                return gzip.decompress(compressed).decode("utf-8"), stored_bytes
            except (OSError, EOFError, zlib.error, UnicodeDecodeError):
                return None
        if raw_bytes.startswith(_WIRE_PREFIX_CACHE_GZIP_PREFIX_BYTES):
            b64_payload = raw_bytes[len(_WIRE_PREFIX_CACHE_GZIP_PREFIX_BYTES) :]
            try:
                compressed = base64.b64decode(b64_payload, validate=True)
                json_text = gzip.decompress(compressed).decode("utf-8")
            except (ValueError, OSError, EOFError, zlib.error, UnicodeDecodeError):
                return None
            return json_text, stored_bytes
        if raw_bytes.startswith(b"\x1f\x8b"):
            try:
                return gzip.decompress(raw_bytes).decode("utf-8"), stored_bytes
            except (OSError, EOFError, zlib.error, UnicodeDecodeError):
                return None
        try:
            return raw_bytes.decode("utf-8"), stored_bytes
        except UnicodeDecodeError:
            return None

    if isinstance(raw, str):
        if not raw:
            return None
        stored_bytes = len(raw.encode("utf-8"))
        if raw.startswith(WIRE_PREFIX_CACHE_GZIP_PREFIX):
            b64_payload = raw[len(WIRE_PREFIX_CACHE_GZIP_PREFIX) :]
            try:
                compressed = base64.b64decode(b64_payload, validate=True)
                json_text = gzip.decompress(compressed).decode("utf-8")
            except (ValueError, OSError, EOFError, zlib.error, UnicodeDecodeError):
                return None
            return json_text, stored_bytes
        return raw, stored_bytes

    return None


def load_wire_prefix_entry(
    *,
    session_id: str,
    project_id: str,
    user_id: str,
    last_message_id: str,
    system_prompt: str,
    provider_key: str,
    tools_sha256: str | None = None,
    reasoning_effort: str | None = None,
    ttl_seconds: int | None = None,
) -> WirePrefixEntry | None:
    """Load and strictly validate the cached SDK wire-prefix envelope for ``session_id``.

    Validates schema version, project/user scope, latest DB message id, static system prompt
    SHA-256, provider/model/key_slot identity, registered SDK tool schema SHA-256, and
    reasoning effort. Returns ``None`` on any miss, validation mismatch, disabled config,
    corruption, or Redis error (fail-open to ``load_loop_history``).
    """
    if _effective_ttl(ttl_seconds) <= 0:
        return None
    if not (session_id and project_id and user_id and last_message_id and provider_key):
        return None
    if not _redis_available():
        return None

    try:
        client, _ = _resolve_redis_client()
        raw = client.get(wire_prefix_cache_key(session_id))
    except Exception as exc:  # noqa: BLE001 - fail open to DB history replay
        _mark_redis_down("get", session_id, exc)
        return None

    if raw is None:
        return None
    decoded = _decode_wire_prefix_payload(raw)
    if decoded is None:
        log_with_context(
            logger,
            30,  # WARNING
            "Agent wire prefix cache entry corrupted; ignoring",
            session_id=session_id,
        )
        return None
    json_text, stored_bytes = decoded

    try:
        envelope = json.loads(json_text)
    except ValueError:
        log_with_context(
            logger,
            30,  # WARNING
            "Agent wire prefix cache entry corrupted; ignoring",
            session_id=session_id,
        )
        return None

    if not isinstance(envelope, dict):
        return None

    expected_sys_sha = system_prompt_sha256(system_prompt)
    expected_tools_sha = tools_sha256 if isinstance(tools_sha256, str) and tools_sha256 else tools_schema_sha256()
    expected_effort = (
        reasoning_effort.strip().lower()
        if isinstance(reasoning_effort, str) and reasoning_effort.strip()
        else effective_reasoning_effort()
    )

    cached_sys_sha = envelope.get("system_prompt_sha256")
    cached_tools_sha = envelope.get("tools_sha256")
    system_prompt_changed = cached_sys_sha != expected_sys_sha
    tools_changed = cached_tools_sha != expected_tools_sha

    mismatch: str | None = None
    if type(envelope.get("schema_version")) is not int or envelope["schema_version"] != WIRE_PREFIX_CACHE_SCHEMA_VERSION:
        mismatch = "schema_version"
    elif envelope.get("project_id") != project_id or envelope.get("user_id") != user_id:
        mismatch = "scope"
    elif envelope.get("last_assistant_message_id") != last_message_id:
        mismatch = "last_message_id"
    elif system_prompt_changed:
        mismatch = "system_prompt"
    elif envelope.get("provider_key") != provider_key:
        mismatch = "provider_key"
    elif tools_changed:
        mismatch = "tools_sha256"
    elif envelope.get("reasoning_effort") != expected_effort:
        mismatch = "reasoning_effort"

    if mismatch is not None:
        log_with_context(
            logger,
            20,  # INFO
            "Agent wire prefix cache miss due to validation mismatch",
            session_id=session_id,
            mismatch=mismatch,
            system_prompt_changed=system_prompt_changed,
            tools_changed=tools_changed,
            system_prompt_sha256=short_sha256(expected_sys_sha),
            cached_system_prompt_sha256=short_sha256(cached_sys_sha),
            tools_sha256=short_sha256(expected_tools_sha),
            cached_tools_sha256=short_sha256(cached_tools_sha),
        )
        return None

    items = envelope.get("items")
    if not is_well_formed_wire_prefix(items):
        return None

    raw_history_meta = envelope.get("history_meta")
    history_meta = raw_history_meta if isinstance(raw_history_meta, dict) else None
    raw_fingerprints = envelope.get("context_fingerprints")
    context_fingerprints = raw_fingerprints if isinstance(raw_fingerprints, dict) else None

    log_with_context(
        logger,
        20,  # INFO
        "Agent wire prefix cache hit",
        session_id=session_id,
        item_count=len(items),
        payload_bytes=stored_bytes,
        system_prompt_sha256=short_sha256(expected_sys_sha),
        tools_sha256=short_sha256(expected_tools_sha),
    )
    return WirePrefixEntry(
        items=items,
        history_meta=history_meta,
        context_fingerprints=context_fingerprints,
    )


def load_wire_prefix(
    *,
    session_id: str,
    project_id: str,
    user_id: str,
    last_message_id: str,
    system_prompt: str,
    provider_key: str,
    tools_sha256: str | None = None,
    reasoning_effort: str | None = None,
    ttl_seconds: int | None = None,
) -> list[dict[str, Any]] | None:
    """Load and strictly validate the cached SDK wire-prefix items for ``session_id``."""
    entry = load_wire_prefix_entry(
        session_id=session_id,
        project_id=project_id,
        user_id=user_id,
        last_message_id=last_message_id,
        system_prompt=system_prompt,
        provider_key=provider_key,
        tools_sha256=tools_sha256,
        reasoning_effort=reasoning_effort,
        ttl_seconds=ttl_seconds,
    )
    return entry.items if entry is not None else None


def store_wire_prefix(
    *,
    session_id: str,
    project_id: str,
    user_id: str,
    last_assistant_message_id: str,
    system_prompt: str,
    provider_key: str,
    items: list[Any],
    tools_sha256: str | None = None,
    reasoning_effort: str | None = None,
    history_meta: dict[str, Any] | None = None,
    context_fingerprints: dict[str, Any] | None = None,
    ttl_seconds: int | None = None,
    max_bytes: int | None = None,
) -> bool:
    """Store validated SDK wire-prefix items in Redis with gzip+base64 compression, TTL, and byte cap."""
    ttl = _effective_ttl(ttl_seconds)
    if ttl <= 0:
        return False
    if not (session_id and project_id and user_id and last_assistant_message_id and provider_key):
        return False
    if not is_well_formed_wire_prefix(items):
        invalidate_wire_prefix(session_id)
        return False
    if not _redis_available():
        return False

    resolved_sys_sha = system_prompt_sha256(system_prompt)
    resolved_tools_sha = (
        tools_sha256 if isinstance(tools_sha256, str) and tools_sha256 else tools_schema_sha256()
    )
    resolved_effort = (
        reasoning_effort.strip().lower()
        if isinstance(reasoning_effort, str) and reasoning_effort.strip()
        else effective_reasoning_effort()
    )

    envelope: dict[str, Any] = {
        "schema_version": WIRE_PREFIX_CACHE_SCHEMA_VERSION,
        "project_id": project_id,
        "user_id": user_id,
        "last_assistant_message_id": last_assistant_message_id,
        "system_prompt_sha256": resolved_sys_sha,
        "provider_key": provider_key,
        "tools_sha256": resolved_tools_sha,
        "reasoning_effort": resolved_effort,
        "items": items,
    }
    if isinstance(history_meta, dict):
        envelope["history_meta"] = history_meta
    if isinstance(context_fingerprints, dict) and context_fingerprints:
        envelope["context_fingerprints"] = context_fingerprints
    try:
        client, use_binary = _resolve_redis_client()
    except Exception as exc:  # noqa: BLE001 - fail open
        _mark_redis_down("setex", session_id, exc)
        return False

    try:
        encoded, payload_bytes, raw_bytes = _encode_wire_prefix_payload(
            envelope, binary=use_binary
        )
    except (TypeError, ValueError) as exc:
        log_with_context(
            logger,
            30,  # WARNING
            "Agent wire prefix cache skipped: items not JSON-serializable",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        invalidate_wire_prefix(session_id)
        return False

    cap = _effective_max_bytes(max_bytes)
    if payload_bytes > cap:
        log_with_context(
            logger,
            20,  # INFO
            "Agent wire prefix cache skipped: payload exceeds max bytes",
            session_id=session_id,
            payload_bytes=payload_bytes,
            raw_bytes=raw_bytes,
            max_bytes=cap,
            system_prompt_sha256=short_sha256(resolved_sys_sha),
            tools_sha256=short_sha256(resolved_tools_sha),
        )
        invalidate_wire_prefix(session_id)
        return False

    try:
        client.setex(wire_prefix_cache_key(session_id), ttl, encoded)
    except Exception as exc:  # noqa: BLE001 - fail open
        _mark_redis_down("setex", session_id, exc)
        return False

    log_with_context(
        logger,
        20,  # INFO
        "Agent wire prefix cache stored",
        session_id=session_id,
        item_count=len(items),
        payload_bytes=payload_bytes,
        raw_bytes=raw_bytes,
        ttl_seconds=ttl,
        system_prompt_sha256=short_sha256(resolved_sys_sha),
        tools_sha256=short_sha256(resolved_tools_sha),
    )
    return True


def invalidate_wire_prefix(session_id: str | None) -> bool:
    """Delete ``session_id``'s wire-prefix cache entry (fail open)."""
    if not session_id or not _redis_available():
        return False
    try:
        client, _ = _resolve_redis_client()
        client.delete(wire_prefix_cache_key(session_id))
        return True
    except Exception as exc:  # noqa: BLE001 - fail open
        _mark_redis_down("delete", session_id, exc)
        return False


async def aload_wire_prefix_entry(**kwargs: Any) -> WirePrefixEntry | None:
    """Async wrapper around ``load_wire_prefix_entry`` offloaded from the event loop."""
    return await asyncio.to_thread(load_wire_prefix_entry, **kwargs)


async def aload_wire_prefix(**kwargs: Any) -> list[dict[str, Any]] | None:
    """Async wrapper around ``load_wire_prefix`` offloaded from the event loop."""
    return await asyncio.to_thread(load_wire_prefix, **kwargs)


async def astore_wire_prefix(**kwargs: Any) -> bool:
    """Async wrapper around ``store_wire_prefix`` offloaded from the event loop."""
    return await asyncio.to_thread(store_wire_prefix, **kwargs)


async def ainvalidate_wire_prefix(session_id: str | None) -> bool:
    """Async wrapper around ``invalidate_wire_prefix`` offloaded from the event loop."""
    return await asyncio.to_thread(invalidate_wire_prefix, session_id)


def reset_wire_prefix_cache_state() -> None:
    """Reset in-process Redis circuit cooldown; intended for tests."""
    global _redis_down_until
    _redis_down_until = 0.0
