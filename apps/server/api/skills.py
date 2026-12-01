"""
Skills API endpoints.

Provides FastAPI router for skill management:
- GET /skills - List user's skills (custom + added from public)
- POST /skills - Create user skill
- PUT /skills/{id} - Update user skill
- DELETE /skills/{id} - Delete user skill
- POST /skills/import - Import a standard skill package (.zip) or SKILL.md
- GET /skills/{id}/export - Export a skill as a standard skill package
- GET/PUT/DELETE /skills/{id}/resources - Manage skill resource files
"""

import asyncio
import json
from collections import Counter
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, BeforeValidator, Field
from sqlalchemy import case, delete, update
from sqlmodel import Session, col, select

from agent.skills.package import (
    MAX_DESCRIPTION_CHARS,
    MAX_INSTRUCTIONS_CHARS,
    MAX_NAME_CHARS,
    MAX_TRIGGER_CHARS,
    MAX_TRIGGERS,
    SkillPackageError,
    strip_nul_chars,
)
from config.datetime_utils import utcnow
from config.official_skill_translations import localized_skill_text
from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.i18n import get_accept_language
from core.permissions import require_custom_skill_slot
from database import get_session
from models import PublicSkill, User, UserAddedSkill, UserSkill
from services import skill_package_service
from services.core.auth_service import get_current_active_user
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/skills", tags=["Skills"])


# ==================== Request/Response Models ====================


class SkillResponse(BaseModel):
    """Response model for a skill."""

    id: str
    name: str
    description: str | None
    triggers: list[str]
    # 已添加的官方技能不回传正文：instructions 为空串、instructions_hidden 为 True
    instructions: str
    instructions_hidden: bool = False
    source: str  # "builtin", "user", or "added"
    is_active: bool = True
    resource_count: int = 0
    # 自建技能分享到公共库后的审核状态：pending / approved / unpublished；未分享为 None
    share_status: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SkillListResponse(BaseModel):
    """Response model for skill list."""

    skills: list[SkillResponse]
    total: int


def _strip_nul(value: Any) -> Any:
    """PostgreSQL 文本列不接受 NUL：在长度校验之前清掉，避免写库时 500。"""
    return strip_nul_chars(value) if isinstance(value, str) else value


# 长度限额与导入（agent/skills/package.py）共用同一组常量，手工创建/编辑与导入口径一致。
NulFreeStr = Annotated[str, BeforeValidator(_strip_nul)]
SkillName = Annotated[NulFreeStr, Field(min_length=1, max_length=MAX_NAME_CHARS)]
SkillDescription = Annotated[NulFreeStr, Field(max_length=MAX_DESCRIPTION_CHARS)]
SkillTriggers = Annotated[
    list[Annotated[NulFreeStr, Field(max_length=MAX_TRIGGER_CHARS)]],
    Field(max_length=MAX_TRIGGERS),
]
SkillInstructions = Annotated[NulFreeStr, Field(min_length=1, max_length=MAX_INSTRUCTIONS_CHARS)]
# 公共库分类白名单（与前端 ShareSkillModal 的选项一致）；任意字符串会进入公开分类列表，
# 超过 PublicSkill.category 的 VARCHAR(50) 还会在 PostgreSQL 上 500。
ShareCategory = Literal["writing", "character", "worldbuilding", "plot", "style"]


class CreateSkillRequest(BaseModel):
    """Request model for creating a skill."""

    name: SkillName
    description: SkillDescription | None = None
    triggers: SkillTriggers
    instructions: SkillInstructions


class UpdateSkillRequest(BaseModel):
    """Request model for updating a skill."""

    name: SkillName | None = None
    description: SkillDescription | None = None
    triggers: SkillTriggers | None = None
    instructions: SkillInstructions | None = None
    is_active: bool | None = None


# ==================== Helpers ====================


def _matches_skill_search(search: str | None, *fields: str | None) -> bool:
    if not search:
        return True
    needle = search.lower()
    return any(needle in (field or "").lower() for field in fields)


