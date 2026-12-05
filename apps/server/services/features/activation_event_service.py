"""
Activation event service.

Provides milestone recording and funnel aggregation for first-day activation analytics.
"""

import logging
import threading
from collections import OrderedDict
from datetime import timedelta
from typing import TypedDict

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from config.datetime_utils import beijing_day_bounds, utcnow
from models import (
    ACTIVATION_EVENT_AI_FILE_OPENED,
    ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED,
    ACTIVATION_EVENT_FIRST_AI_MESSAGE_SENT,
    ACTIVATION_EVENT_FIRST_AI_REPLY_SUCCEEDED,
    ACTIVATION_EVENT_NAMES,
    ACTIVATION_EVENT_PROJECT_CREATED,
    ACTIVATION_EVENT_SIGNUP_SUCCESS,
    CHANGE_SOURCE_AI,
    CLIENT_REPORTED_ACTIVATION_EVENTS,
    ActivationEvent,
    File,
    FileVersion,
    Project,
    User,
)
from services.infra.process_table_cache import (
    engine_cache_key,
    register_table_cache_invalidator,
)
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

# 后台漏斗：同一批新注册用户 24 小时内走到各步的人数。最后一步（AI 写进了作品文件）
# 就是激活定义，见 feature/2026-10-19-first-message-activation-events.md。走到后面一步的人
# 也计入前面每一步（发过 AI 消息必然有作品），所以各步只减不增。手动保存（first_file_saved）
# 不在这条 AI 激活链上，用 AI 的作者会跳过它，故不列入。
ACTIVATION_FUNNEL_ORDER = [
    ACTIVATION_EVENT_SIGNUP_SUCCESS,
    ACTIVATION_EVENT_PROJECT_CREATED,
    ACTIVATION_EVENT_FIRST_AI_MESSAGE_SENT,
    ACTIVATION_EVENT_FIRST_AI_REPLY_SUCCEEDED,
    ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED,
]
ACTIVATION_FUNNEL_COHORT_HOURS = 24

ACTIVATION_FUNNEL_LABELS = {
    ACTIVATION_EVENT_SIGNUP_SUCCESS: "Signup Success",
    ACTIVATION_EVENT_PROJECT_CREATED: "Project Created",
    ACTIVATION_EVENT_FIRST_AI_MESSAGE_SENT: "First AI Message Sent",
    ACTIVATION_EVENT_FIRST_AI_REPLY_SUCCEEDED: "First AI Reply Succeeded",
    ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED: "First AI Action Accepted",
}

class ActivationFunnelStep(TypedDict):
    """Single funnel step statistics."""

    event_name: str
    label: str
    users: int
    conversion_from_previous: float | None
    drop_off_from_previous: int | None


class ActivationFunnelStats(TypedDict):
    """Activation funnel statistics payload."""

    window_days: int
    period_start: str
    period_end: str
    steps: list[ActivationFunnelStep]
    activation_rate: float


def furthest_funnel_steps(rows, *, observation: timedelta) -> dict[str, int]:
    """Each user's furthest ``ACTIVATION_FUNNEL_ORDER`` index reached within ``observation`` of signup.

    ``rows`` are ``(user_id, event_name, event_at, signed_up_at)``; events outside the
    observation window or missing a timestamp do not count.
    """
    step_index = {event_name: index for index, event_name in enumerate(ACTIVATION_FUNNEL_ORDER)}
    furthest: dict[str, int] = {}
    for user_id, event_name, event_at, signed_up_at in rows:
        index = step_index.get(event_name)
        if index is None or event_at is None or signed_up_at is None or event_at - signed_up_at > observation:
            continue
        furthest[user_id] = max(furthest.get(user_id, 0), index)
    return furthest


_RECORDED_EVENTS_MAX_SIZE = 10_000
_recorded_events_lock = threading.Lock()
_recorded_events_cache: OrderedDict[tuple[int, str, str], None] = OrderedDict()


def _invalidate_recorded_events_for_engine(engine_id: int) -> None:
    with _recorded_events_lock:
        for key in [k for k in _recorded_events_cache if k[0] == engine_id]:
            _recorded_events_cache.pop(key, None)


def clear_recorded_events_cache() -> None:
    """Clear the process-local monotonic activation-event cache."""
    with _recorded_events_lock:
        _recorded_events_cache.clear()


