"""
Admin Subscription Management API endpoints.

This module contains all subscription management endpoints for admin operations.
"""
import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import and_, or_
from sqlmodel import Session, col, func, select

from config.datetime_utils import normalize_datetime_to_utc, utcnow
from core.error_codes import ErrorCode
from core.error_handler import APIException
from database import get_session
from models import User
from models.subscription import SubscriptionHistory, SubscriptionPlan, UserSubscription
from services.admin_audit_service import admin_audit_service
from services.core.auth_service import get_current_superuser
from services.subscription.subscription_service import subscription_service
from utils.logger import get_logger, log_with_context

from .schemas import SubscriptionListResponse, SubscriptionUpdateRequest

logger = get_logger(__name__)

router = APIRouter(tags=["admin-subscriptions"])
STATUS_ALIASES = {
    "active": "active",
    "expired": "expired",
    "past_due": "expired",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}
EXPIRING_SOON_DAYS = 7


def _normalize_status(status_value: str) -> str:
    normalized = STATUS_ALIASES.get(status_value.lower())
    if not normalized:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid subscription status: {status_value}",
        )
    return normalized


def _is_test_account(user: User) -> bool:
    """Only the explicitly reserved test domain carries the legacy test badge."""
    return user.email.lower().endswith("@example.com")


def _resolve_effective_status(sub: UserSubscription, now: datetime) -> str:
    """Resolve semantic status used by UI filtering/display."""
    normalized = STATUS_ALIASES.get(sub.status.lower(), sub.status.lower())
    if normalized != "active":
        return normalized
    return "expired" if normalize_datetime_to_utc(sub.current_period_end) <= now else "active"


def _grant_source(metadata: object) -> str:
    if not isinstance(metadata, dict):
        return "unknown"
    source = metadata.get("source")
    if source == "redemption_code":
        return "redemption"
    if source == "admin_update":
        return "admin"
    order_id = metadata.get("payment_order_id")
    if isinstance(order_id, str) and order_id:
        return "payment"
    return "unknown"


# ==================== Subscription Management ====================


