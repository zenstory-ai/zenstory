"""
Redis client for verification code storage and caching.
"""
import os
import threading
from typing import Any

import redis

from config.env import get_int_env, get_positive_float_env
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

# Redis configuration
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REDIS_SOCKET_CONNECT_TIMEOUT = get_positive_float_env(
    "REDIS_SOCKET_CONNECT_TIMEOUT_S",
    2.0,
)
REDIS_SOCKET_TIMEOUT = get_positive_float_env(
    "REDIS_SOCKET_TIMEOUT_S",
    2.0,
)
REDIS_HEALTH_CHECK_INTERVAL = get_int_env(
    "REDIS_HEALTH_CHECK_INTERVAL_S",
    30,
)

_REDIS_POOL_KWARGS: dict[str, Any] = {
    "decode_responses": True,
    "socket_connect_timeout": REDIS_SOCKET_CONNECT_TIMEOUT,
    "socket_timeout": REDIS_SOCKET_TIMEOUT,
    "health_check_interval": REDIS_HEALTH_CHECK_INTERVAL,
}

_BINARY_REDIS_POOL_KWARGS: dict[str, Any] = {
    "decode_responses": False,
    "socket_connect_timeout": REDIS_SOCKET_CONNECT_TIMEOUT,
    "socket_timeout": REDIS_SOCKET_TIMEOUT,
    "health_check_interval": REDIS_HEALTH_CHECK_INTERVAL,
}

# Create Redis connection pool
redis_pool = redis.ConnectionPool.from_url(
    REDIS_URL,
    **_REDIS_POOL_KWARGS,
)
_redis_client_lock = threading.Lock()
_redis_client: redis.Redis | None = None

# Lazily created binary Redis connection pool (decode_responses=False) for raw-byte caches.
binary_redis_pool: redis.ConnectionPool | None = None
_binary_redis_client_lock = threading.Lock()
_binary_redis_client: redis.Redis | None = None


def get_redis_client() -> redis.Redis:
    """
    Get a thread-safe shared Redis client bound to ``redis_pool``.

    Rebuilds automatically if ``redis_pool`` is replaced (e.g. in tests).
    """
    global _redis_client
    current_pool = redis_pool
    client = _redis_client
    if client is not None and client.connection_pool is current_pool:
        return client
    with _redis_client_lock:
        current_pool = redis_pool
        if _redis_client is None or _redis_client.connection_pool is not current_pool:
            _redis_client = redis.Redis(connection_pool=current_pool)
        return _redis_client


def get_binary_redis_client() -> redis.Redis:
    """
    Get a thread-safe lazy shared binary Redis client (``decode_responses=False``).

    Shares the exact same ``REDIS_URL``, socket timeouts, and health-check interval
    as ``get_redis_client()``. Rebuilds automatically if ``binary_redis_pool`` is
    replaced (e.g. in tests).
    """
    global binary_redis_pool, _binary_redis_client
    current_pool = binary_redis_pool
    client = _binary_redis_client
    if client is not None and current_pool is not None and client.connection_pool is current_pool:
        return client
    with _binary_redis_client_lock:
        if binary_redis_pool is None:
            binary_redis_pool = redis.ConnectionPool.from_url(
                REDIS_URL,
                **_BINARY_REDIS_POOL_KWARGS,
            )
        current_pool = binary_redis_pool
        if _binary_redis_client is None or _binary_redis_client.connection_pool is not current_pool:
            _binary_redis_client = redis.Redis(connection_pool=current_pool)
        return _binary_redis_client


def store_verification_code(email: str, code: str, ttl: int = 300) -> bool:
    """
    Store a verification code for an email address.

    Args:
        email: Email address
        code: 6-digit verification code
        ttl: Time to live in seconds (default: 300 seconds / 5 minutes)

    Returns:
        bool: True if successful, False otherwise
    """
    try:
        client = get_redis_client()
        key = f"verification:{email}"
        # Store the code with TTL
        client.setex(key, ttl, code)
        return True
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error storing verification code",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return False


def get_verification_code(email: str) -> str | None:
    """
    Retrieve a verification code for an email address.

    Args:
        email: Email address

    Returns:
        Optional[str]: Verification code if exists, None otherwise
    """
    try:
        client = get_redis_client()
        key = f"verification:{email}"
        code = client.get(key)  # type: ignore[return-value]
        return code  # type: ignore[return-value]
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error retrieving verification code",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return None


def delete_verification_code(email: str) -> bool:
    """
    Delete a verification code for an email address.

    Args:
        email: Email address

    Returns:
        bool: True if successful, False otherwise
    """
    try:
        client = get_redis_client()
        key = f"verification:{email}"
        client.delete(key)
        return True
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error deleting verification code",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return False