def _resolve_official_skill_target(
    session: Session,
    user_id: str,
    skill_id: str,
) -> tuple[PublicSkill, UserAddedSkill | None] | None:
    """Resolve an approved official skill by UserAddedSkill.id or PublicSkill.id."""
    linked = session.exec(
        select(UserAddedSkill, PublicSkill)
        .join(PublicSkill, UserAddedSkill.public_skill_id == PublicSkill.id)
        .where(
            UserAddedSkill.id == skill_id,
            UserAddedSkill.user_id == user_id,
            PublicSkill.source == "official",
            PublicSkill.status == "approved",
        )
    ).first()
    if linked is not None:
        added, public = linked
        return public, added

    public = session.exec(
        select(PublicSkill).where(
            PublicSkill.id == skill_id,
            PublicSkill.source == "official",
            PublicSkill.status == "approved",
        )
    ).first()
    if public is None:
        return None

    link = session.exec(
        select(UserAddedSkill).where(
            UserAddedSkill.user_id == user_id,
            UserAddedSkill.public_skill_id == public.id,
        )
    ).first()
    return public, link


# ==================== Endpoints ====================


@router.get("", response_model=SkillListResponse)
async def list_skills(
    search: str | None = None,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(get_accept_language),
) -> SkillListResponse:
    """List all skills for current user (custom + added community + active official).

    Args:
        search: Optional search query to filter skills by name or description (case-insensitive)
    """
    skills: list[SkillResponse] = []
    search_pattern = f"%{search}%" if search else None

    # 1. User's custom skills
    stmt = (
        select(UserSkill)
        .where(UserSkill.user_id == current_user.id)
        .order_by(UserSkill.created_at, UserSkill.id)
    )
    if search_pattern:
        stmt = stmt.where(
            (UserSkill.name.ilike(search_pattern)) |
            (UserSkill.description.ilike(search_pattern))
        )
    user_skills = session.exec(stmt).all()

    # 2. User's added non-official public skills
    community_stmt = (
        select(UserAddedSkill, PublicSkill)
        .join(PublicSkill, UserAddedSkill.public_skill_id == PublicSkill.id)
        .where(
            UserAddedSkill.user_id == current_user.id,
            UserAddedSkill.is_active,
            # 与 load_active_skills 口径一致：下架/驳回的公共技能不再出现在列表里
            PublicSkill.status == "approved",
            PublicSkill.source != "official",
        )
        .order_by(UserAddedSkill.added_at, UserAddedSkill.id)
    )
    if search_pattern:
        community_stmt = community_stmt.where(
            (PublicSkill.name.ilike(search_pattern))
            | (PublicSkill.description.ilike(search_pattern))
            | (UserAddedSkill.custom_name.ilike(search_pattern))
        )
    community_results = session.exec(community_stmt).all()

    # 3. Active approved official skills (default-enabled unless opted out)
    official_entries: list[tuple[PublicSkill, UserAddedSkill | None, str, str | None]] = []
    for public, link in skill_package_service.list_active_official_skills(session, current_user.id):
        localized_name, localized_desc = localized_skill_text(
            source=public.source,
            name=public.name,
            description=public.description,
            language=language,
        )
        display_name = (link.custom_name if link and link.custom_name else localized_name)
        if not _matches_skill_search(
            search, display_name, localized_desc, public.name, public.description
        ):
            continue
        official_entries.append((public, link, display_name, localized_desc))

    user_resource_counts, public_resource_counts = skill_package_service.count_resources(
        session,
        user_skill_ids=[db_skill.id for db_skill in user_skills],
        public_skill_ids=(
            [public.id for _added, public in community_results]
            + [public.id for public, _link, _name, _desc in official_entries]
        ),
    )
    share_statuses = skill_package_service.get_share_statuses(session, user_skills)

    for db_skill in user_skills:
        triggers = skill_package_service.parse_skill_json_array(
            db_skill.triggers,
            field_name="user_skill.triggers",
            record_id=db_skill.id,
        )
        skills.append(SkillResponse(
            id=db_skill.id,
            name=db_skill.name,
            description=db_skill.description,
            triggers=triggers,
            instructions=db_skill.instructions,
            source="user",
            is_active=db_skill.is_active,
            resource_count=user_resource_counts.get(db_skill.id, 0),
            share_status=share_statuses.get(db_skill.id),
            created_at=db_skill.created_at,
            updated_at=db_skill.updated_at,
        ))

    for added, public in community_results:
        triggers = skill_package_service.parse_skill_json_array(
            public.tags,
            field_name="public_skill.tags",
            record_id=public.id,
        )
        hidden = skill_package_service.instructions_hidden_from_users(public)
        name, description = localized_skill_text(
            source=public.source, name=public.name, description=public.description, language=language
        )
        skills.append(SkillResponse(
            id=added.id,
            name=added.custom_name or name,
            description=description,
            triggers=triggers,
            instructions="" if hidden else public.instructions,
            instructions_hidden=hidden,
            source="added",
            is_active=added.is_active,
            resource_count=public_resource_counts.get(public.id, 0),
        ))

    for public, link, display_name, localized_desc in official_entries:
        triggers = skill_package_service.parse_skill_json_array(
            public.tags,
            field_name="public_skill.tags",
            record_id=public.id,
        )
        hidden = skill_package_service.instructions_hidden_from_users(public)
        skills.append(SkillResponse(
            id=link.id if link is not None else public.id,
            name=display_name,
            description=localized_desc,
            triggers=triggers,
            instructions="" if hidden else public.instructions,
            instructions_hidden=hidden,
            source="added",
            is_active=True,
            resource_count=public_resource_counts.get(public.id, 0),
        ))

    log_with_context(logger, 20, "Skills listed", user_id=current_user.id, count=len(skills))
    return SkillListResponse(skills=skills, total=len(skills))


