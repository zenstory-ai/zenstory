"""Durable daily record of what writers are refused or fail at.

Observation only: nothing here may raise into, wait for, or share a transaction with the
request it observes. ``record_friction`` adds to an in-process buffer and returns; a
background thread upserts the buffer into ``user_friction_daily`` through its own short
transactions, so a rolled-back request is still recorded and no request lock is held.

The first refusal is written at once, later ones at most every ``FLUSH_INTERVAL_SECONDS``
per process: a storm of refusals costs one write per interval and key, not one per
request. The price is that a killed process loses up to one interval of counts; a graceful
shutdown flushes them. See feature/2026-12-29-user-friction-daily.md.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal, get_args

from fastapi import Request
from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlmodel import Session

from config.datetime_utils import utcnow
from core.error_codes import ErrorCode
from models.entities import User
from models.user_friction import UserFrictionDaily
from services.usage.pricing import beijing_today, naive_utc
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

FLUSH_INTERVAL_SECONDS = 2.0

SURFACE_DRAFT_IMPORT = "POST /api/v1/projects/{project_id}/files/upload-drafts"
SURFACE_REFERENCE_UPLOAD = "POST /api/v1/projects/{project_id}/files/upload"
SURFACE_MATERIAL_UPLOAD = "POST /api/v1/materials/upload"
SURFACE_MATERIAL_BATCH_IMPORT = "POST /api/v1/materials/batch-import"
SURFACE_AGENT_STREAM = "POST /api/v1/agent/stream"

# A manuscript this long that became a single draft had no headings we recognise.
CODE_IMPORT_NOT_SPLIT = "IMPORT_NOT_SPLIT"
IMPORT_NOT_SPLIT_MIN_CHARS = 20_000
CODE_MATERIAL_ITEMS_NOT_IMPORTED = "MATERIAL_ITEMS_NOT_IMPORTED"

# Calls the page makes on its own; the writer never sees their refusals.
UNSEEN_SURFACES = frozenset({
    "POST /api/v1/activation/events",
    "POST /api/v1/friction/events",
    "POST /api/v1/subscription/upgrade-funnel-events",
    "POST /api/v1/agent/suggest",
})
# Already recorded by the web app as the activation event ai_send_blocked_quota.
AI_SEND_QUOTA_CODES = frozenset({
    ErrorCode.QUOTA_AI_CONVERSATIONS_EXCEEDED,
    ErrorCode.QUOTA_AI_LIFETIME_EXCEEDED,
    ErrorCode.QUOTA_AI_DAILY_COST_EXCEEDED,
})

# A closed list: a "file extension" taken from any name could be part of a title.
FrictionExtension = Literal[
    "txt", "md", "doc", "docx", "wps", "rtf", "odt", "pdf", "epub", "mobi", "azw3",
    "html", "zip", "rar", "7z", "csv", "xls", "xlsx", "json", "none", "other",
]
_EXTENSIONS = frozenset(get_args(FrictionExtension))
_DETAIL_NUMBERS = frozenset({"count", "limit", "total", "bytes", "request_bytes", "http_status"})
_ERROR_CODE_RE = re.compile(r"ERR_[A-Z0-9_]{1,60}")


@dataclass
class _Pending:
    occurrences: int
    first_at: datetime
    last_at: datetime
    detail: dict[str, Any]


_Key = tuple[date, str, str, str]

_buffer_lock = threading.Lock()
_write_lock = threading.Lock()
_pending: dict[_Key, _Pending] = {}
_flusher_running = False


def file_extension(filename: str | None) -> str:
    """The extension when it is a known file type, else ``none`` / ``other``."""
    extension = os.path.splitext(filename or "")[1].lower().lstrip(".")
    if not extension:
        return "none"
    return extension if extension in _EXTENSIONS else "other"


def _numbers_only(detail: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep the known numeric fields and a known extension; anything else is dropped."""
    kept: dict[str, Any] = {
        key: value for key, value in (detail or {}).items() if key in _DETAIL_NUMBERS and type(value) is int
    }
    extension = (detail or {}).get("extension")
    if extension in _EXTENSIONS:
        kept["extension"] = extension
    return kept


def record_friction(user_id: str, surface: str, code: str, detail: Mapping[str, Any] | None = None) -> None:
    """Count one refusal or failure for this account today. Never raises, never waits for the database."""
    global _flusher_running
    try:
        numbers = _numbers_only(detail)
        log_with_context(
            logger, logging.WARNING, "User friction", user_id=user_id, surface=surface, code=code, **numbers
        )
        now = utcnow()
        at = naive_utc(now)
        key = (beijing_today(now), user_id, surface, code)
        with _buffer_lock:
            entry = _pending.get(key)
            if entry is None:
                _pending[key] = _Pending(occurrences=1, first_at=at, last_at=at, detail=numbers)
            else:
                entry.occurrences += 1
                entry.last_at = at
                entry.detail = numbers
            start = not _flusher_running
            _flusher_running = True
        if start:
            try:
                _start_flusher()
            except Exception:
                with _buffer_lock:
                    _flusher_running = False
                raise
    except Exception as exc:
        _log_failure(exc)


