"""
Chat session API endpoints.

Provides FastAPI router for chat session management:
- GET /api/v1/chat/session/{project_id} - Get or create session for project
- GET /api/v1/chat/session/{project_id}/recent - Get recent session messages
- DELETE /api/v1/chat/session/{project_id} - Clear session
"""

import json
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, delete, desc, exists, literal, or_
from sqlalchemy.orm import load_only
from sqlmodel import Session, col, func, select

from agent.loop.history import client_message_metadata, client_tool_calls
from config.datetime_utils import utcnow
from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.i18n import (
    default_chat_session_title,
    new_chat_session_title,
    resolve_user_language,
)
from database import create_session, get_session
from models import ChatMessage, ChatMessageArchive, ChatMessageUxSummary, ChatSession, Project, User
from models.chat_message_archive import has_chat_message_archive_table
from models.chat_message_ux_summary import has_chat_message_ux_summary_table
from services.chat_feedback_service import chat_feedback_service
from services.chat_session_service import latest_active_chat_session, lock_active_chat_session
from services.core.auth_service import get_current_active_user
from services.infra.redis_client import delete_agent_wire_prefix_cache
from utils.logger import get_logger, log_with_context
from utils.permission import verify_project_access_sync

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


# ==================== Request/Response Models ====================


class MessageResponse(BaseModel):
    """Response model for a message."""

    id: str
    session_id: str
    role: str
    content: str
    tool_calls: str | None = None
    metadata: str | None = None
    created_at: datetime


class SessionResponse(BaseModel):
    """Response model for a session."""

    id: str
    user_id: str
    project_id: str
    title: str
    is_active: bool
    message_count: int
    created_at: datetime
    updated_at: datetime


class MessageFeedbackRequest(BaseModel):
    """Request model for message feedback."""

    vote: Literal["up", "down"]
    preset: str | None = Field(default=None, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)


class MessageFeedback(BaseModel):
    """Feedback payload returned for a message."""

    vote: Literal["up", "down"]
    preset: str | None = None
    comment: str | None = None
    created_at: datetime
    updated_at: datetime


class MessageFeedbackResponse(BaseModel):
    """Response model for feedback submission."""

    message_id: str
    feedback: MessageFeedback
    updated_at: datetime


class ThinkingBlockResponse(BaseModel):
    """Single thinking_content block extracted from display_events."""

    index: int
    id: str | None = None
    content: str


class MessageThinkingResponse(BaseModel):
    """Lazy-loaded thinking_content blocks for one chat message."""

    message_id: str
    thinking_blocks: list[ThinkingBlockResponse]


# ==================== Endpoints ====================


def _list_active_sessions(
    session: Session,
    project_id: str,
    user_id: str,
) -> list[ChatSession]:
    active = latest_active_chat_session(session, project_id=project_id, user_id=user_id)
    return [active] if active is not None else []


def _deactivate_and_create_session(
    session: Session,
    project_id: str,
    user_id: str,
    title: str,
) -> ChatSession:
    lock_active_chat_session(session, user_id=user_id, project_id=project_id)
    current_sessions = _list_active_sessions(session, project_id, user_id)
    deactivated_ids = [existing.id for existing in current_sessions]
    if current_sessions:
        for existing in current_sessions:
            existing.is_active = False
            session.add(existing)
        log_with_context(
            logger,
            20,  # INFO
            "Deactivated current active sessions",
            project_id=project_id,
            user_id=user_id,
            deactivated_count=len(current_sessions),
            latest_session_id=current_sessions[0].id,
        )

    session.flush()
    new_session = ChatSession(
        user_id=user_id,
        project_id=project_id,
        title=title,
        is_active=True,
        message_count=0,
    )
    session.add(new_session)
    session.commit()
    for deactivated_id in deactivated_ids:
        delete_agent_wire_prefix_cache(deactivated_id)
    session.refresh(new_session)
    return new_session


def _create_new_session_sync(
    project_id: str,
    user_id: str,
    title: str,
) -> ChatSession:
    """
    Create a fresh active chat session using a dedicated sync DB session.

    This helper is intended to run in a worker thread so the async API route
    does not execute DB mutation work on the event loop.
    """
    with create_session() as session:
        return _deactivate_and_create_session(session, project_id, user_id, title)


def _should_offload_session_work(session: Session) -> bool:
    """Only offload when running against PostgreSQL production-style sessions."""
    bind = session.get_bind() if hasattr(session, "get_bind") else None
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    return dialect_name == "postgresql"


