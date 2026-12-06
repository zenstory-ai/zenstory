"""
Subscription API - User-facing subscription endpoints.
"""

import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, func, select

from config.datetime_utils import utcnow
from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.http_etag import (
    apply_conditional_headers,
    build_not_modified_response,
    if_none_match_matches,
    weak_etag_from_hash,
)
from database import get_session
from middleware.rate_limit import check_rate_limit
from models import (
    UPGRADE_FUNNEL_ACTION_CLICK,
    UPGRADE_FUNNEL_ACTION_CONVERSION,
    UPGRADE_FUNNEL_ACTION_EXPOSE,
)
from models.entities import Project, User
from models.skill import UserSkill
from models.subscription import SubscriptionHistory, SubscriptionPlan
from services.core.auth_service import get_current_active_user
from services.features.upgrade_funnel_event_service import upgrade_funnel_event_service
from services.quota_service import quota_service
from services.subscription.defaults import (
    DEFAULT_FREE_PLAN_FEATURES,
    DEFAULT_FREE_TIER,
    clone_default_free_features,
    normalize_export_formats,
    resolve_plan_feature,
)
from services.subscription.redemption_service import redemption_service
from services.subscription.renewal_reminder_service import (
    RENEWAL_REMINDER_ACTION,
    send_due_renewal_reminders,
)

router = APIRouter(prefix="/api/v1/subscription", tags=["subscription"])


# ============== Schemas ==============


class SubscriptionStatusResponse(BaseModel):
    tier: str
    status: str
    display_name: str
    display_name_en: str | None = None
    current_period_end: datetime | None = None
    days_remaining: int | None = None
    features: dict
    last_expired_plan: str | None = None
    expired_at: datetime | None = None


class SubscriptionPlanResponse(BaseModel):
    id: str
    name: str
    display_name: str
    display_name_en: str | None = None
    price_monthly_cents: int
    price_yearly_cents: int
    price_monthly_usd_cents: int = 0
    price_yearly_usd_cents: int = 0
    features: dict
    is_active: bool


class SubscriptionCatalogEntitlementsResponse(BaseModel):
    ai_conversations_per_day: int = 0
    ai_conversations_lifetime: int = -1
    # Deprecated, never advertised: these historical catalog fields were
    # estimates derived from the real daily conversation limit, not runtime
    # quotas. Keep fixed neutral values for cached web bundles only.
    writing_credits_monthly: int = Field(default=0, deprecated=True, description="Legacy compatibility only; no runtime quota")
    agent_runs_monthly: int = Field(default=0, deprecated=True, description="Legacy compatibility only; no runtime quota")
    active_projects_limit: int = 0
    file_versions_per_file: int = 0
    materials_library_access: bool = False
    material_uploads_monthly: int = Field(default=0, deprecated=True, description="Uploads use material decompositions; no separate upload quota")
    material_decompositions_monthly: int = 0
    custom_skills_limit: int = 0
    inspiration_copies_monthly: int = 0
    export_formats: list[str] = Field(default_factory=list)
    # Deprecated, never advertised: context size and priority queueing are not
    # implemented. Kept as fixed neutral values only so web bundles cached from
    # before 2026-10 (which format these fields unconditionally) do not crash;
    # remove once those bundles are gone.
    context_tokens_limit: int = Field(default=0, deprecated=True, description="Legacy compatibility only; not a plan entitlement")
    priority_queue_level: Literal["standard"] = Field(default="standard", deprecated=True, description="Legacy compatibility only; no priority queue")


class SubscriptionCatalogPlanResponse(BaseModel):
    id: str
    name: str
    display_name: str
    display_name_en: str | None = None
    price_monthly_cents: int
    price_yearly_cents: int
    price_monthly_usd_cents: int = 0
    price_yearly_usd_cents: int = 0
    recommended: bool = False
    summary_key: str
    target_user_key: str
    entitlements: SubscriptionCatalogEntitlementsResponse


class SubscriptionCatalogResponse(BaseModel):
    version: str
    comparison_mode: str
    pricing_anchor_monthly_cents: int
    tiers: list[SubscriptionCatalogPlanResponse]


class QuotaMetricResponse(BaseModel):
    used: int
    limit: int
    reset_at: datetime | None = None


class AiQuotaMetricResponse(QuotaMetricResponse):
    lifetime_used: int | None = None
    lifetime_limit: int | None = None