@router.get("/subscriptions", response_model=SubscriptionListResponse)
def list_subscriptions(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    status_filter: str | None = Query(None, alias="status", description="Filter by status"),
    search: str | None = Query(None, max_length=100, description="Search by username or email"),
    current_user: User = Depends(get_current_superuser),
    session: Session = Depends(get_session),
):
    """List recorded non-free subscriptions and summarize all search matches."""
    normalized_status = (
        status_filter.strip().lower() if status_filter else None
    )
    if normalized_status is not None and normalized_status != "expiring_soon":
        normalized_status = _normalize_status(normalized_status)
    now = utcnow()
    # Subscription period columns are stored as naive UTC.
    cutoff = now.replace(tzinfo=None)
    period_end = col(UserSubscription.current_period_end)
    stored_status = func.lower(col(UserSubscription.status))
    active = and_(stored_status == "active", period_end > cutoff)
    status_conditions = {
        "active": active,
        "expiring_soon": and_(active, period_end <= cutoff + timedelta(days=EXPIRING_SOON_DAYS)),
        "expired": or_(stored_status.in_(("expired", "past_due")), and_(stored_status == "active", period_end <= cutoff)),
        "cancelled": stored_status.in_(("cancelled", "canceled")),
    }

    # Use the same membership and search scope for cards, total and page rows.
    conditions = [SubscriptionPlan.name != "free"]
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        conditions.append(or_(User.username.ilike(pattern), User.email.ilike(pattern)))

    total_count = func.count()
    if normalized_status is not None:
        total_count = total_count.filter(status_conditions[normalized_status])
    counts = session.exec(
        select(
            total_count.label("total"),
            *[func.count().filter(condition).label(name) for name, condition in status_conditions.items()],
        )
        .select_from(UserSubscription)
        .join(User, User.id == UserSubscription.user_id)
        .join(SubscriptionPlan, SubscriptionPlan.id == UserSubscription.plan_id)
        .where(*conditions)
    ).one()

    # The current period can contain multiple grants when renewed. Only expose the
    # source of the most recent grant in that period, even if its source is unknown.
    latest_grant = (
        select(SubscriptionHistory.event_metadata)
        .where(
            SubscriptionHistory.user_id == UserSubscription.user_id,
            SubscriptionHistory.plan_name == SubscriptionPlan.name,
            SubscriptionHistory.start_date == UserSubscription.current_period_start,
            col(SubscriptionHistory.action).in_(("created", "upgraded", "renewed")),
        )
        .correlate(UserSubscription, SubscriptionPlan)
        .order_by(col(SubscriptionHistory.created_at).desc(), col(SubscriptionHistory.id).desc())
        .limit(1)
        .scalar_subquery()
    )
    if normalized_status is not None:
        conditions.append(status_conditions[normalized_status])
    rows = session.exec(
        select(User, UserSubscription, SubscriptionPlan, latest_grant)
        .select_from(UserSubscription)
        .join(User, User.id == UserSubscription.user_id)
        .join(SubscriptionPlan, SubscriptionPlan.id == UserSubscription.plan_id)
        .where(*conditions)
        .order_by(col(User.created_at).desc(), col(User.id).desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    result = [
        {
            **sub.model_dump(),
            "status": STATUS_ALIASES.get(sub.status.lower(), sub.status),
            "username": user.username,
            "email": user.email,
            "plan_name": plan.name,
            "plan_display_name": plan.display_name,
            "plan_display_name_en": plan.display_name_en,
            "effective_status": _resolve_effective_status(sub, now),
            "effective_plan_name": plan.name,
            "effective_plan_display_name": plan.display_name,
            "effective_plan_display_name_en": plan.display_name_en,
            "has_subscription_record": True,
            "is_test_account": _is_test_account(user),
            "grant_source": _grant_source(metadata),
        }
        for user, sub, plan, metadata in rows
    ]

    log_with_context(
        logger,
        logging.INFO,
        "Retrieved subscriptions list",
        user_id=current_user.id,
        count=len(result),
        page=page,
    )

    return SubscriptionListResponse(
        items=result,
        total=counts.total,
        page=page,
        page_size=page_size,
        summary={name: getattr(counts, name) for name in status_conditions},
    )


@router.get("/subscriptions/{user_id}")
def get_user_subscription(
    user_id: str,
    current_user: User = Depends(get_current_superuser),
    session: Session = Depends(get_session),
):
    """
    Get a user's subscription details.

    Requires superuser privileges.
    """
    sub = session.exec(
        select(UserSubscription).where(UserSubscription.user_id == user_id)
    ).first()
    if not sub:
        raise APIException(
            error_code=ErrorCode.NOT_FOUND,
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found"
        )

    plan = session.get(SubscriptionPlan, sub.plan_id)

    log_with_context(
        logger,
        logging.INFO,
        "Retrieved user subscription",
        user_id=current_user.id,
        target_user_id=user_id,
    )

    return {
        "subscription": sub.model_dump(),
        "plan": plan.model_dump() if plan else None,
    }


@router.put("/subscriptions/{user_id}")
def update_user_subscription(
    user_id: str,
    request: SubscriptionUpdateRequest,
    http_request: Request,
    current_user: User = Depends(get_current_superuser),
    session: Session = Depends(get_session),
):
    """
    Modify a user's subscription.

    Requires superuser privileges.
    """
    user = session.get(User, user_id)
    if not user:
        raise APIException(
            error_code=ErrorCode.NOT_FOUND,
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )

    sub = session.exec(
        select(UserSubscription).where(UserSubscription.user_id == user_id)
    ).first()
    if not sub:
        subscription_service.ensure_user_subscription_and_quota(
            session=session,
            user_id=user_id,
            source="admin_update_bootstrap",
            commit=False,
        )
        sub = session.exec(
            select(UserSubscription).where(UserSubscription.user_id == user_id)
        ).first()
        if not sub:
            raise APIException(
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to bootstrap missing subscription record",
            )

    old_plan = session.get(SubscriptionPlan, sub.plan_id)
    old_value = {
        "plan": old_plan.name if old_plan else None,
        "status": sub.status,
        "period_end": str(sub.current_period_end)
    }

    has_plan = request.plan_name is not None
    has_duration = request.duration_days is not None
    normalized_status = _normalize_status(request.status) if request.status else None

    if has_plan != has_duration:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="plan_name and duration_days must be provided together",
        )

    has_changes = False

    if has_plan and request.plan_name and request.duration_days:
        sub = subscription_service.upgrade_subscription(
            session, user_id, request.plan_name, request.duration_days,
            metadata={"source": "admin_update", "admin_id": current_user.id},
            commit=False,
        )
        has_changes = True

    if normalized_status:
        if sub.status != normalized_status:
            sub.status = normalized_status
            sub.updated_at = utcnow()
            session.add(sub)
        has_changes = True

    if not has_changes:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No valid update fields provided",
        )

    try:
        admin_audit_service.log_action(
            session, current_user.id, "update_subscription", "subscription", user_id,
            old_value=old_value,
            new_value={
                "plan_name": request.plan_name,
                "duration_days": request.duration_days,
                "status": normalized_status,
            },
            request=http_request, commit=False,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    log_with_context(
        logger,
        logging.INFO,
        "Updated user subscription",
        user_id=current_user.id,
        target_user_id=user_id,
        plan_name=request.plan_name,
    )

    return {"success": True}