def _log_failure(exc: Exception) -> None:
    log_with_context(
        logger, logging.WARNING, "Failed to record user friction", error_type=type(exc).__name__
    )


def _start_flusher() -> None:
    threading.Thread(target=_flush_until_idle, name="friction-flusher", daemon=True).start()


def _flush_until_idle() -> None:
    global _flusher_running
    while True:
        flush_pending_friction()
        time.sleep(FLUSH_INTERVAL_SECONDS)
        with _buffer_lock:
            if not _pending:
                _flusher_running = False
                return


def flush_pending_friction() -> None:
    """Write everything buffered so far. Never raises; a row that cannot be written is dropped."""
    # Held while writing so a shutdown flush also waits for the batch already in progress.
    with _write_lock:
        with _buffer_lock:
            batch = dict(_pending)
            _pending.clear()
        if not batch:
            return
        try:
            from database import session_scope

            with session_scope() as session:
                for key, entry in batch.items():
                    try:
                        _upsert(session, key, entry)
                        session.commit()
                    except Exception as exc:
                        session.rollback()
                        _log_failure(exc)
        except Exception as exc:
            _log_failure(exc)


def _upsert(session: Session, key: _Key, entry: _Pending) -> None:
    day, user_id, surface, code = key
    table = UserFrictionDaily.__table__  # type: ignore[attr-defined]
    insert = pg_insert(table).values(
        day=day,
        user_id=user_id,
        surface=surface,
        code=code,
        occurrences=entry.occurrences,
        first_at=entry.first_at,
        last_at=entry.last_at,
        detail=entry.detail,
    )
    # The account row may be locked by a request (foreign key check): give up rather than queue behind it.
    session.execute(text("SET LOCAL lock_timeout = '3s'"))
    session.execute(
        insert.on_conflict_do_update(
            index_elements=["day", "user_id", "surface", "code"],
            set_={
                "occurrences": table.c.occurrences + insert.excluded.occurrences,
                "first_at": func.least(table.c.first_at, insert.excluded.first_at),
                "last_at": func.greatest(table.c.last_at, insert.excluded.last_at),
                "detail": insert.excluded.detail,
            },
        )
    )


def record_request_refusal(request: Request, *, status_code: int, code: str | None = None, detail: Any = None) -> None:
    """Record a 4xx answer to a signed-in account, from the global exception handlers.

    The account is known only after the auth dependency of a matched route ran, so
    anonymous requests and the router's own 404/405 never get here with one.
    """
    try:
        user_id = getattr(request.state, "authenticated_user_id", None)
        route_path = getattr(request.scope.get("route"), "path", None)
        if not user_id or not route_path or status_code == 401 or not 400 <= status_code < 500:
            return
        surface = f"{request.method} {route_path}"
        if surface in UNSEEN_SURFACES or (surface == SURFACE_AGENT_STREAM and code in AI_SEND_QUOTA_CODES):
            return
        numbers: dict[str, Any] = {"http_status": status_code}
        if isinstance(detail, Mapping):
            numbers["count"] = detail.get("char_count", detail.get("used"))
            numbers["limit"] = detail.get("limit")
        content_length = request.headers.get("content-length", "")
        if content_length.isascii() and content_length.isdigit():
            numbers["request_bytes"] = int(content_length)
        known_code = code if isinstance(code, str) and _ERROR_CODE_RE.fullmatch(code) else f"HTTP_{status_code}"
        record_friction(user_id, surface, known_code, numbers)
    except Exception as exc:
        _log_failure(exc)


def record_draft_import_friction(
    user: User,
    *,
    sizes: Mapping[str | None, int | None],
    errors: Iterable[str],
    limit_errors: Iterable[Any],
    accepted_metadata: Iterable[str | None],
) -> None:
    """Record what a manuscript import refused, or accepted without finding its chapters.

    The import answers 200 with ``errors`` ("filename: ERR_CODE") and ``limit_errors`` (the
    counts behind some of them); file names are only used here to pair those lists.
    """
    try:
        counted = {(item.filename, item.code): item for item in limit_errors}
        for line in errors:
            filename, _, code = line.rpartition(": ")
            limit_error = counted.get((filename, code))
            record_friction(user.id, SURFACE_DRAFT_IMPORT, code, {
                "count": limit_error.count if limit_error else None,
                "limit": limit_error.limit if limit_error else None,
                "bytes": sizes.get(filename),
                "extension": file_extension(filename),
            })

        accepted = [json.loads(raw) for raw in accepted_metadata if raw]
        drafts_per_file = Counter(item["original_filename"] for item in accepted)
        for item in accepted:
            filename = item["original_filename"]
            is_whole_text = drafts_per_file[filename] == 1 and item.get("chapter_number") is None
            if is_whole_text and item["char_count"] > IMPORT_NOT_SPLIT_MIN_CHARS:
                record_friction(user.id, SURFACE_DRAFT_IMPORT, CODE_IMPORT_NOT_SPLIT, {
                    "count": item["char_count"],
                    "bytes": sizes.get(filename),
                    "extension": file_extension(filename),
                })
    except Exception as exc:
        _log_failure(exc)