class MaterialTrialResponse(BaseModel):
    """素材拆书免费试用：一个账号永久一次，前 max_chapters 章且合计不超过 max_characters 字。"""

    available: bool = False
    used: bool = False
    max_chapters: int = 0
    max_characters: int = 0


class QuotaResponse(BaseModel):
    ai_conversations: AiQuotaMetricResponse
    projects: QuotaMetricResponse
    material_uploads: QuotaMetricResponse = Field(deprecated=True, description="Legacy neutral compatibility field; uploads use material_decompositions")
    material_decompositions: QuotaMetricResponse
    skill_creates: QuotaMetricResponse
    inspiration_copies: QuotaMetricResponse
    material_trial: MaterialTrialResponse = Field(default_factory=MaterialTrialResponse)


class RedeemCodeRequest(BaseModel):
    code: str = Field(..., pattern=r"^ERG-[A-Z0-9]{2,8}-[A-Z0-9]{4}-[A-Z0-9]{8}$")
    source: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_:-]+$",
    )


class RedeemCodeResponse(BaseModel):
    success: bool
    message: str
    tier: str | None = None
    duration_days: int | None = None


class SubscriptionHistoryItem(BaseModel):
    id: str
    action: str
    plan_name: str
    start_date: datetime
    end_date: datetime | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UpgradeFunnelEventRequest(BaseModel):
    action: Literal[
        UPGRADE_FUNNEL_ACTION_EXPOSE,
        UPGRADE_FUNNEL_ACTION_CLICK,
        UPGRADE_FUNNEL_ACTION_CONVERSION,
    ]
    source: str = Field(
        ...,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_:-]+$",
    )
    surface: Literal["modal", "toast", "page", "badge", "card"] = "modal"
    cta: Literal["primary", "secondary", "direct"] | None = None
    destination: str | None = Field(
        default=None,
        max_length=128,
        pattern=r"^[A-Za-z0-9_:-]+$",
    )
    event_name: str | None = Field(default=None, max_length=64)
    meta: dict[str, str | int | float | bool | None] | None = None
    occurred_at: datetime | None = None


class UpgradeFunnelEventResponse(BaseModel):
    success: bool


# Only entitlements the backend enforces belong here. Context window and priority
# queue were advertised without an implementation and are intentionally absent.
CATALOG_VERSION = "2026-03"
CATALOG_COMPARISON_MODE = "task_outcome"
CATALOG_PRICING_ANCHOR_MONTHLY_CENTS = 4900
PUBLIC_PLAN_NAMES = ("free", "pro")

PLAN_CATALOG_PRESETS: dict[str, dict[str, Any]] = {
    "free": {
        "recommended": False,
        "summary_key": "starter",
        "target_user_key": "explorer",
    },
    "pro": {
        "recommended": True,
        "summary_key": "creator",
        "target_user_key": "daily_writer",
    },
}


def _normalize_plan_features_for_response(
    features: dict[str, Any] | None,
    plan_name: str | None = "free",
) -> dict[str, Any]:
    normalized = {}
    for key, fallback in DEFAULT_FREE_PLAN_FEATURES.items():
        normalized[key] = resolve_plan_feature(plan_name, features, key, fallback)
    normalized["export_formats"] = normalize_export_formats(normalized["export_formats"])
    return normalized


def _normalize_plan_entitlements(plan_name: str, features: dict | None) -> dict[str, Any]:
    normalized_features = features or {}

    def limit(key: str) -> int:
        value = resolve_plan_feature(plan_name, normalized_features, key, 0)
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    raw_materials_access = resolve_plan_feature(plan_name, normalized_features, "materials_library_access", False)
    if isinstance(raw_materials_access, str):
        materials_library_access = raw_materials_access.strip().lower() in {"true", "1", "yes", "on"}
    else:
        materials_library_access = bool(raw_materials_access)

    return {
        "ai_conversations_per_day": limit("ai_conversations_per_day"),
        "ai_conversations_lifetime": limit("ai_conversations_lifetime"),
        "writing_credits_monthly": 0,
        "agent_runs_monthly": 0,
        "active_projects_limit": limit("max_projects"),
        "file_versions_per_file": limit("file_versions_per_file"),
        "materials_library_access": materials_library_access,
        "material_uploads_monthly": 0,
        "material_decompositions_monthly": limit("material_decompositions"),
        "custom_skills_limit": limit("custom_skills"),
        "inspiration_copies_monthly": limit("inspiration_copies_monthly"),
        "export_formats": normalize_export_formats(
            resolve_plan_feature(plan_name, normalized_features, "export_formats", [])
        ),
    }