def consume_verification_code(email: str, code: str) -> bool:
    """Atomically consume only the matching code; fail closed on Redis errors."""
    try:
        client = get_redis_client()
        return bool(client.eval(
            "if redis.call('GET', KEYS[1]) == ARGV[1] then "
            "return redis.call('DEL', KEYS[1]) end return 0",
            1, f"verification:{email}", code,
        ))
    except Exception as error:
        log_with_context(
            logger, 40, "Error consuming verification code",
            email=email, error_type=type(error).__name__,
        )
        return False


def get_resend_cooldown_ttl(email: str) -> int | None:
    """Return remaining resend cooldown TTL in seconds (0 when absent/expired), or None on Redis errors."""
    try:
        client = get_redis_client()
        key = f"resend_cooldown:{email}"
        ttl = client.ttl(key)  # type: ignore[return-value]
        ttl_int = int(ttl) if ttl is not None else 0  # type: ignore[arg-type]
        return max(0, ttl_int)
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error checking resend cooldown",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return None


def set_resend_cooldown(email: str, cooldown_seconds: int = 60) -> bool:
    """
    Set resend cooldown for an email address.

    Args:
        email: Email address
        cooldown_seconds: Cooldown period in seconds (default: 60 seconds)

    Returns:
        bool: True if successful, False otherwise
    """
    try:
        client = get_redis_client()
        key = f"resend_cooldown:{email}"
        client.setex(key, cooldown_seconds, "1")
        return True
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error setting resend cooldown",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return False


def delete_resend_cooldown(email: str) -> bool:
    """
    Delete resend cooldown for an email address.

    Args:
        email: Email address

    Returns:
        bool: True if successful, False otherwise
    """
    try:
        client = get_redis_client()
        key = f"resend_cooldown:{email}"
        client.delete(key)
        return True
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error deleting resend cooldown",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return False


def get_verification_attempts(email: str) -> int | None:
    """Get failed verification attempts for an email, or None when Redis is unavailable."""
    try:
        client = get_redis_client()
        key = f"attempts:{email}"
        attempts = client.get(key)  # type: ignore[return-value]
        return int(attempts) if attempts else 0  # type: ignore[arg-type]
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error getting verification attempts",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return None


def increment_verification_attempts(email: str) -> int | None:
    """Increment verification attempts counter and return updated count, or None on Redis errors."""
    try:
        client = get_redis_client()
        key = f"attempts:{email}"
        current_attempts = int(client.incr(key))  # type: ignore[arg-type]

        # Set expiry on first attempt
        if current_attempts == 1:
            client.expire(key, 300)  # 5 minutes expiry

        return current_attempts
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error incrementing verification attempts",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return None


def reset_verification_attempts(email: str) -> bool:
    """
    Reset verification attempts counter for an email.

    Args:
        email: Email address

    Returns:
        bool: True if successful, False otherwise
    """
    try:
        client = get_redis_client()
        key = f"attempts:{email}"
        client.delete(key)
        return True
    except Exception as e:
        log_with_context(
            logger,
            40,  # ERROR
            "Error resetting verification attempts",
            email=email,
            error=str(e),
            error_type=type(e).__name__,
        )
        return False


# ==================== Password reset codes ====================
# Kept in their own ``pwreset:`` namespace so a registration code
# (``verification:{email}``) can never be redeemed as a reset code, and the two
# flows never share attempt counters or cooldowns. Only sha256(code) is stored.

# KEYS[1]=code, KEYS[2]=attempts; ARGV[1]=submitted hash. Deletes the code and
# its attempt counter only while it still matches, so two concurrent confirms
# with the right code succeed exactly once.
_CONSUME_PASSWORD_RESET_CODE = (
    "if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end "
    "redis.call('DEL', KEYS[1], KEYS[2]) return 1"
)

# KEYS[1]=code, KEYS[2]=attempts, KEYS[3]=fails; ARGV[1]=max attempts,
# ARGV[2]=attempts TTL, ARGV[3]=per-email failure cap, ARGV[4]=fails TTL.
# ``attempts`` is the per-code budget; ``fails`` counts every wrong code for the
# address and is never reset by a new code. The failure that reaches either
# budget deletes the code in the same step.
_RECORD_PASSWORD_RESET_FAILURE = (
    "local attempts = redis.call('INCR', KEYS[2]) "
    "if attempts == 1 then redis.call('EXPIRE', KEYS[2], ARGV[2]) end "
    "local fails = redis.call('INCR', KEYS[3]) "
    "if fails == 1 then redis.call('EXPIRE', KEYS[3], ARGV[4]) end "
    "if attempts >= tonumber(ARGV[1]) or fails >= tonumber(ARGV[3]) then "
    "redis.call('DEL', KEYS[1]) end "
    "return attempts"
)


def password_reset_key(kind: str, email: str) -> str:
    """``pwreset:{code|attempts|cooldown|fails}:{email}``."""
    return f"pwreset:{kind}:{email}"


