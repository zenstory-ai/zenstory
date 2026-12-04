"""
Admin Skill Review Management API endpoints.

This module contains all skill review management endpoints for admin operations.
"""
import logging

from fastapi import APIRouter, Depends, Query, Request, status
from sqlmodel import Session, select

from config.datetime_utils import utcnow
from core.error_codes import ErrorCode
from core.error_handler import APIException
from database import get_session
from models import PublicSkill, User, UserSkill
from services import skill_package_service
from services.admin_audit_service import admin_audit_service
from services.core.auth_service import get_current_superuser
from utils.logger import get_logger, log_with_context

from .schemas import (
    PendingSkillResponse,
    SkillReviewRequest,
    SkillReviewResourceResponse,
    SkillReviewResourcesResponse,
    SkillReviewStatus,
)

logger = get_logger(__name__)

router = APIRouter(tags=["admin-skills"])


# ==================== Skill Review Management ====================


@router.get("/skills/pending", response_model=list[PendingSkillResponse])
def get_pending_skills(
    review_status: SkillReviewStatus = Query("pending", alias="status"),
    current_user: User = Depends(get_current_superuser),
    session: Session = Depends(get_session),
):
    """
    Get all pending skills awaiting review.

    Requires superuser privileges.
    """
    stmt = (
        select(PublicSkill)
        .where(PublicSkill.status == review_status)
        .order_by(PublicSkill.created_at.asc())
    )
    skills = session.exec(stmt).all()
    _, resource_counts = skill_package_service.count_resources(
        session, public_skill_ids=[skill.id for skill in skills]
    )

    # Authors and reviewers for the whole list in one query
    user_ids = {uid for skill in skills for uid in (skill.author_id, skill.reviewed_by) if uid}
    usernames = dict(
        session.exec(select(User.id, User.username).where(User.id.in_(user_ids))).all()
    ) if user_ids else {}

    result = []
    for skill in skills:
        author_name = usernames.get(skill.author_id) if skill.author_id else None
        reviewer_name = usernames.get(skill.reviewed_by) if skill.reviewed_by else None

        result.append(PendingSkillResponse(
            id=skill.id,
            name=skill.name,
            description=skill.description,
            instructions=skill.instructions,
            category=skill.category,
            tags=skill_package_service.parse_json_str_list(skill.tags),
            skill_metadata=skill_package_service.parse_json_object(skill.skill_metadata),
            resource_count=resource_counts.get(skill.id, 0),
            source=skill.source,
            author_id=skill.author_id,
            author_name=author_name,
            status=skill.status,
            reviewed_by=skill.reviewed_by,
            reviewer_name=reviewer_name,
            reviewed_at=skill.reviewed_at,
            rejection_reason=skill.rejection_reason,
            created_at=skill.created_at,
        ))

    log_with_context(
        logger,
        logging.INFO,
        "Retrieved pending skills",
        user_id=current_user.id,
        count=len(result),
    )

    return result


@router.get("/skills/{skill_id}/resources", response_model=SkillReviewResourcesResponse)
def get_skill_review_resources(
    skill_id: str,
    current_user: User = Depends(get_current_superuser),
    session: Session = Depends(get_session),
):
    """
    Get every resource file (raw content) of a public skill, in any review status.

    核准后这些文件会经 read_skill_resource 原文交给其他用户的 agent，审核时必须能看到。
    Requires superuser privileges.
    """
    if session.get(PublicSkill, skill_id) is None:
        raise APIException(
            error_code=ErrorCode.NOT_FOUND,
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Skill not found",
        )
    resources = skill_package_service.list_public_skill_resources(session, skill_id)
    log_with_context(
        logger,
        logging.INFO,
        "Retrieved skill review resources",
        user_id=current_user.id,
        skill_id=skill_id,
        count=len(resources),
    )
    return SkillReviewResourcesResponse(
        resources=[
            SkillReviewResourceResponse(path=item.path, size=item.size, content=item.content)
            for item in resources
        ]
    )


