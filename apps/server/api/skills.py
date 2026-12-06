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

import json
from collections import Counter
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Header, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, BeforeValidator, Field
from sqlalchemy import case, delete, update
from sqlalchemy.orm import defer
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
from config.datetime_utils import normalize_datetime_to_utc, utcnow
from config.official_skill_translations import localized_skill_text
from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.http_etag import (
    apply_conditional_headers,
    build_not_modified_response,
    if_none_match_matches,
    weak_etag_from_hash,
)
from core.i18n import resolve_user_language
from core.permissions import require_custom_skill_slot
from database import get_session, session_scope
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


def _resolve_request_language(
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    accept_language: str | None = Header(None, alias="Accept-Language"),
) -> str:
    """Resolve response language from Accept-Language header with authenticated ui_language fallback."""
    return resolve_user_language(session, getattr(current_user, "id", None), accept_language)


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


def _build_user_skill_response(
    db_skill: UserSkill,
    *,
    resource_count: int = 0,
    share_status: str | None = None,
    triggers: list[str] | None = None,
    include_instructions: bool = True,
) -> SkillResponse:
    parsed_triggers = (
        triggers
        if triggers is not None
        else skill_package_service.parse_skill_json_array(
            db_skill.triggers,
            field_name="user_skill.triggers",
            record_id=db_skill.id,
        )
    )
    return SkillResponse(
        id=db_skill.id,
        name=db_skill.name,
        description=db_skill.description,
        triggers=parsed_triggers,
        instructions=db_skill.instructions if include_instructions else "",
        source="user",
        is_active=db_skill.is_active,
        resource_count=resource_count,
        share_status=share_status,
        created_at=db_skill.created_at,
        updated_at=db_skill.updated_at,
    )


def _build_public_skill_response(
    public: PublicSkill,
    *,
    link: UserAddedSkill | None = None,
    language: str = "zh",
    display_name: str | None = None,
    localized_desc: str | None = None,
    resource_count: int = 0,
    is_active: bool | None = None,
    include_instructions: bool = True,
) -> SkillResponse:
    if display_name is None:
        loc_name, loc_desc = localized_skill_text(
            source=public.source,
            name=public.name,
            description=public.description,
            language=language,
        )
        display_name = link.custom_name if link and link.custom_name else loc_name
        localized_desc = loc_desc
    hidden = skill_package_service.instructions_hidden_from_users(public)
    triggers = skill_package_service.parse_skill_json_array(
        public.tags,
        field_name="public_skill.tags",
        record_id=public.id,
    )
    resolved_active = is_active if is_active is not None else (link.is_active if link is not None else True)
    return SkillResponse(
        id=link.id if link is not None else public.id,
        name=display_name,
        description=localized_desc,
        triggers=triggers,
        instructions="" if (hidden or not include_instructions) else public.instructions,
        instructions_hidden=hidden,
        source="added",
        is_active=resolved_active,
        resource_count=resource_count,
    )


