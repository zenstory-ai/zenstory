"""Reusable RFC 9110 conditional GET (ETag / If-None-Match -> 304) helpers."""

from __future__ import annotations

import hashlib

from fastapi.responses import Response

PRIVATE_NO_CACHE = "private, no-cache"
PRIVATE_CONDITIONAL_VARY = "Authorization, Accept-Language"


def format_weak_etag(opaque_tag: str) -> str:
    """Format an opaque tag string as an RFC 9110 weak ETag: ``W/"..."``."""
    safe_tag = opaque_tag.replace('"', "")
    return f'W/"{safe_tag}"'


def weak_etag_from_hash(data: bytes | str, *, digest_hex_len: int = 24) -> str:
    """Compute a deterministic weak ETag from a SHA-256 digest prefix."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    digest = hashlib.sha256(raw).hexdigest()[:digest_hex_len]
    return format_weak_etag(digest)


def _extract_opaque_tag(entity_tag: str) -> str | None:
    """Extract the unquoted opaque-tag from a strong or weak entity-tag.

    Per RFC 9110 §8.8.3, the weak indicator ``W/`` is case-sensitive.
    """
    token = entity_tag.strip()
    if token.startswith("W/"):
        token = token[2:]
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        inner = token[1:-1]
        if '"' not in inner:
            return inner
    return None


def _split_if_none_match_tokens(header_value: str) -> list[str]:
    """Split a comma-separated ``If-None-Match`` header while ignoring commas inside quotes."""
    tokens: list[str] = []
    current: list[str] = []
    in_quotes = False
    for ch in header_value:
        if ch == '"':
            in_quotes = not in_quotes
            current.append(ch)
        elif ch == "," and not in_quotes:
            token = "".join(current).strip()
            if token:
                tokens.append(token)
            current = []
        else:
            current.append(ch)
    if in_quotes:
        # Unterminated quote: discard the malformed trailing token.
        return tokens
    tail = "".join(current).strip()
    if tail:
        tokens.append(tail)
    return tokens


def if_none_match_matches(if_none_match: str | None, etag: str) -> bool:
    """Return True if ``If-None-Match`` matches ``etag`` under RFC 9110 §13.1.2 weak comparison."""
    if not if_none_match:
        return False
    target_opaque = _extract_opaque_tag(etag)
    if target_opaque is None:
        return False
    stripped = if_none_match.strip()
    if stripped == "*":
        return True
    for token in _split_if_none_match_tokens(stripped):
        if token == "*":
            return True
        candidate_opaque = _extract_opaque_tag(token)
        if candidate_opaque is not None and candidate_opaque == target_opaque:
            return True
    return False


def build_conditional_headers(
    etag: str,
    *,
    cache_control: str = PRIVATE_NO_CACHE,
    vary: str = PRIVATE_CONDITIONAL_VARY,
) -> dict[str, str]:
    """Build standard conditional-GET headers for authenticated endpoints."""
    return {
        "ETag": etag,
        "Cache-Control": cache_control,
        "Vary": vary,
    }


def apply_conditional_headers(
    response: Response,
    etag: str,
    *,
    cache_control: str = PRIVATE_NO_CACHE,
    vary: str = PRIVATE_CONDITIONAL_VARY,
) -> None:
    """Attach ``ETag``, ``Cache-Control``, and ``Vary`` to a 200 OK FastAPI response."""
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = cache_control
    existing_vary = response.headers.get("Vary")
    if existing_vary:
        existing_tokens = [item.strip() for item in existing_vary.split(",") if item.strip()]
        seen = {item.lower() for item in existing_tokens}
        for token in (item.strip() for item in vary.split(",") if item.strip()):
            if token.lower() not in seen:
                existing_tokens.append(token)
                seen.add(token.lower())
        response.headers["Vary"] = ", ".join(existing_tokens)
    else:
        response.headers["Vary"] = vary


def build_not_modified_response(
    etag: str,
    *,
    cache_control: str = PRIVATE_NO_CACHE,
    vary: str = PRIVATE_CONDITIONAL_VARY,
) -> Response:
    """Build an empty ``304 Not Modified`` response carrying conditional headers."""
    return Response(
        status_code=304,
        headers=build_conditional_headers(
            etag,
            cache_control=cache_control,
            vary=vary,
        ),
    )