def _transition_skill_status(
    session: Session,
    skill_id: str,
    current_user: User,
    http_request: Request,
    *,
    expected_status: str,
    conflict_detail: str,
    new_status: str,
    audit_action: str,
    log_message: str,
    response_message: str,
    rejection_reason: str | None = None,
    include_rejection_reason: bool = False,
    reset_shared_user_skills: bool = False,
) -> dict[str, str]:
    skill = session.exec(
        select(PublicSkill).where(PublicSkill.id == skill_id).with_for_update()
    ).first()
    if not skill:
        raise APIException(
            error_code=ErrorCode.NOT_FOUND,
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Skill not found",
        )
    if skill.status != expected_status:
        raise APIException(
            error_code=ErrorCode.RESOURCE_CONFLICT,
            status_code=status.HTTP_409_CONFLICT,
            detail=conflict_detail,
        )

    now = utcnow()
    skill.status = new_status
    skill.reviewed_by = current_user.id
    skill.reviewed_at = now
    skill.updated_at = now
    if include_rejection_reason:
        skill.rejection_reason = rejection_reason

    if reset_shared_user_skills:
        user_skills = session.exec(
            select(UserSkill).where(UserSkill.shared_skill_id == skill.id)
        ).all()
        for user_skill in user_skills:
            user_skill.is_shared = False
            user_skill.shared_skill_id = None
            user_skill.updated_at = now
            session.add(user_skill)

    audit_new_value: dict[str, str | None] = {
        "status": new_status,
        "reviewed_by": current_user.id,
    }
    if include_rejection_reason:
        audit_new_value["rejection_reason"] = rejection_reason

    session.add(skill)
    try:
        admin_audit_service.log_action(
            session,
            current_user.id,
            audit_action,
            "skill",
            skill_id,
            old_value={"status": expected_status},
            new_value=audit_new_value,
            request=http_request,
            commit=False,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    from services.skill_package_service import invalidate_official_skills_cache

    invalidate_official_skills_cache(session)

    log_extra: dict[str, str | None] = {
        "user_id": current_user.id,
        "skill_id": skill_id,
        "skill_name": skill.name,
    }
    if include_rejection_reason:
        log_extra["reason"] = rejection_reason
    log_with_context(logger, logging.INFO, log_message, **log_extra)
    return {"message": response_message, "skill_id": skill_id}


@router.post("/skills/{skill_id}/approve")
def approve_skill(
    skill_id: str,
    http_request: Request,
    current_user: User = Depends(get_current_superuser),
    session: Session = Depends(get_session),
):
    """Approve a pending skill. Requires superuser privileges."""
    return _transition_skill_status(
        session,
        skill_id,
        current_user,
        http_request,
        expected_status="pending",
        conflict_detail="Skill is not pending review",
        new_status="approved",
        audit_action="approve_skill",
        log_message="Approved skill",
        response_message="Skill approved successfully",
    )


@router.post("/skills/{skill_id}/reject")
def reject_skill(
    skill_id: str,
    request: SkillReviewRequest,
    http_request: Request,
    current_user: User = Depends(get_current_superuser),
    session: Session = Depends(get_session),
):
    """Reject a pending skill and reset author share state. Requires superuser privileges."""
    return _transition_skill_status(
        session,
        skill_id,
        current_user,
        http_request,
        expected_status="pending",
        conflict_detail="Skill is not pending review",
        new_status="rejected",
        audit_action="reject_skill",
        log_message="Rejected skill",
        response_message="Skill rejected",
        rejection_reason=request.rejection_reason,
        include_rejection_reason=True,
        reset_shared_user_skills=True,
    )


@router.post("/skills/{skill_id}/unpublish")
def unpublish_skill(
    skill_id: str,
    request: SkillReviewRequest,
    http_request: Request,
    current_user: User = Depends(get_current_superuser),
    session: Session = Depends(get_session),
):
    """Take an approved public skill down (status -> unpublished). Requires superuser privileges."""
    return _transition_skill_status(
        session,
        skill_id,
        current_user,
        http_request,
        expected_status="approved",
        conflict_detail="Only approved skills can be unpublished",
        new_status="unpublished",
        audit_action="unpublish_skill",
        log_message="Unpublished skill",
        response_message="Skill unpublished",
        rejection_reason=request.rejection_reason,
        include_rejection_reason=True,
    )