@router.get("/session/{project_id}", response_model=SessionResponse)
def get_or_create_session(
    project_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    accept_language: Annotated[str | None, Header(alias="Accept-Language")] = None,
):
    """Get or create a chat session for a project."""
    user_id = current_user.id

    log_with_context(
        logger,
        20,  # INFO
        "get_or_create_session called",
        project_id=project_id,
        user_id=user_id,
    )

    # Check if project exists and is not deleted
    verify_project_access_sync(project_id, session, current_user)

    lock_active_chat_session(session, user_id=user_id, project_id=project_id)
    active_sessions = _list_active_sessions(session, project_id, user_id)
    chat_session = active_sessions[0] if active_sessions else None

    if not chat_session:
        lang = resolve_user_language(session, user_id, accept_language)
        session_title = default_chat_session_title(lang)
        log_with_context(
            logger,
            20,  # INFO
            "Creating new chat session",
            project_id=project_id,
            user_id=user_id,
            language=lang,
        )
        chat_session = ChatSession(
            user_id=user_id,
            project_id=project_id,
            title=session_title,
            is_active=True,
            message_count=0,
        )
        session.add(chat_session)
        session.commit()
        session.refresh(chat_session)
    else:
        log_with_context(
            logger,
            20,  # INFO
            "Found existing chat session",
            project_id=project_id,
            user_id=user_id,
            session_id=chat_session.id,
            message_count=chat_session.message_count,
        )

    return SessionResponse(
        id=chat_session.id,
        user_id=chat_session.user_id,
        project_id=chat_session.project_id,
        title=chat_session.title,
        is_active=chat_session.is_active,
        message_count=chat_session.message_count,
        created_at=chat_session.created_at,
        updated_at=chat_session.updated_at,
    )


def serialize_chat_session(chat_session: ChatSession) -> SessionResponse:
    """Serialize a ChatSession row into the shared REST response shape."""
    return SessionResponse(
        id=chat_session.id,
        user_id=chat_session.user_id,
        project_id=chat_session.project_id,
        title=chat_session.title,
        is_active=chat_session.is_active,
        message_count=chat_session.message_count,
        created_at=chat_session.created_at,
        updated_at=chat_session.updated_at,
    )


def _resolve_session_message_anchor(
    session: Session,
    *,
    chat_session_id: str,
    anchor_id: str,
    has_archive: bool,
) -> tuple[datetime, str] | None:
    """Resolve ``(created_at, id)`` for a cursor anchor within ``chat_session_id``."""
    hot_row = session.exec(
        select(ChatMessage.created_at, ChatMessage.id)
        .where(
            ChatMessage.session_id == chat_session_id,
            ChatMessage.id == anchor_id,
        )
        .limit(1)
    ).first()
    if hot_row is not None:
        return hot_row[0], hot_row[1]
    if has_archive:
        cold_row = session.exec(
            select(ChatMessageArchive.created_at, ChatMessageArchive.id)
            .where(
                ChatMessageArchive.session_id == chat_session_id,
                ChatMessageArchive.id == anchor_id,
            )
            .limit(1)
        ).first()
        if cold_row is not None:
            return cold_row[0], cold_row[1]
    return None


def _before_cursor_clause(model: type[ChatMessage] | type[ChatMessageArchive], anchor_ts: datetime, anchor_id: str):
    return or_(
        col(model.created_at) < anchor_ts,
        and_(col(model.created_at) == anchor_ts, col(model.id) < anchor_id),
    )


def _after_cursor_clause(model: type[ChatMessage] | type[ChatMessageArchive], anchor_ts: datetime, anchor_id: str):
    return or_(
        col(model.created_at) > anchor_ts,
        and_(col(model.created_at) == anchor_ts, col(model.id) > anchor_id),
    )