def _query_user_skill_sets(
    session: Session,
    user_id: str,
    search: str | None,
    language: str,
    *,
    order_custom: bool = False,
    include_instructions: bool = True,
) -> tuple[
    list[UserSkill],
    list[tuple[UserAddedSkill, PublicSkill]],
    list[tuple[PublicSkill, UserAddedSkill | None, str, str | None]],
]:
    search_pattern = f"%{search}%" if search else None

    user_options = [defer(UserSkill.skill_metadata)]
    if not include_instructions:
        user_options.append(defer(UserSkill.instructions))
    user_stmt = (
        select(UserSkill)
        .options(*user_options)
        .where(UserSkill.user_id == user_id)
    )
    if order_custom:
        user_stmt = user_stmt.order_by(UserSkill.created_at, UserSkill.id)
    if search_pattern:
        user_stmt = user_stmt.where(
            (UserSkill.name.ilike(search_pattern)) | (UserSkill.description.ilike(search_pattern))
        )
    user_skills = list(session.exec(user_stmt).all())

    community_options = [defer(PublicSkill.skill_metadata)]
    if not include_instructions:
        community_options.append(defer(PublicSkill.instructions))
    community_stmt = (
        select(UserAddedSkill, PublicSkill)
        .options(*community_options)
        .join(PublicSkill, UserAddedSkill.public_skill_id == PublicSkill.id)
        .where(
            UserAddedSkill.user_id == user_id,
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
    community_results = list(session.exec(community_stmt).all())

    official_entries: list[tuple[PublicSkill, UserAddedSkill | None, str, str | None]] = []
    for public, link in skill_package_service.list_active_official_skills(session, user_id):
        localized_name, localized_desc = localized_skill_text(
            source=public.source,
            name=public.name,
            description=public.description,
            language=language,
        )
        display_name = link.custom_name if link and link.custom_name else localized_name
        if not _matches_skill_search(
            search, display_name, localized_desc, public.name, public.description
        ):
            continue
        official_entries.append((public, link, display_name, localized_desc))

    return user_skills, community_results, official_entries


# ==================== Endpoints ====================


def _build_skills_list_etag(
    *,
    user_id: str,
    language: str,
    include_instructions: bool,
    search: str | None,
    user_skills: list[UserSkill],
    community_results: list[tuple[UserAddedSkill, PublicSkill]],
    official_entries: list[tuple[PublicSkill, UserAddedSkill | None, str, str | None]],
    user_resource_counts: dict[str, int],
    public_resource_counts: dict[str, int],
    share_statuses: dict[str, str],
) -> str:
    def _ts(dt: datetime | None) -> str:
        return normalize_datetime_to_utc(dt).isoformat() if dt is not None else ""

    parts: list[str] = [
        f"skills:{user_id}:{language}:{int(include_instructions)}:{search or ''}"
    ]
    for db_skill in user_skills:
        parts.append(
            f"u:{db_skill.id}:{_ts(db_skill.updated_at)}:{int(db_skill.is_active)}:"
            f"{user_resource_counts.get(db_skill.id, 0)}:{share_statuses.get(db_skill.id) or ''}"
        )
    for added, public in community_results:
        parts.append(
            f"c:{added.id}:{public.id}:{_ts(public.updated_at)}:"
            f"{int(added.is_active)}:{added.custom_name or ''}:"
            f"{public_resource_counts.get(public.id, 0)}"
        )
    for public, link, display_name, localized_desc in official_entries:
        link_id = link.id if link is not None else ""
        parts.append(
            f"o:{link_id}:{public.id}:{_ts(public.updated_at)}:"
            f"{display_name}:{localized_desc or ''}:{public_resource_counts.get(public.id, 0)}"
        )
    return weak_etag_from_hash("|".join(parts))


@router.get("", response_model=SkillListResponse)
def list_skills(
    response: Response,
    search: str | None = None,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(_resolve_request_language),
    include_instructions: Annotated[
        bool,
        Query(description="Whether to include full skill instructions in list items (default: true)"),
    ] = True,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
) -> SkillListResponse | Response:
    """List all skills for current user (custom + added community + active official)."""
    # Defer instructions during conditional validation so 304 avoids reading TOAST instructions.
    initial_include_instructions = include_instructions and not bool(if_none_match)
    user_skills, community_results, official_entries = _query_user_skill_sets(
        session,
        current_user.id,
        search,
        language,
        order_custom=True,
        include_instructions=initial_include_instructions,
    )
    user_resource_counts, public_resource_counts = skill_package_service.count_resources(
        session,
        user_skill_ids=[db_skill.id for db_skill in user_skills],
        public_skill_ids=(
            [public.id for _added, public in community_results]
            + [public.id for public, _link, _name, _desc in official_entries]
        ),
    )
    share_statuses = skill_package_service.get_share_statuses(session, user_skills)

    etag = _build_skills_list_etag(
        user_id=current_user.id,
        language=language,
        include_instructions=include_instructions,
        search=search,
        user_skills=user_skills,
        community_results=community_results,
        official_entries=official_entries,
        user_resource_counts=user_resource_counts,
        public_resource_counts=public_resource_counts,
        share_statuses=share_statuses,
    )
    if if_none_match_matches(if_none_match, etag):
        return build_not_modified_response(etag)

    if include_instructions and not initial_include_instructions:
        user_skills, community_results, official_entries = _query_user_skill_sets(
            session,
            current_user.id,
            search,
            language,
            order_custom=True,
            include_instructions=True,
        )
        user_resource_counts, public_resource_counts = skill_package_service.count_resources(
            session,
            user_skill_ids=[db_skill.id for db_skill in user_skills],
            public_skill_ids=(
                [public.id for _added, public in community_results]
                + [public.id for public, _link, _name, _desc in official_entries]
            ),
        )
        share_statuses = skill_package_service.get_share_statuses(session, user_skills)
        etag = _build_skills_list_etag(
            user_id=current_user.id,
            language=language,
            include_instructions=include_instructions,
            search=search,
            user_skills=user_skills,
            community_results=community_results,
            official_entries=official_entries,
            user_resource_counts=user_resource_counts,
            public_resource_counts=public_resource_counts,
            share_statuses=share_statuses,
        )

    skills: list[SkillResponse] = [
        _build_user_skill_response(
            db_skill,
            resource_count=user_resource_counts.get(db_skill.id, 0),
            share_status=share_statuses.get(db_skill.id),
            include_instructions=include_instructions,
        )
        for db_skill in user_skills
    ]
    skills.extend(
        _build_public_skill_response(
            public,
            link=added,
            language=language,
            resource_count=public_resource_counts.get(public.id, 0),
            include_instructions=include_instructions,
        )
        for added, public in community_results
    )
    skills.extend(
        _build_public_skill_response(
            public,
            link=link,
            display_name=display_name,
            localized_desc=localized_desc,
            resource_count=public_resource_counts.get(public.id, 0),
            is_active=True,
            include_instructions=include_instructions,
        )
        for public, link, display_name, localized_desc in official_entries
    )

    log_with_context(logger, 20, "Skills listed", user_id=current_user.id, count=len(skills))
    apply_conditional_headers(response, etag)
    return SkillListResponse(skills=skills, total=len(skills))


@router.post("", response_model=SkillResponse)
def create_skill(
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
    return _build_user_skill_response(db_skill, triggers=request.triggers)


@router.put("/{skill_id}", response_model=SkillResponse)
def update_skill(
    skill_id: str,
    request: UpdateSkillRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(_resolve_request_language),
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
        _, public_resource_counts = skill_package_service.count_resources(
            session, public_skill_ids=[public.id]
        )
        return _build_public_skill_response(
            public,
            link=link,
            language=language,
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

    user_resource_counts, _ = skill_package_service.count_resources(
        session, user_skill_ids=[db_skill.id]
    )
    log_with_context(logger, 20, "Skill updated", skill_id=skill_id)
    return _build_user_skill_response(
        db_skill, resource_count=user_resource_counts.get(db_skill.id, 0)
    )


@router.delete("/{skill_id}")
def delete_skill(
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
def get_my_skills(
    search: str | None = None,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(_resolve_request_language),
    include_instructions: Annotated[
        bool,
        Query(description="Whether to include full skill instructions in list items (default: true)"),
    ] = True,
) -> MySkillsResponse:
    """Get all skills for current user (custom + added from public)."""
    user_skills_db, community_results, official_entries = _query_user_skill_sets(
        session,
        current_user.id,
        search,
        language,
        include_instructions=include_instructions,
    )
    user_resource_counts, _ = skill_package_service.count_resources(
        session, user_skill_ids=[db_skill.id for db_skill in user_skills_db]
    )
    share_statuses = skill_package_service.get_share_statuses(session, user_skills_db)

    user_skills = [
        _build_user_skill_response(
            db_skill,
            resource_count=user_resource_counts.get(db_skill.id, 0),
            share_status=share_statuses.get(db_skill.id),
            include_instructions=include_instructions,
        )
        for db_skill in user_skills_db
    ]

    added_skills: list[AddedSkillResponse] = []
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
            instructions="" if (hidden or not include_instructions) else public.instructions,
            instructions_hidden=hidden,
            category=public.category,
            source="added",
            is_active=added.is_active,
            added_at=added.added_at,
        ))
    for public, link, display_name, localized_desc in official_entries:
        hidden = skill_package_service.instructions_hidden_from_users(public)
        added_skills.append(AddedSkillResponse(
            id=link.id if link is not None else public.id,
            public_skill_id=public.id,
            name=display_name,
            description=localized_desc,
            instructions="" if (hidden or not include_instructions) else public.instructions,
            instructions_hidden=hidden,
            category=public.category,
            source="added",
            is_active=True,
            added_at=link.added_at if link is not None else public.created_at,
        ))

    total = len(user_skills) + len(added_skills)
    log_with_context(logger, 20, "My skills listed", user_id=current_user.id, total=total)
    return MySkillsResponse(user_skills=user_skills, added_skills=added_skills, total=total)


@router.get("/{skill_id}", response_model=SkillResponse)
def get_skill(
    skill_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(_resolve_request_language),
) -> SkillResponse:
    """Get full details (including visible instructions) for an own or added skill."""
    owned = skill_package_service.resolve_owned_skill(session, current_user.id, skill_id)
    if owned.user_skill is not None:
        db_skill = owned.user_skill
        user_resource_counts, _ = skill_package_service.count_resources(
            session, user_skill_ids=[db_skill.id]
        )
        share_statuses = skill_package_service.get_share_statuses(session, [db_skill])
        return _build_user_skill_response(
            db_skill,
            resource_count=user_resource_counts.get(db_skill.id, 0),
            share_status=share_statuses.get(db_skill.id),
        )

    assert owned.public_skill is not None
    public = owned.public_skill
    _, public_resource_counts = skill_package_service.count_resources(
        session, public_skill_ids=[public.id]
    )
    return _build_public_skill_response(
        public,
        link=owned.added,
        language=language,
        resource_count=public_resource_counts.get(public.id, 0),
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
def share_skill(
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


def _batch_update_skills_sync(
    request: BatchUpdateRequest,
    session: Session,
    current_user: User,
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


@router.post("/batch-update", response_model=BatchUpdateResponse)
def batch_update_skills(
    request: BatchUpdateRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> BatchUpdateResponse:
    """Batch update skills (enable/disable/delete) in FastAPI's worker threadpool."""
    return _batch_update_skills_sync(request, session, current_user)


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
    # 落库在线程池里打开短生命周期 session_scope()，避免跨 await 占用连接池槽位。
    parsed = await run_in_threadpool(
        skill_package_service.parse_skill_upload, file.filename, data
    )

    def _persist_import() -> ImportSkillResponse:
        with session_scope() as session:
            require_custom_skill_slot(session, current_user.id)
            db_skill, warnings = skill_package_service.import_skill_package(
                session, current_user.id, file.filename, data, parsed=parsed
            )
            user_resource_counts, _ = skill_package_service.count_resources(
                session, user_skill_ids=[db_skill.id]
            )
            return ImportSkillResponse(
                skill=_build_user_skill_response(
                    db_skill, resource_count=user_resource_counts.get(db_skill.id, 0)
                ),
                warnings=warnings,
            )

    return await run_in_threadpool(_persist_import)


router.add_api_route(
    "/import",
    import_skill,
    methods=["POST"],
    response_model=ImportSkillResponse,
    route_class_override=_ImportUploadRoute,
)


@router.get("/{skill_id}/export")
def export_skill(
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
def list_skill_resources(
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
def get_skill_resource_content(
    skill_id: str,
    path: str = Query(..., description="Resource path, e.g. references/style.md"),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> SkillResourceContentResponse:
    """Get the content of one resource file of an own or added skill."""
    resource = skill_package_service.get_resource(session, current_user.id, skill_id, path)
    return SkillResourceContentResponse(path=resource.path, content=resource.content)


@router.put("/{skill_id}/resources", response_model=SkillResourceInfo)
def upsert_skill_resource(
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
def delete_skill_resource(
    skill_id: str,
    path: str = Query(..., description="Resource path, e.g. references/style.md"),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> dict:
    """Delete a resource file of an own skill."""
    skill_package_service.delete_resource(session, current_user.id, skill_id, path)
    return {"success": True, "message": "Skill resource deleted"}