def _build_catalog_plan(plan: SubscriptionPlan) -> SubscriptionCatalogPlanResponse:
    preset = PLAN_CATALOG_PRESETS.get(plan.name, PLAN_CATALOG_PRESETS["free"])
    entitlements = _normalize_plan_entitlements(plan.name, plan.features)

    return SubscriptionCatalogPlanResponse(
        id=plan.id,
        name=plan.name,
        display_name=plan.display_name,
        display_name_en=plan.display_name_en,
        price_monthly_cents=plan.price_monthly_cents,
        price_yearly_cents=plan.price_yearly_cents,
        price_monthly_usd_cents=plan.price_monthly_usd_cents,
        price_yearly_usd_cents=plan.price_yearly_usd_cents,
        recommended=bool(preset["recommended"]),
        summary_key=str(preset["summary_key"]),
        target_user_key=str(preset["target_user_key"]),
        entitlements=SubscriptionCatalogEntitlementsResponse(**entitlements),
    )


def _list_active_plans(session: Session) -> list[SubscriptionPlan]:
    return session.exec(
        select(SubscriptionPlan)
        .where(SubscriptionPlan.is_active.is_(True))
        .where(SubscriptionPlan.name.in_(PUBLIC_PLAN_NAMES))
        .order_by(SubscriptionPlan.price_monthly_cents.asc(), SubscriptionPlan.name.asc())
    ).all()


def _build_default_free_plan() -> SubscriptionPlan:
    now = utcnow()
    return SubscriptionPlan(
        id="default-free-plan",
        name=DEFAULT_FREE_TIER["name"],
        display_name=DEFAULT_FREE_TIER["display_name"],
        display_name_en=DEFAULT_FREE_TIER["display_name_en"],
        price_monthly_cents=0,
        price_yearly_cents=0,
        features=clone_default_free_features(),
        is_active=True,
        created_at=now,
        updated_at=now,
    )


def _list_active_plans_or_default_free(session: Session) -> list[SubscriptionPlan]:
    plans = _list_active_plans(session)
    if plans:
        return plans
    return [_build_default_free_plan()]


def _build_plan_response(plan: SubscriptionPlan) -> SubscriptionPlanResponse:
    return SubscriptionPlanResponse(
        id=plan.id,
        name=plan.name,
        display_name=plan.display_name,
        display_name_en=plan.display_name_en,
        price_monthly_cents=plan.price_monthly_cents,
        price_yearly_cents=plan.price_yearly_cents,
        price_monthly_usd_cents=plan.price_monthly_usd_cents,
        price_yearly_usd_cents=plan.price_yearly_usd_cents,
        features=_normalize_plan_features_for_response(plan.features, plan.name),
        is_active=plan.is_active,
    )


# ============== Endpoints ==============


RECENTLY_EXPIRED_WINDOW_DAYS = 30


@router.get("/me", response_model=SubscriptionStatusResponse)
def get_subscription_status(
    session: Session = Depends(get_session), current_user: User = Depends(get_current_active_user)
):
    """Get current user's subscription status."""
    # Resolve effective plan and subscription row in a single subscription lookup.
    plan, subscription = quota_service.get_user_plan_and_subscription(session, current_user.id)
    features = _normalize_plan_features_for_response(plan.features, plan.name)
    now = utcnow()

    last_expired_plan: str | None = None
    expired_at: datetime | None = None
    # A lapsed paid subscription falls back to the free plan; report the plan
    # the user is actually on instead of pairing "Free" with "expired", while
    # surfacing recently-expired paid plan info for post-expiry renewal prompts.
    if subscription and plan.id != subscription.plan_id:
        if subscription.status == "expired" and subscription.current_period_end:
            expired_plan = quota_service.get_plan_by_id_cached(session, subscription.plan_id)
            period_end = subscription.current_period_end
            if period_end.tzinfo is None:
                period_end = period_end.replace(tzinfo=UTC)
            elapsed = now - period_end
            if (
                expired_plan
                and expired_plan.name != "free"
                and timedelta(0) <= elapsed <= timedelta(days=RECENTLY_EXPIRED_WINDOW_DAYS)
            ):
                last_expired_plan = expired_plan.name
                expired_at = subscription.current_period_end
        subscription = None
        status_value = "active"
    else:
        status_value = subscription.status if subscription else "none"

    days_remaining = None
    if subscription and subscription.current_period_end:
        period_end = subscription.current_period_end
        if period_end.tzinfo is None:
            period_end = period_end.replace(tzinfo=UTC)
        delta = period_end - now
        days_remaining = max(0, delta.days)

    return SubscriptionStatusResponse(
        tier=plan.name,
        status=status_value,
        display_name=plan.display_name,
        display_name_en=plan.display_name_en,
        current_period_end=subscription.current_period_end if subscription else None,
        days_remaining=days_remaining,
        features=features,
        last_expired_plan=last_expired_plan,
        expired_at=expired_at,
    )