def load_active_session_recent_messages(
    session: Session,
    *,
    project_id: str,
    user_id: str,
    limit: int,
    message_id: str | None = None,
    before_id: str | None = None,
    after_id: str | None = None,
    include_thinking: bool = True,
) -> tuple[SessionResponse | None, list[MessageResponse], bool]:
    """Read active session metadata and slimmed messages across hot + cold tables.

    Supports:
    - Default (no cursor): latest ``limit`` messages in chronological order.
    - ``message_id``: targeted single-message hydration in the active session.
    - ``before_id``: up to ``limit`` messages strictly older than ``(created_at, id)``
      in chronological order with accurate ``has_more``.
    - ``after_id``: up to ``limit`` messages strictly newer than ``(created_at, id)``
      in chronological order with accurate ``has_more``.
    - Missing ``before_id`` / ``after_id`` anchor gracefully falls back to latest ``limit``.
    - ``include_thinking=False``: projects ``thinking_content`` blocks to lightweight stubs.
    """
    active_sessions = _list_active_sessions(session, project_id, user_id)
    chat_session = active_sessions[0] if active_sessions else None

    if not chat_session:
        return None, [], False

    has_archive = has_chat_message_archive_table(session.connection())

    cursor_mode: Literal["latest", "before", "after"] = "latest"
    anchor: tuple[datetime, str] | None = None
    if message_id is None:
        if before_id is not None:
            anchor = _resolve_session_message_anchor(
                session,
                chat_session_id=chat_session.id,
                anchor_id=before_id,
                has_archive=has_archive,
            )
            if anchor is not None:
                cursor_mode = "before"
        elif after_id is not None:
            anchor = _resolve_session_message_anchor(
                session,
                chat_session_id=chat_session.id,
                anchor_id=after_id,
                has_archive=has_archive,
            )
            if anchor is not None:
                cursor_mode = "after"

    fetch_limit = 1 if message_id is not None else limit + 1

    hot_load_cols = load_only(
        ChatMessage.id,
        ChatMessage.session_id,
        ChatMessage.role,
        ChatMessage.content,
        ChatMessage.tool_calls,
        ChatMessage.message_metadata,
        ChatMessage.created_at,
    )
    cold_load_cols = load_only(
        ChatMessageArchive.id,
        ChatMessageArchive.session_id,
        ChatMessageArchive.role,
        ChatMessageArchive.content,
        ChatMessageArchive.tool_calls,
        ChatMessageArchive.message_metadata,
        ChatMessageArchive.created_at,
    )

    if cursor_mode == "after" and anchor is not None:
        anchor_ts, anchor_id = anchor
        hot_stmt = (
            select(ChatMessage)
            .options(hot_load_cols)
            .where(
                ChatMessage.session_id == chat_session.id,
                _after_cursor_clause(ChatMessage, anchor_ts, anchor_id),
            )
            .order_by(col(ChatMessage.created_at).asc(), col(ChatMessage.id).asc())
            .limit(fetch_limit)
        )
        hot_messages: list[ChatMessage | ChatMessageArchive] = list(session.exec(hot_stmt).all())
        has_more = len(hot_messages) > limit
        messages: list[ChatMessage | ChatMessageArchive] = hot_messages[:limit]

        if has_archive:
            cold_after_clause = _after_cursor_clause(ChatMessageArchive, anchor_ts, anchor_id)
            cold_min_row = session.exec(
                select(ChatMessageArchive.created_at, ChatMessageArchive.id)
                .where(
                    ChatMessageArchive.session_id == chat_session.id,
                    cold_after_clause,
                )
                .order_by(col(ChatMessageArchive.created_at).asc(), col(ChatMessageArchive.id).asc())
                .limit(1)
            ).first()
            if cold_min_row is not None:
                cold_min_key = (cold_min_row[0], cold_min_row[1])
                hot_ids = [msg.id for msg in hot_messages]
                newest_hot_key = (
                    (hot_messages[-1].created_at, hot_messages[-1].id) if hot_messages else None
                )
                interleaved = newest_hot_key is not None and cold_min_key < newest_hot_key

                if len(hot_messages) == limit and not interleaved:
                    newer_cold_stmt = select(ChatMessageArchive.id).where(
                        ChatMessageArchive.session_id == chat_session.id,
                        cold_after_clause,
                    )
                    if hot_ids:
                        newer_cold_stmt = newer_cold_stmt.where(
                            col(ChatMessageArchive.id).notin_(hot_ids)
                        )
                    has_more = session.exec(newer_cold_stmt.limit(1)).first() is not None
                elif len(hot_messages) < limit or interleaved:
                    cold_stmt = (
                        select(ChatMessageArchive)
                        .options(cold_load_cols)
                        .where(
                            ChatMessageArchive.session_id == chat_session.id,
                            cold_after_clause,
                        )
                    )
                    if hot_ids:
                        cold_stmt = cold_stmt.where(col(ChatMessageArchive.id).notin_(hot_ids))
                    cold_stmt = cold_stmt.order_by(
                        col(ChatMessageArchive.created_at).asc(),
                        col(ChatMessageArchive.id).asc(),
                    ).limit(fetch_limit)
                    cold_messages = list(session.exec(cold_stmt).all())
                    if cold_messages:
                        by_id: dict[str, ChatMessage | ChatMessageArchive] = {
                            msg.id: msg for msg in cold_messages
                        }
                        for msg in hot_messages:
                            by_id[msg.id] = msg
                        merged_asc = sorted(by_id.values(), key=lambda msg: (msg.created_at, msg.id))
                        has_more = len(merged_asc) > limit
                        messages = merged_asc[:limit]
    else:
        # Keep completion hydration / latest / before_id scoped to the active session.
        stmt = (
            select(ChatMessage)
            .options(hot_load_cols)
            .where(ChatMessage.session_id == chat_session.id)
        )
        if message_id is not None:
            stmt = stmt.where(ChatMessage.id == message_id)
        elif cursor_mode == "before" and anchor is not None:
            stmt = stmt.where(_before_cursor_clause(ChatMessage, anchor[0], anchor[1]))
        stmt = stmt.order_by(ChatMessage.created_at.desc(), desc(ChatMessage.id)).limit(fetch_limit)
        hot_messages = list(session.exec(stmt).all())

        # Transparent cold-archive fallback:
        # - For targeted `message_id`, fall back to cold only when absent from hot.
        # - For recent / before_id windows, use a 1-row index-only watermark on
        #   (session_id, created_at, id) so hot-only and strictly-newer hot windows avoid
        #   full-row cold fetches while interleaved windows still merge cold rows.
        has_more = message_id is None and len(hot_messages) > limit
        messages = list(reversed(hot_messages[:limit]))

        if has_archive:
            if message_id is not None:
                if not hot_messages:
                    cold_stmt = (
                        select(ChatMessageArchive)
                        .options(cold_load_cols)
                        .where(
                            ChatMessageArchive.session_id == chat_session.id,
                            ChatMessageArchive.id == message_id,
                        )
                        .limit(1)
                    )
                    cold_messages = list(session.exec(cold_stmt).all())
                    messages = cold_messages
                    has_more = False
            else:
                cold_before_clause = (
                    _before_cursor_clause(ChatMessageArchive, anchor[0], anchor[1])
                    if cursor_mode == "before" and anchor is not None
                    else None
                )
                watermark_stmt = select(ChatMessageArchive.created_at, ChatMessageArchive.id).where(
                    ChatMessageArchive.session_id == chat_session.id
                )
                if cold_before_clause is not None:
                    watermark_stmt = watermark_stmt.where(cold_before_clause)
                watermark_row = session.exec(
                    watermark_stmt.order_by(
                        ChatMessageArchive.created_at.desc(), desc(ChatMessageArchive.id)
                    ).limit(1)
                ).first()
                if watermark_row is not None:
                    cold_watermark = (watermark_row[0], watermark_row[1])
                    hot_ids = [msg.id for msg in hot_messages]
                    oldest_hot_key = (
                        (hot_messages[-1].created_at, hot_messages[-1].id) if hot_messages else None
                    )
                    interleaved = oldest_hot_key is not None and cold_watermark > oldest_hot_key

                    if len(hot_messages) == limit and not interleaved:
                        older_cold_stmt = select(ChatMessageArchive.id).where(
                            ChatMessageArchive.session_id == chat_session.id
                        )
                        if cold_before_clause is not None:
                            older_cold_stmt = older_cold_stmt.where(cold_before_clause)
                        if hot_ids:
                            older_cold_stmt = older_cold_stmt.where(
                                col(ChatMessageArchive.id).notin_(hot_ids)
                            )
                        has_more = session.exec(older_cold_stmt.limit(1)).first() is not None
                    elif len(hot_messages) < limit or interleaved:
                        cold_stmt = (
                            select(ChatMessageArchive)
                            .options(cold_load_cols)
                            .where(ChatMessageArchive.session_id == chat_session.id)
                        )
                        if cold_before_clause is not None:
                            cold_stmt = cold_stmt.where(cold_before_clause)
                        if hot_ids:
                            cold_stmt = cold_stmt.where(col(ChatMessageArchive.id).notin_(hot_ids))
                        cold_stmt = cold_stmt.order_by(
                            ChatMessageArchive.created_at.desc(), desc(ChatMessageArchive.id)
                        ).limit(fetch_limit)
                        cold_messages = list(session.exec(cold_stmt).all())
                        if cold_messages:
                            by_id = {msg.id: msg for msg in cold_messages}
                            # Prefer hot row when an ID temporarily exists in both tables during archival.
                            for msg in hot_messages:
                                by_id[msg.id] = msg
                            merged_asc = sorted(
                                by_id.values(), key=lambda msg: (msg.created_at, msg.id)
                            )
                            has_more = len(merged_asc) > limit
                            messages = merged_asc[-limit:]

    serialized = [
        MessageResponse(
            id=msg.id,
            session_id=msg.session_id,
            role=msg.role,
            content=msg.content,
            tool_calls=client_tool_calls(msg.tool_calls),
            metadata=client_message_metadata(
                msg.message_metadata,
                include_thinking=include_thinking,
            ),
            created_at=msg.created_at,
        )
        for msg in messages
    ]
    return serialize_chat_session(chat_session), serialized, has_more