def claim_password_reset_cooldown(email: str, cooldown_seconds: int = 60) -> bool:
    """Start the send cooldown; False when one is already running or Redis fails."""
    try:
        client = get_redis_client()
        return bool(client.set(
            password_reset_key("cooldown", email), "1", nx=True, ex=cooldown_seconds,
        ))
    except Exception as error:
        log_with_context(
            logger, 40, "Error claiming password reset cooldown",
            error_type=type(error).__name__,
        )
        return False


def store_password_reset_code(email: str, code_hash: str, ttl: int) -> bool:
    """Store a fresh reset code hash and restart its attempt budget."""
    try:
        client = get_redis_client()
        pipeline = client.pipeline(transaction=True)
        pipeline.setex(password_reset_key("code", email), ttl, code_hash)
        pipeline.delete(password_reset_key("attempts", email))
        pipeline.execute()
        return True
    except Exception as error:
        log_with_context(
            logger, 40, "Error storing password reset code",
            error_type=type(error).__name__,
        )
        return False


def get_password_reset_code_hash(email: str) -> str | None:
    """Return the stored reset code hash, or None when absent or unreadable."""
    try:
        client = get_redis_client()
        return client.get(password_reset_key("code", email))  # type: ignore[return-value]
    except Exception as error:
        log_with_context(
            logger, 40, "Error reading password reset code",
            error_type=type(error).__name__,
        )
        return None


def consume_password_reset_code(email: str, code_hash: str) -> bool:
    """Atomically compare and delete the code and its attempts; fail closed."""
    try:
        client = get_redis_client()
        return bool(client.eval(
            _CONSUME_PASSWORD_RESET_CODE, 2,
            password_reset_key("code", email),
            password_reset_key("attempts", email),
            code_hash,
        ))
    except Exception as error:
        log_with_context(
            logger, 40, "Error consuming password reset code",
            error_type=type(error).__name__,
        )
        return False


def record_password_reset_failure(
    email: str,
    max_attempts: int,
    ttl: int,
    max_failures: int,
    failures_ttl: int,
) -> int:
    """Count a wrong code against the code and the address.

    The failure reaching ``max_attempts`` (this code) or ``max_failures`` (this
    address, across codes) deletes the code.
    """
    try:
        client = get_redis_client()
        return int(client.eval(  # type: ignore[arg-type]
            _RECORD_PASSWORD_RESET_FAILURE, 3,
            password_reset_key("code", email),
            password_reset_key("attempts", email),
            password_reset_key("fails", email),
            max_attempts, ttl, max_failures, failures_ttl,
        ))
    except Exception as error:
        log_with_context(
            logger, 40, "Error recording password reset failure",
            error_type=type(error).__name__,
        )
        return max_attempts


def password_reset_failures_capped(email: str, max_failures: int) -> bool:
    """True when the address has used its wrong-code budget; fail closed on errors."""
    try:
        client = get_redis_client()
        raw = client.get(password_reset_key("fails", email))
        return raw is not None and int(raw) >= max_failures  # type: ignore[arg-type]
    except Exception as error:
        log_with_context(
            logger, 40, "Error reading password reset failures",
            error_type=type(error).__name__,
        )
        return True


def clear_password_reset_state(email: str) -> bool:
    """Drop code, attempts and cooldown, e.g. when the email could not be sent.

    The per-address ``fails`` counter is deliberately kept.
    """
    try:
        client = get_redis_client()
        client.delete(*(password_reset_key(kind, email) for kind in ("code", "attempts", "cooldown")))
        return True
    except Exception as error:
        log_with_context(
            logger, 40, "Error clearing password reset state",
            error_type=type(error).__name__,
        )
        return False


# ==================== Agent wire-prefix cache ====================
# Short-TTL active-session wire-prefix key shared between agent/loop/wire_prefix_cache.py
# and session/card mutation invalidators (api/chat.py, services/chat_tool_cards.py) without
# introducing services -> agent reverse imports.

AGENT_WIRE_PREFIX_CACHE_KEY_PREFIX = "agent:wire_prefix:"


def agent_wire_prefix_cache_key(session_id: str) -> str:
    """Redis key for a chat session's cached SDK wire-format history prefix."""
    return f"{AGENT_WIRE_PREFIX_CACHE_KEY_PREFIX}{session_id}"


def delete_agent_wire_prefix_cache(session_id: str | None) -> bool:
    """Fail-open invalidation of a chat session's cached wire prefix."""
    if not session_id or not os.getenv("REDIS_URL"):
        return False
    try:
        get_redis_client().delete(agent_wire_prefix_cache_key(session_id))
        return True
    except Exception as error:  # noqa: BLE001 - cache invalidation is best effort
        log_with_context(
            logger,
            30,  # WARNING
            "Error invalidating agent wire prefix cache",
            session_id=session_id,
            error_type=type(error).__name__,
        )
        return False