@router.post("", response_model=SkillResponse)
async def create_skill(
    request: CreateSkillRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> SkillResponse:
    """Create a new user skill."""
    require_custom_skill_slot(session, current_user.id)
    db_skill = UserSkill(
        user_id=current_user.id,
        name=request.name,
        description=(request.description or "").strip() or None,
        triggers=json.dumps(request.triggers),
        instructions=request.instructions,
    )
    session.add(db_skill)
    session.commit()
    session.refresh(db_skill)

    log_with_context(logger, 20, "Skill created", user_id=current_user.id, skill_id=db_skill.id)
    return SkillResponse(
        id=db_skill.id,
        name=db_skill.name,
        description=db_skill.description,
        triggers=request.triggers,
        instructions=db_skill.instructions,
        source="user",
        is_active=db_skill.is_active,
        created_at=db_skill.created_at,
        updated_at=db_skill.updated_at,
    )


@router.put("/{skill_id}", response_model=SkillResponse)
async def update_skill(
    skill_id: str,
    request: UpdateSkillRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(get_accept_language),
) -> SkillResponse:
    """Update a user skill, or toggle is_active for a built-in official skill."""
    stmt = select(UserSkill).where(
        UserSkill.id == skill_id,
        UserSkill.user_id == current_user.id,
    )
    db_skill = session.exec(stmt).first()

    if not db_skill:
        official_target = _resolve_official_skill_target(session, current_user.id, skill_id)
        if official_target is None:
            raise APIException(
                status_code=404,
                error_code=ErrorCode.NOT_FOUND,
                detail="Skill not found",
            )
        public, link = official_target
        if any(
            field is not None
            for field in (request.name, request.description, request.triggers, request.instructions)
        ):
            raise APIException(
                status_code=403,
                error_code=ErrorCode.NOT_AUTHORIZED,
                detail="Added public skills are read-only",
            )
        if request.is_active is not None:
            link = skill_package_service.set_official_skill_active(
                session,
                current_user.id,
                public.id,
                is_active=request.is_active,
            )
            session.commit()
            session.refresh(link)
        triggers = skill_package_service.parse_skill_json_array(
            public.tags,
            field_name="public_skill.tags",
            record_id=public.id,
        )
        _, public_resource_counts = skill_package_service.count_resources(
            session, public_skill_ids=[public.id]
        )
        localized_name, localized_desc = localized_skill_text(
            source=public.source,
            name=public.name,
            description=public.description,
            language=language,
        )
        hidden = skill_package_service.instructions_hidden_from_users(public)
        return SkillResponse(
            id=link.id if link is not None else public.id,
            name=(link.custom_name if link and link.custom_name else localized_name),
            description=localized_desc,
            triggers=triggers,
            instructions="" if hidden else public.instructions,
            instructions_hidden=hidden,
            source="added",
            is_active=link.is_active if link is not None else True,
            resource_count=public_resource_counts.get(public.id, 0),
        )

    # Update fields
    if request.name is not None:
        db_skill.name = request.name
    if request.description is not None:
        # 空字符串表示清空描述（前端编辑时清空输入框会送 ""）
        db_skill.description = request.description.strip() or None
    if request.triggers is not None:
        db_skill.triggers = json.dumps(request.triggers)
    if request.instructions is not None:
        db_skill.instructions = request.instructions
    if request.is_active is not None:
        db_skill.is_active = request.is_active

    db_skill.updated_at = utcnow()
    session.add(db_skill)
    session.commit()
    session.refresh(db_skill)

    triggers = skill_package_service.parse_skill_json_array(
        db_skill.triggers,
        field_name="user_skill.triggers",
        record_id=db_skill.id,
    )
    user_resource_counts, _ = skill_package_service.count_resources(
        session, user_skill_ids=[db_skill.id]
    )
    log_with_context(logger, 20, "Skill updated", skill_id=skill_id)
    return SkillResponse(
        id=db_skill.id,
        name=db_skill.name,
        description=db_skill.description,
        triggers=triggers,
        instructions=db_skill.instructions,
        source="user",
        is_active=db_skill.is_active,
        resource_count=user_resource_counts.get(db_skill.id, 0),
        created_at=db_skill.created_at,
        updated_at=db_skill.updated_at,
    )


@router.delete("/{skill_id}")
async def delete_skill(
    skill_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> dict:
    """Delete a user skill, or persist opt-out for a built-in official skill."""
    stmt = select(UserSkill).where(
        UserSkill.id == skill_id,
        UserSkill.user_id == current_user.id,
    )
    db_skill = session.exec(stmt).first()

    if not db_skill:
        official_target = _resolve_official_skill_target(session, current_user.id, skill_id)
        if official_target is None:
            raise APIException(
                status_code=404,
                error_code=ErrorCode.NOT_FOUND,
                detail="Skill not found",
            )
        public, link = official_target
        if link is not None and not link.is_active:
            raise APIException(
                status_code=404,
                error_code=ErrorCode.NOT_FOUND,
                detail="Skill not found",
            )
        skill_package_service.set_official_skill_active(
            session,
            current_user.id,
            public.id,
            is_active=False,
        )
        session.commit()
        log_with_context(logger, 20, "Official skill opted out", skill_id=public.id)
        return {"success": True, "message": "Skill deleted"}

    skill_package_service.delete_user_skill_resources(session, db_skill.id)
    session.delete(db_skill)
    session.commit()

    log_with_context(logger, 20, "Skill deleted", skill_id=skill_id)
    return {"success": True, "message": "Skill deleted"}


# ==================== My Skills Endpoints ====================


class AddedSkillResponse(BaseModel):
    """Response model for an added public skill."""
    id: str
    public_skill_id: str
    name: str
    description: str | None
    # 官方技能不回传正文：instructions 为空串、instructions_hidden 为 True
    instructions: str
    instructions_hidden: bool = False
    category: str
    source: str  # "added"
    is_active: bool
    added_at: datetime


class MySkillsResponse(BaseModel):
    """Response model for my skills list."""
    user_skills: list[SkillResponse]
    added_skills: list[AddedSkillResponse]
    total: int


@router.get("/my-skills", response_model=MySkillsResponse)
async def get_my_skills(
    search: str | None = None,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(get_accept_language),
) -> MySkillsResponse:
    """Get all skills for current user (custom + added from public).

    Args:
        search: Optional search query to filter skills by name or description (case-insensitive)
    """
    search_pattern = f"%{search}%" if search else None

    # Get user's custom skills
    user_stmt = select(UserSkill).where(UserSkill.user_id == current_user.id)
    if search_pattern:
        user_stmt = user_stmt.where(
            (UserSkill.name.ilike(search_pattern)) |
            (UserSkill.description.ilike(search_pattern))
        )
    user_skills_db = session.exec(user_stmt).all()
    user_resource_counts, _ = skill_package_service.count_resources(
        session, user_skill_ids=[db_skill.id for db_skill in user_skills_db]
    )
    share_statuses = skill_package_service.get_share_statuses(session, user_skills_db)

    user_skills = []
    for db_skill in user_skills_db:
        triggers = skill_package_service.parse_skill_json_array(
            db_skill.triggers,
            field_name="user_skill.triggers",
            record_id=db_skill.id,
        )
        user_skills.append(SkillResponse(
            id=db_skill.id,
            name=db_skill.name,
            description=db_skill.description,
            triggers=triggers,
            instructions=db_skill.instructions,
            source="user",
            is_active=db_skill.is_active,
            resource_count=user_resource_counts.get(db_skill.id, 0),
            share_status=share_statuses.get(db_skill.id),
            created_at=db_skill.created_at,
            updated_at=db_skill.updated_at,
        ))

    # Get user's added non-official public skills
    community_stmt = (
        select(UserAddedSkill, PublicSkill)
        .join(PublicSkill, UserAddedSkill.public_skill_id == PublicSkill.id)
        .where(
            UserAddedSkill.user_id == current_user.id,
            UserAddedSkill.is_active,
            # 与 load_active_skills 口径一致：下架/驳回的公共技能不再出现在列表里
            PublicSkill.status == "approved",
            PublicSkill.source != "official",
        )
        .order_by(UserAddedSkill.added_at, UserAddedSkill.id)
    )
    if search_pattern:
        community_stmt = community_stmt.where(
            (PublicSkill.name.ilike(search_pattern))
            | (PublicSkill.description.ilike(search_pattern))
            | (UserAddedSkill.custom_name.ilike(search_pattern))
        )
    community_results = session.exec(community_stmt).all()

    added_skills = []
    for added, public in community_results:
        hidden = skill_package_service.instructions_hidden_from_users(public)
        name, description = localized_skill_text(
            source=public.source, name=public.name, description=public.description, language=language
        )
        added_skills.append(AddedSkillResponse(
            id=added.id,
            public_skill_id=public.id,
            name=added.custom_name or name,
            description=description,
            instructions="" if hidden else public.instructions,
            instructions_hidden=hidden,
            category=public.category,
            source="added",
            is_active=added.is_active,
            added_at=added.added_at,
        ))

    # Active approved official skills (built-in by default unless opted out)
    for public, link in skill_package_service.list_active_official_skills(session, current_user.id):
        hidden = skill_package_service.instructions_hidden_from_users(public)
        localized_name, localized_desc = localized_skill_text(
            source=public.source,
            name=public.name,
            description=public.description,
            language=language,
        )
        display_name = (link.custom_name if link and link.custom_name else localized_name)
        if not _matches_skill_search(
            search, display_name, localized_desc, public.name, public.description
        ):
            continue
        added_skills.append(AddedSkillResponse(
            id=link.id if link is not None else public.id,
            public_skill_id=public.id,
            name=display_name,
            description=localized_desc,
            instructions="" if hidden else public.instructions,
            instructions_hidden=hidden,
            category=public.category,
            source="added",
            is_active=True,
            added_at=link.added_at if link is not None else public.created_at,
        ))

    total = len(user_skills) + len(added_skills)
    log_with_context(logger, 20, "My skills listed", user_id=current_user.id, total=total)

    return MySkillsResponse(
        user_skills=user_skills,
        added_skills=added_skills,
        total=total,
    )


# ==================== Share Skill Endpoints ====================


class ShareSkillRequest(BaseModel):
    """Request model for sharing a skill."""
    category: ShareCategory = "writing"


class ShareSkillResponse(BaseModel):
    """Response model for sharing a skill."""
    success: bool
    message: str
    public_skill_id: str | None = None


@router.post("/{skill_id}/share", response_model=ShareSkillResponse)
async def share_skill(
    skill_id: str,
    request: ShareSkillRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> ShareSkillResponse:
    """Share a user skill to the public library (requires admin approval)."""
    # Find the user skill
    stmt = select(UserSkill).where(
        UserSkill.id == skill_id,
        UserSkill.user_id == current_user.id,
    )
    user_skill = session.exec(stmt).first()

    if not user_skill:
        raise APIException(
            status_code=404,
            error_code=ErrorCode.NOT_FOUND,
            detail="Skill not found",
        )

    if user_skill.is_shared:
        existing_public = (
            session.get(PublicSkill, user_skill.shared_skill_id)
            if user_skill.shared_skill_id
            else None
        )

        # Allow resubmission when previous shared skill was rejected or link is stale.
        if existing_public is None or existing_public.status == "rejected":
            user_skill.is_shared = False
            user_skill.shared_skill_id = None
            user_skill.updated_at = utcnow()
            session.add(user_skill)
        else:
            return ShareSkillResponse(
                success=False,
                message="Skill already shared",
                public_skill_id=user_skill.shared_skill_id,
            )

    # Create public skill (pending approval)
    public_skill = PublicSkill(
        name=user_skill.name,
        description=user_skill.description,
        instructions=user_skill.instructions,
        category=request.category,
        tags=json.dumps(skill_package_service.parse_skill_json_array(
            user_skill.triggers,
            field_name="user_skill.triggers",
            record_id=user_skill.id,
        )),
        skill_metadata=user_skill.skill_metadata or "{}",
        source="community",
        author_id=current_user.id,
        status="pending",
    )
    try:
        session.add(public_skill)
        session.flush()
        skill_package_service.copy_resources_to_public_skill(
            session, user_skill.id, public_skill.id
        )

        # Stage the source-skill link in the same transaction as the public copy.
        user_skill.is_shared = True
        user_skill.shared_skill_id = public_skill.id
        user_skill.updated_at = utcnow()
        session.add(user_skill)
        session.commit()
        session.refresh(public_skill)
    except Exception:
        session.rollback()
        raise

    log_with_context(
        logger, 20, "Skill shared",
        user_id=current_user.id,
        skill_id=skill_id,
        public_skill_id=public_skill.id,
    )

    return ShareSkillResponse(
        success=True,
        message="Skill submitted for review",
        public_skill_id=public_skill.id,
    )


# ==================== Batch Operations Endpoints ====================


class BatchUpdateRequest(BaseModel):
    """Request model for batch skill operations."""
    skill_ids: list[str]
    action: str  # "enable" | "disable" | "delete"


class BatchUpdateResponse(BaseModel):
    """Response model for batch skill operations."""
    success: bool
    updated_count: int
    message: str


@router.post("/batch-update", response_model=BatchUpdateResponse)
async def batch_update_skills(
    request: BatchUpdateRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> BatchUpdateResponse:
    """Batch update skills (enable/disable/delete).

    Args:
        request: BatchUpdateRequest with skill_ids and action

    Actions:
        - enable: Set is_active=True for all specified skills
        - disable: Set is_active=False for all specified skills
        - delete: Delete all specified skills
    """
    if request.action not in ("enable", "disable", "delete"):
        raise APIException(
            status_code=400,
            error_code=ErrorCode.VALIDATION_ERROR,
            detail="Invalid action. Must be 'enable', 'disable', or 'delete'",
        )

    if not request.skill_ids:
        return BatchUpdateResponse(
            success=True,
            updated_count=0,
            message="No skills to update",
        )

    updated_count = 0

    # Process user skills
    user_stmt = select(UserSkill).where(
        UserSkill.id.in_(request.skill_ids),
        UserSkill.user_id == current_user.id,
    )
    user_skills = session.exec(user_stmt).all()

    for skill in user_skills:
        if request.action == "delete":
            skill_package_service.delete_user_skill_resources(session, skill.id)
            session.delete(skill)
        else:
            skill.is_active = request.action == "enable"
            skill.updated_at = utcnow()
            session.add(skill)
        updated_count += 1

    # Process added public skills (existing links by UserAddedSkill.id)
    added_stmt = (
        select(UserAddedSkill, PublicSkill)
        .join(PublicSkill, UserAddedSkill.public_skill_id == PublicSkill.id)
        .where(
            UserAddedSkill.id.in_(request.skill_ids),
            UserAddedSkill.user_id == current_user.id,
        )
    )
    added_pairs = session.exec(added_stmt).all()
    community_added = [added for added, public in added_pairs if public.source != "official"]
    official_added = [added for added, public in added_pairs if public.source == "official"]
    handled_official_public_ids = {added.public_skill_id for added in official_added}

    if request.action == "delete" and community_added:
        deleted_public_skill_ids = session.execute(
            delete(UserAddedSkill)
            .where(
                col(UserAddedSkill.id).in_([added.id for added in community_added]),
                col(UserAddedSkill.user_id) == current_user.id,
            )
            .returning(col(UserAddedSkill.id), col(UserAddedSkill.public_skill_id))
            .execution_options(synchronize_session="fetch")
        ).scalars("public_skill_id").all()
        updated_count += len(deleted_public_skill_ids)

        # Count only links this transaction deleted, with atomic arithmetic.
        for public_skill_id, dec in sorted(Counter(deleted_public_skill_ids).items()):
            session.execute(
                update(PublicSkill)
                .where(col(PublicSkill.id) == public_skill_id)
                .values(add_count=case((col(PublicSkill.add_count) > dec, col(PublicSkill.add_count) - dec), else_=0))
                .execution_options(synchronize_session=False)
            )
    else:
        for added in community_added:
            added.is_active = request.action == "enable"
            session.add(added)
            updated_count += 1

    # Official skills persist opt-out as is_active=False (never deleted, never mutating add_count).
    for added in official_added:
        added.is_active = request.action == "enable"
        session.add(added)
        updated_count += 1

    # Also handle virtual (no-row) or PublicSkill.id-addressed approved official skills.
    official_public_stmt = select(PublicSkill).where(
        col(PublicSkill.id).in_(request.skill_ids),
        PublicSkill.source == "official",
        PublicSkill.status == "approved",
    )
    for public in session.exec(official_public_stmt).all():
        if public.id in handled_official_public_ids:
            continue
        handled_official_public_ids.add(public.id)
        if request.action in ("disable", "delete"):
            skill_package_service.set_official_skill_active(
                session,
                current_user.id,
                public.id,
                is_active=False,
            )
            updated_count += 1
        else:
            existing_link = session.exec(
                select(UserAddedSkill).where(
                    UserAddedSkill.user_id == current_user.id,
                    UserAddedSkill.public_skill_id == public.id,
                )
            ).first()
            if existing_link is not None and not existing_link.is_active:
                existing_link.is_active = True
                session.add(existing_link)
            updated_count += 1

    session.commit()

    action_past = {
        "enable": "enabled",
        "disable": "disabled",
        "delete": "deleted",
    }[request.action]

    log_with_context(
        logger, 20, f"Skills batch {action_past}",
        user_id=current_user.id,
        action=request.action,
        count=updated_count,
    )

    return BatchUpdateResponse(
        success=True,
        updated_count=updated_count,
        message=f"Successfully {action_past} {updated_count} skill(s)",
    )


# ==================== Skill Package Endpoints ====================


class ImportSkillResponse(BaseModel):
    """Response model for importing a skill package."""

    skill: SkillResponse
    warnings: list[str]


class SkillResourceInfo(BaseModel):
    """Metadata of a skill resource file."""

    path: str
    size: int
    updated_at: datetime | None = None


class SkillResourceListResponse(BaseModel):
    """Response model for listing skill resources."""

    resources: list[SkillResourceInfo]


class SkillResourceContentResponse(BaseModel):
    """Response model for a skill resource's content."""

    path: str
    content: str


class UpsertSkillResourceRequest(BaseModel):
    """Request model for creating/replacing a skill resource."""

    path: str
    content: NulFreeStr


class _ImportUploadRoute(APIRoute):
    """
    按 Content-Length 在解析 multipart 之前拒收超大上传。

    FastAPI 在跑依赖和端点之前就会把整个表单读完（文件落到临时文件），端点里再判断
    已经晚了；所以这一检查放在路由处理器外层。没有 Content-Length（分块传输）时
    仍由端点里的读取上限兜底。
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def handler(request: Request) -> Response:
            content_length = request.headers.get("content-length")
            if (
                content_length
                and content_length.strip().isdigit()
                and int(content_length) > skill_package_service.MAX_IMPORT_REQUEST_BYTES
            ):
                raise skill_package_service.package_error_to_api(
                    SkillPackageError(
                        f"技能包不能超过 {skill_package_service.MAX_ZIP_BYTES // 1024 // 1024} MiB",
                        kind="too_large",
                    )
                )
            return await original_handler(request)

        return handler


async def import_skill(
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> ImportSkillResponse:
    """Import a standard skill package (.zip) or a single SKILL.md (.md).

    Scripts and non-text files are never stored; they are reported in `warnings`.
    """
    try:
        skill_package_service.ensure_upload_size(file.size)
    except SkillPackageError as exc:
        raise skill_package_service.package_error_to_api(exc) from exc
    data = await file.read(skill_package_service.MAX_UPLOAD_READ_BYTES)
    # 解压、YAML 解析、校验都是纯 CPU 工作，放到线程池里跑，不阻塞事件循环；
    # 落库只有几条 INSERT，沿用本文件其他端点的做法留在请求 session 上。
    parsed = await asyncio.to_thread(
        skill_package_service.parse_skill_upload, file.filename, data
    )
    require_custom_skill_slot(session, current_user.id)
    db_skill, warnings = skill_package_service.import_skill_package(
        session, current_user.id, file.filename, data, parsed=parsed
    )
    user_resource_counts, _ = skill_package_service.count_resources(
        session, user_skill_ids=[db_skill.id]
    )
    return ImportSkillResponse(
        skill=SkillResponse(
            id=db_skill.id,
            name=db_skill.name,
            description=db_skill.description,
            triggers=skill_package_service.parse_skill_json_array(
                db_skill.triggers,
                field_name="user_skill.triggers",
                record_id=db_skill.id,
            ),
            instructions=db_skill.instructions,
            source="user",
            is_active=db_skill.is_active,
            resource_count=user_resource_counts.get(db_skill.id, 0),
            created_at=db_skill.created_at,
            updated_at=db_skill.updated_at,
        ),
        warnings=warnings,
    )


router.add_api_route(
    "/import",
    import_skill,
    methods=["POST"],
    response_model=ImportSkillResponse,
    route_class_override=_ImportUploadRoute,
)


@router.get("/{skill_id}/export")
async def export_skill(
    skill_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> Response:
    """Export an own or added skill as a standard skill package (zip attachment)."""
    filename, data = skill_package_service.export_skill_package(session, current_user.id, skill_id)
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{skill_id}/resources", response_model=SkillResourceListResponse)
async def list_skill_resources(
    skill_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> SkillResourceListResponse:
    """List resource files of an own or added skill."""
    resources = skill_package_service.list_resources(session, current_user.id, skill_id)
    return SkillResourceListResponse(
        resources=[
            SkillResourceInfo(path=item.path, size=item.size, updated_at=item.updated_at)
            for item in resources
        ]
    )


@router.get("/{skill_id}/resources/content", response_model=SkillResourceContentResponse)
async def get_skill_resource_content(
    skill_id: str,
    path: str = Query(..., description="Resource path, e.g. references/style.md"),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> SkillResourceContentResponse:
    """Get the content of one resource file of an own or added skill."""
    resource = skill_package_service.get_resource(session, current_user.id, skill_id, path)
    return SkillResourceContentResponse(path=resource.path, content=resource.content)


@router.put("/{skill_id}/resources", response_model=SkillResourceInfo)
async def upsert_skill_resource(
    skill_id: str,
    request: UpsertSkillResourceRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> SkillResourceInfo:
    """Create or replace a resource file of an own skill."""
    resource = skill_package_service.upsert_resource(
        session, current_user.id, skill_id, request.path, request.content
    )
    return SkillResourceInfo(path=resource.path, size=resource.size, updated_at=resource.updated_at)


@router.delete("/{skill_id}/resources")
async def delete_skill_resource(
    skill_id: str,
    path: str = Query(..., description="Resource path, e.g. references/style.md"),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> dict:
    """Delete a resource file of an own skill."""
    skill_package_service.delete_resource(session, current_user.id, skill_id, path)
    return {"success": True, "message": "Skill resource deleted"}