@router.get("/quota", response_model=QuotaResponse)
def get_quota(
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
    response: Response = None,  # type: ignore[assignment]
):
    """Get current usage quota."""
    plan = quota_service.get_user_plan(session, current_user.id)

    # Fetch active project count and custom skill count in ONE SQL round trip.
    counts_row = session.exec(
        select(
            select(func.count())
            .select_from(Project)
            .where(
                Project.owner_id == current_user.id,
                Project.is_deleted.is_(False),
            )
            .scalar_subquery()
            .label("project_count"),
            select(func.count())
            .select_from(UserSkill)
            .where(UserSkill.user_id == current_user.id)
            .scalar_subquery()
            .label("skill_count"),
        )
    ).one()
    project_count = int(counts_row.project_count or 0)
    custom_skill_count = int(counts_row.skill_count or 0)

    quota_snapshot, quota_row = quota_service.get_quota_snapshot_with_row(
        session,
        current_user.id,
        plan=plan,
        custom_skill_count=custom_skill_count,
    )

    # Graceful degradation: Use default free tier limit if plan is not found
    project_limit = quota_service.get_plan_feature(plan, "max_projects")
    trial = quota_service.material_trial_status(
        session,
        current_user.id,
        plan=plan,
        quota=quota_row,
    )

    payload = QuotaResponse(
        ai_conversations=AiQuotaMetricResponse(
            used=quota_snapshot["ai_conversations"]["used"],
            limit=quota_snapshot["ai_conversations"]["limit"],
            reset_at=quota_snapshot["ai_conversations"]["reset_at"],
            lifetime_used=quota_snapshot["ai_conversations"]["lifetime_used"],
            lifetime_limit=quota_snapshot["ai_conversations"]["lifetime_limit"],
        ),
        projects=QuotaMetricResponse(
            used=project_count,
            limit=project_limit,
            reset_at=None,
        ),
        material_uploads=QuotaMetricResponse(
            used=0, limit=0, reset_at=None,
        ),
        material_decompositions=QuotaMetricResponse(
            used=quota_snapshot["material_decompositions"]["used"],
            limit=quota_snapshot["material_decompositions"]["limit"],
            reset_at=quota_snapshot["material_decompositions"]["reset_at"],
        ),
        skill_creates=QuotaMetricResponse(
            used=quota_snapshot["skill_creates"]["used"],
            limit=quota_snapshot["skill_creates"]["limit"],
            reset_at=quota_snapshot["skill_creates"]["reset_at"],
        ),
        inspiration_copies=QuotaMetricResponse(
            used=quota_snapshot["inspiration_copies"]["used"],
            limit=quota_snapshot["inspiration_copies"]["limit"],
            reset_at=quota_snapshot["inspiration_copies"]["reset_at"],
        ),
        material_trial=MaterialTrialResponse(
            available=trial["available"],
            used=trial["used"],
            max_chapters=trial["max_chapters"],
            max_characters=trial["max_characters"],
        ),
    )

    etag = weak_etag_from_hash(payload.model_dump_json())
    if if_none_match_matches(if_none_match, etag):
        return build_not_modified_response(etag)

    if response is not None:
        apply_conditional_headers(response, etag)
    return payload


@router.get("/plans", response_model=list[SubscriptionPlanResponse])
def list_plans(
    session: Session = Depends(get_session),
):
    """List active subscription plans for pricing and user-side comparison."""
    plans = _list_active_plans_or_default_free(session)
    return [_build_plan_response(plan) for plan in plans]