register_table_cache_invalidator(
    "activation_event",
    _invalidate_recorded_events_for_engine,
    destructive_only=True,
)


def _cache_key(session: Session, user_id: str, event_name: str) -> tuple[int, str, str]:
    return (engine_cache_key(session), user_id, event_name)


def _is_recorded_cached(key: tuple[int, str, str]) -> bool:
    with _recorded_events_lock:
        if key in _recorded_events_cache:
            _recorded_events_cache.move_to_end(key)
            return True
    return False


def _mark_recorded_cached(key: tuple[int, str, str]) -> None:
    with _recorded_events_lock:
        _recorded_events_cache[key] = None
        _recorded_events_cache.move_to_end(key)
        while len(_recorded_events_cache) > _RECORDED_EVENTS_MAX_SIZE:
            _recorded_events_cache.popitem(last=False)


class ActivationEventService:
    """Service for recording and querying activation milestone events."""

    def record_once(
        self,
        session: Session,
        *,
        user_id: str,
        event_name: str,
        project_id: str | None = None,
        event_metadata: dict | None = None,
    ) -> ActivationEvent:
        """
        Record an activation event once per user/event pair.

        Duplicate records are ignored and the existing event is returned.
        """
        if event_name not in ACTIVATION_EVENT_NAMES:
            raise ValueError(f"Unsupported activation event: {event_name}")

        key = _cache_key(session, user_id, event_name)
        existing = session.exec(
            select(ActivationEvent).where(
                ActivationEvent.user_id == user_id,
                ActivationEvent.event_name == event_name,
            )
        ).first()
        if existing:
            _mark_recorded_cached(key)
            return existing

        event = ActivationEvent(
            user_id=user_id,
            project_id=project_id,
            event_name=event_name,
            event_metadata=event_metadata or {},
        )
        session.add(event)

        try:
            session.commit()
            session.refresh(event)
            _mark_recorded_cached(key)
            return event
        except IntegrityError:
            # Another concurrent request already created the same milestone.
            session.rollback()
            existing = session.exec(
                select(ActivationEvent).where(
                    ActivationEvent.user_id == user_id,
                    ActivationEvent.event_name == event_name,
                )
            ).first()
            if existing:
                _mark_recorded_cached(key)
                return existing
            raise

    def record_once_best_effort(
        self,
        session: Session,
        *,
        user_id: str,
        event_name: str,
        project_id: str | None = None,
        event_metadata: dict | None = None,
    ) -> None:
        """``record_once`` for observation points that must never fail the user's request."""
        if event_name in ACTIVATION_EVENT_NAMES and _is_recorded_cached(
            _cache_key(session, user_id, event_name)
        ):
            return
        try:
            self.record_once(
                session,
                user_id=user_id,
                event_name=event_name,
                project_id=project_id,
                event_metadata=event_metadata,
            )
        except Exception as exc:
            session.rollback()
            log_with_context(
                logger,
                logging.WARNING,
                "Failed to record activation event",
                user_id=user_id,
                project_id=project_id,
                event_name=event_name,
                error=str(exc),
                error_type=type(exc).__name__,
            )

    def record_ai_write_accepted(
        self,
        session: Session,
        *,
        user_id: str | None,
        project_id: str | None,
        file_id: str,
        file_type: str | None,
        tool: str,
    ) -> None:
        """Record ``first_ai_action_accepted`` after an agent tool wrote content.

        Agent tools persist content before any review, and the review flow only
        reaches the REST update when the user rejected something, so the agent
        write itself is the reliable signal. Best effort: the content is
        already committed, so a failure here is logged and swallowed.
        """
        if not user_id:
            return
        try:
            self.record_once(
                session,
                user_id=user_id,
                event_name=ACTIVATION_EVENT_FIRST_AI_ACTION_ACCEPTED,
                project_id=project_id,
                event_metadata={
                    "file_id": file_id,
                    "file_type": file_type,
                    "via": "agent_tool",
                    "tool": tool,
                },
            )
        except Exception as exc:
            session.rollback()
            log_with_context(
                logger,
                logging.WARNING,
                "Failed to record AI activation event from agent tool",
                user_id=user_id,
                project_id=project_id,
                file_id=file_id,
                tool=tool,
                error=str(exc),
                error_type=type(exc).__name__,
            )

    def record_client_event(
        self,
        session: Session,
        *,
        user_id: str,
        event_name: str,
        project_id: str | None,
        file_id: str | None,
        event_metadata: dict,
    ) -> bool:
        """Record a screen milestone the web app reported; returns whether the account now has it.

        The client only names the event and sends enum/boolean metadata. Ownership is
        checked here: a project the account does not own is dropped, and ``ai_file_opened``
        only counts an owned, live file that has at least one AI-persisted version (its
        ``file_type`` is read from the stored file). Anything else returns ``False``
        without writing, so the endpoint never reveals another account's files.
        """
        if event_name not in CLIENT_REPORTED_ACTIVATION_EVENTS:
            raise ValueError(f"Activation event is not client-reported: {event_name}")

        metadata = dict(event_metadata)
        if event_name == ACTIVATION_EVENT_AI_FILE_OPENED:
            file = session.get(File, file_id) if file_id else None
            project = session.get(Project, file.project_id) if file is not None else None
            if (
                file is None
                or file.is_deleted
                or project is None
                or project.is_deleted
                or project.owner_id != user_id
            ):
                return False
            has_ai_version = session.exec(
                select(FileVersion.id)
                .where(FileVersion.file_id == file.id, FileVersion.change_source == CHANGE_SOURCE_AI)
                .limit(1)
            ).first()
            if has_ai_version is None:
                return False
            project_id = project.id
            metadata["file_type"] = file.file_type
        elif project_id is not None:
            project = session.get(Project, project_id)
            if project is None or project.owner_id != user_id:
                project_id = None

        self.record_once(
            session,
            user_id=user_id,
            event_name=event_name,
            project_id=project_id,
            event_metadata=metadata,
        )
        return True

    def get_funnel_stats(self, session: Session, *, days: int = 7) -> ActivationFunnelStats:
        """New-user funnel: of the customers who signed up in the window, how many got at least
        as far as each step within ``ACTIVATION_FUNNEL_COHORT_HOURS`` of signing up.

        The cohort is the user table (not ``signup_success`` rows), so accounts created by
        any path count. A user who reached a later step counts for every earlier one (a first
        work created automatically records no ``project_created``), so the steps never grow.
        Users who signed up less than a day ago are still being observed.
        """
        window_days = max(1, min(days, 90))
        period_end = utcnow()
        # Window starts at 00:00 Beijing time, window_days - 1 days ago.
        period_start = beijing_day_bounds(period_end - timedelta(days=window_days - 1))[0]
        start, end = period_start.replace(tzinfo=None), period_end.replace(tzinfo=None)
        customer_cohort = (
            User.is_superuser.is_(False),
            User.created_at >= start,
            User.created_at <= end,
        )

        cohort_size = int(session.exec(select(func.count(User.id)).where(*customer_cohort)).one() or 0)
        rows = session.exec(
            select(ActivationEvent.user_id, ActivationEvent.event_name, ActivationEvent.created_at, User.created_at)
            .join(User, User.id == ActivationEvent.user_id)
            .where(*customer_cohort, ActivationEvent.event_name.in_(ACTIVATION_FUNNEL_ORDER[1:]))
        ).all()
        furthest = furthest_funnel_steps(rows, observation=timedelta(hours=ACTIVATION_FUNNEL_COHORT_HOURS))

        steps: list[ActivationFunnelStep] = []
        previous_count: int | None = None

        for index, event_name in enumerate(ACTIVATION_FUNNEL_ORDER):
            count = cohort_size if index == 0 else sum(1 for reached in furthest.values() if reached >= index)

            conversion: float | None = None
            drop_off: int | None = None
            if previous_count is not None:
                conversion = round(count / previous_count, 4) if previous_count > 0 else 0.0
                drop_off = max(previous_count - count, 0)

            steps.append(
                ActivationFunnelStep(
                    event_name=event_name,
                    label=ACTIVATION_FUNNEL_LABELS[event_name],
                    users=count,
                    conversion_from_previous=conversion,
                    drop_off_from_previous=drop_off,
                )
            )
            previous_count = count

        final_users = steps[-1]["users"] if steps else 0
        activation_rate = round(final_users / cohort_size, 4) if cohort_size > 0 else 0.0

        return ActivationFunnelStats(
            window_days=window_days,
            period_start=period_start.isoformat(),
            period_end=period_end.isoformat(),
            steps=steps,
            activation_rate=activation_rate,
        )


activation_event_service = ActivationEventService()