@router.get("/session/{project_id}/recent", response_model=list[MessageResponse])
def get_recent_messages(
    project_id: str,
    response: Response,
    limit: int = Query(20, ge=1, le=100),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    message_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    before_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    after_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    include_thinking: Annotated[
        bool,
        Query(description="Whether to include full thinking_content text in display_events (default: true)"),
    ] = True,
):
    """Get recent history, cursor-paginated slice, or one known message in the active session."""
    user_id = current_user.id

    # Check if project exists and is not deleted
    verify_project_access_sync(project_id, session, current_user)

    _, serialized, has_more = load_active_session_recent_messages(
        session,
        project_id=project_id,
        user_id=user_id,
        limit=limit,
        message_id=message_id,
        before_id=before_id,
        after_id=after_id,
        include_thinking=include_thinking,
    )
    response.headers["X-Has-More"] = "true" if has_more else "false"
    return serialized


@router.get("/messages/{message_id}/thinking", response_model=MessageThinkingResponse)
def get_message_thinking(
    message_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Lazy-load full thinking_content blocks for one chat message."""
    message: ChatMessage | ChatMessageArchive | None = session.exec(
        select(ChatMessage)
        .options(
            load_only(
                ChatMessage.id,
                ChatMessage.session_id,
                ChatMessage.message_metadata,
            )
        )
        .where(ChatMessage.id == message_id)
        .limit(1)
    ).first()
    if message is None and has_chat_message_archive_table(session.connection()):
        message = session.exec(
            select(ChatMessageArchive)
            .options(
                load_only(
                    ChatMessageArchive.id,
                    ChatMessageArchive.session_id,
                    ChatMessageArchive.message_metadata,
                )
            )
            .where(ChatMessageArchive.id == message_id)
            .limit(1)
        ).first()
    if message is None:
        raise APIException(
            error_code=ErrorCode.CHAT_MESSAGE_NOT_FOUND,
            status_code=404,
        )

    chat_session = session.get(ChatSession, message.session_id)
    if chat_session is None:
        raise APIException(
            error_code=ErrorCode.CHAT_MESSAGE_NOT_FOUND,
            status_code=404,
        )

    project = session.get(Project, chat_session.project_id)
    if (
        project is None
        or project.is_deleted
        or (project.owner_id != current_user.id and not current_user.is_superuser)
        or (chat_session.user_id != current_user.id and not current_user.is_superuser)
    ):
        raise APIException(
            error_code=ErrorCode.CHAT_MESSAGE_NOT_FOUND,
            status_code=404,
        )

    thinking_blocks: list[ThinkingBlockResponse] = []
    if message.message_metadata:
        try:
            parsed = json.loads(message.message_metadata)
        except ValueError:
            parsed = None
        display_events = parsed.get("display_events") if isinstance(parsed, dict) else None
        if isinstance(display_events, list):
            thinking_index = 0
            for ev in display_events:
                if isinstance(ev, dict) and ev.get("type") == "thinking_content":
                    raw_content = ev.get("content", "")
                    content = raw_content if isinstance(raw_content, str) else ""
                    raw_id = ev.get("id")
                    thinking_blocks.append(
                        ThinkingBlockResponse(
                            index=thinking_index,
                            id=raw_id if isinstance(raw_id, str) else None,
                            content=content,
                        )
                    )
                    thinking_index += 1

    return MessageThinkingResponse(
        message_id=message.id,
        thinking_blocks=thinking_blocks,
    )


@router.post("/messages/{message_id}/feedback", response_model=MessageFeedbackResponse)
def submit_message_feedback(
    message_id: str,
    request: MessageFeedbackRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Submit feedback for a chat message."""
    result = chat_feedback_service.submit_feedback(
        session=session,
        current_user=current_user,
        message_id=message_id,
        vote=request.vote,
        preset=request.preset,
        comment=request.comment,
    )
    return MessageFeedbackResponse(**result)


@router.delete("/session/{project_id}")
def clear_session(
    project_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Clear all messages in a session."""
    user_id = current_user.id

    log_with_context(
        logger,
        20,  # INFO
        "clear_session called",
        project_id=project_id,
        user_id=user_id,
    )

    # Check if project exists and is not deleted
    project = session.get(Project, project_id)
    if not project or project.owner_id != user_id:
        log_with_context(
            logger,
            40,  # ERROR
            "clear_session: Not authorized",
            project_id=project_id,
            user_id=user_id,
        )
        raise APIException(error_code=ErrorCode.NOT_AUTHORIZED, status_code=403)
    if project.is_deleted:
        log_with_context(
            logger,
            40,  # ERROR
            "clear_session: Project not found (deleted)",
            project_id=project_id,
            user_id=user_id,
        )
        raise APIException(error_code=ErrorCode.PROJECT_NOT_FOUND, status_code=404)

    active_sessions = _list_active_sessions(session, project_id, user_id)
    chat_session = active_sessions[0] if active_sessions else None

    if not chat_session:
        log_with_context(
            logger,
            20,  # INFO
            "clear_session: No session to clear",
            project_id=project_id,
            user_id=user_id,
        )
        return {"success": True, "message": "No session to clear"}

    cleared_count = int(
        session.exec(
            select(func.count())
            .select_from(ChatMessage)
            .where(ChatMessage.session_id == chat_session.id)
        ).one()
    )
    has_archive_table = has_chat_message_archive_table(session.connection())
    if has_archive_table:
        cleared_count += int(
            session.exec(
                select(func.count())
                .select_from(ChatMessageArchive)
                .where(
                    ChatMessageArchive.session_id == chat_session.id,
                    ~exists(select(literal(1)).where(ChatMessage.id == ChatMessageArchive.id)),
                )
            ).one()
        )
    # Delete hot chat_message FIRST, then cold chat_message_archive, then ux_summary.
    # Matching archival's hot -> cold lock order prevents both deadlocks and ghost
    # resurrection where an in-flight archival commits rows to chat_message_archive
    # after clear_session already swept the cold table.
    session.exec(
        delete(ChatMessage).where(ChatMessage.session_id == chat_session.id)
    )
    if has_archive_table:
        session.exec(
            delete(ChatMessageArchive).where(ChatMessageArchive.session_id == chat_session.id)
        )
    if has_chat_message_ux_summary_table(session.connection()):
        session.exec(
            delete(ChatMessageUxSummary).where(ChatMessageUxSummary.session_id == chat_session.id)
        )

    chat_session.message_count = 0
    chat_session.updated_at = utcnow()
    cleared_session_id = chat_session.id
    session.commit()
    delete_agent_wire_prefix_cache(cleared_session_id)

    log_with_context(
        logger,
        20,  # INFO
        "clear_session completed",
        project_id=project_id,
        user_id=user_id,
        session_id=chat_session.id,
        cleared_count=cleared_count,
    )

    return {"success": True, "message": f"Cleared {cleared_count} messages"}


@router.post("/session/{project_id}/new", response_model=SessionResponse)
def create_new_session(
    project_id: str,
    title: str | None = None,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    accept_language: Annotated[str | None, Header(alias="Accept-Language")] = None,
):
    """Create a new chat session (deactivates current one)."""
    user_id = current_user.id

    # Check if project exists and is not deleted before reading user preferences.
    verify_project_access_sync(project_id, session, current_user)
    effective_title = (
        title
        if title is not None and title.strip()
        else new_chat_session_title(resolve_user_language(session, user_id, accept_language))
    )

    log_with_context(
        logger,
        20,  # INFO
        "create_new_session called",
        project_id=project_id,
        user_id=user_id,
        title=effective_title,
    )

    # Route is sync `def` (already executed on AnyIO's worker threadpool), so reuse
    # the request's DB session directly instead of opening a second PG connection.
    new_session = _deactivate_and_create_session(session, project_id, user_id, effective_title)

    log_with_context(
        logger,
        20,  # INFO
        "create_new_session completed",
        project_id=project_id,
        user_id=user_id,
        new_session_id=new_session.id,
        title=effective_title,
    )

    return SessionResponse(
        id=new_session.id,
        user_id=new_session.user_id,
        project_id=new_session.project_id,
        title=new_session.title,
        is_active=new_session.is_active,
        message_count=new_session.message_count,
        created_at=new_session.created_at,
        updated_at=new_session.updated_at,
    )