@router.get("/catalog", response_model=SubscriptionCatalogResponse)
def get_subscription_catalog(
    session: Session = Depends(get_session),
):
    """
    Get user-facing plan catalog with normalized entitlement metrics.

    This endpoint is designed for pricing/billing UIs to show plan value
    in user-comprehensible units (writing credits, agent runs, active projects).
    """
    plans = _list_active_plans_or_default_free(session)

    tiers = [_build_catalog_plan(plan) for plan in plans]
    tiers.sort(key=lambda tier: (tier.price_monthly_cents, tier.name))

    return SubscriptionCatalogResponse(
        version=CATALOG_VERSION,
        comparison_mode=CATALOG_COMPARISON_MODE,
        pricing_anchor_monthly_cents=CATALOG_PRICING_ANCHOR_MONTHLY_CENTS,
        tiers=tiers,
    )


@router.post("/redeem", response_model=RedeemCodeResponse)
def redeem_code(
    request: RedeemCodeRequest,
    http_request: Request,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Redeem a subscription code."""
    allowed, _ = check_rate_limit(http_request, "subscription_redeem_code", 10, 60)
    if not allowed:
        raise APIException(
            error_code=ErrorCode.REDEMPTION_RATE_LIMIT_EXCEEDED,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    attribution_source = request.source.strip() if request.source else None

    success, message, info = redemption_service.redeem_code(
        session, request.code, current_user.id, attribution_source=attribution_source
    )

    if not success:
        # On failure the service hands back an ERR_REDEMPTION_* code.
        raise APIException(error_code=message, status_code=status.HTTP_400_BAD_REQUEST)

    return RedeemCodeResponse(
        success=True,
        message=message,
        tier=info.get("tier") if info else None,
        duration_days=info.get("duration_days") if info else None,
    )


@router.get("/history", response_model=list[SubscriptionHistoryItem])
def get_history(
    limit: int = Query(50, ge=1, le=100),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get subscription history."""
    history = session.exec(
        select(SubscriptionHistory)
        .where(
            SubscriptionHistory.user_id == current_user.id,
            SubscriptionHistory.action != RENEWAL_REMINDER_ACTION,
        )
        .order_by(SubscriptionHistory.created_at.desc())
        .limit(limit)
    ).all()

    return [
        SubscriptionHistoryItem(
            id=h.id,
            action=h.action,
            plan_name=h.plan_name,
            start_date=h.start_date,
            end_date=h.end_date,
            created_at=h.created_at,
        )
        for h in history
    ]


@router.post("/upgrade-funnel-events", response_model=UpgradeFunnelEventResponse, status_code=201)
def track_upgrade_funnel_event(
    request: UpgradeFunnelEventRequest,
    http_request: Request,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Track one upgrade funnel event for attribution analytics."""
    allowed, _ = check_rate_limit(http_request, "subscription_upgrade_funnel_events", 120, 60)
    if not allowed:
        raise APIException(
            error_code=ErrorCode.AUTH_RATE_LIMIT_EXCEEDED,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    try:
        upgrade_funnel_event_service.record_event(
            session,
            user_id=current_user.id,
            action=request.action,
            source=request.source,
            surface=request.surface,
            cta=request.cta,
            destination=request.destination,
            event_name=request.event_name,
            event_metadata=request.meta,
            occurred_at=request.occurred_at,
        )
    except ValueError as exc:
        raise APIException(
            error_code=ErrorCode.VALIDATION_ERROR,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return UpgradeFunnelEventResponse(success=True)


@router.post("/internal/renewal-reminders", include_in_schema=False)
def run_renewal_reminders(
    dry_run: bool = Query(False),
    internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
    session: Session = Depends(get_session),
):
    """Send today's Pro renewal reminders; called by a scheduled GitHub Actions job.

    Disabled unless ``RENEWAL_REMINDER_TOKEN`` is set. The response carries
    counts only, never who was emailed.
    """
    expected_token = os.getenv("RENEWAL_REMINDER_TOKEN", "")
    if not expected_token or not internal_token or not secrets.compare_digest(internal_token, expected_token):
        raise APIException(
            error_code=ErrorCode.AUTH_UNAUTHORIZED,
            status_code=401,
            message="Invalid internal token",
        )
    frontend_url = os.getenv("FRONTEND_URL", "").strip()
    if not frontend_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="FRONTEND_URL is not configured",
        )

    result = send_due_renewal_reminders(session, frontend_url=frontend_url, dry_run=dry_run)
    return {
        "dry_run": result.dry_run,
        "stages": {stage: vars(stage_result) for stage, stage_result in result.stages.items()},
    }
