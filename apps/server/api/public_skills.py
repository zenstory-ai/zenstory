"""
Public Skills API endpoints.

Provides FastAPI router for public skill discovery:
- GET /public-skills - List public skills (with filtering)
- GET /public-skills/{id} - Get skill details
- GET /public-skills/categories - Get category list
- POST /public-skills/{id}/add - Add skill to user's collection
- DELETE /public-skills/{id}/remove - Remove from user's collection
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel
from sqlalchemy import case, delete, literal, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, and_, col, func, select

from config.official_skill_translations import localized_skill_text, official_names_matching
from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.i18n import resolve_user_language
from database import get_session
from models import PublicSkill, User, UserAddedSkill
from services.core.auth_service import get_current_active_user
from services.skill_package_service import (
    instructions_hidden_from_users,
    parse_skill_json_array,
    set_official_skill_active,
)
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/public-skills", tags=["Public Skills"])


# ==================== Response Models ====================


# 列表接口只回传正文开头的预览（每页 20 个技能 × 最长 5 万字的正文太重）；
# 完整正文用 GET /public-skills/{id} 取。
LIST_INSTRUCTIONS_PREVIEW_CHARS = 500


class PublicSkillResponse(BaseModel):
    """Response model for a public skill."""
    id: str
    name: str
    description: str | None
    # 详情接口是完整正文；列表接口是开头的预览，被截断时 instructions_truncated 为 True。
    # 官方技能的正文不向用户返回：instructions 为空串、instructions_hidden 为 True。
    instructions: str
    instructions_truncated: bool = False
    instructions_hidden: bool = False
    category: str
    tags: list[str]
    source: str
    author_id: str | None
    author_name: str | None = None
    status: str
    add_count: int
    created_at: datetime
    is_added: bool = False  # Whether current user has added this skill


class PublicSkillListResponse(BaseModel):
    """Response model for public skill list."""
    skills: list[PublicSkillResponse]
    total: int
    page: int
    page_size: int


class CategoryResponse(BaseModel):
    """Response model for category."""
    name: str
    count: int


class CategoryListResponse(BaseModel):
    """Response model for category list."""
    categories: list[CategoryResponse]


class AddSkillResponse(BaseModel):
    """Response model for adding a skill."""
    success: bool
    message: str
    added_skill_id: str | None = None


# ==================== Helper Functions ====================


def _resolve_request_language(
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    accept_language: str | None = Header(None, alias="Accept-Language"),
) -> str:
    """Resolve response language from Accept-Language header with authenticated ui_language fallback."""
    return resolve_user_language(session, getattr(current_user, "id", None), accept_language)


def _skill_to_response(
    skill: PublicSkill,
    is_added: bool = False,
    author_name: str | None = None,
    preview_chars: int | None = None,
    language: str | None = None,
) -> PublicSkillResponse:
    """Convert PublicSkill model to response (preview_chars: 只回传正文开头这么多字符)."""
    tags = parse_skill_json_array(
        skill.tags,
        field_name="public_skill.tags",
        record_id=skill.id,
    )
    hidden = instructions_hidden_from_users(skill)
    instructions = "" if hidden else skill.instructions or ""
    truncated = preview_chars is not None and len(instructions) > preview_chars
    name, description = localized_skill_text(
        source=skill.source, name=skill.name, description=skill.description, language=language
    )
    return PublicSkillResponse(
        id=skill.id,
        name=name,
        description=description,
        instructions=instructions[:preview_chars] if truncated else instructions,
        instructions_truncated=truncated,
        instructions_hidden=hidden,
        category=skill.category,
        tags=tags,
        source=skill.source,
        author_id=skill.author_id,
        author_name=author_name,
        status=skill.status,
        add_count=skill.add_count,
        created_at=skill.created_at,
        is_added=is_added,
    )


def _get_author_name_map(session: Session, skills: list[PublicSkill]) -> dict[str, str]:
    """Build author_id -> username map for a skill list."""
    author_ids = {skill.author_id for skill in skills if skill.author_id}
    if not author_ids:
        return {}

    stmt = select(User.id, User.username).where(User.id.in_(author_ids))
    return dict(session.exec(stmt).all())


# ==================== Endpoints ====================


@router.get("/categories", response_model=CategoryListResponse)
def get_categories(
    session: Session = Depends(get_session),
    _current_user: User = Depends(get_current_active_user),
) -> CategoryListResponse:
    """Get list of skill categories with counts."""
    stmt = (
        select(PublicSkill.category, func.count(PublicSkill.id).label("count"))
        .where(PublicSkill.status == "approved")
        .group_by(PublicSkill.category)
        .order_by(func.count(PublicSkill.id).desc())
    )
    results = session.exec(stmt).all()

    categories = [
        CategoryResponse(name=row[0], count=row[1])
        for row in results
    ]

    return CategoryListResponse(categories=categories)


@router.get("", response_model=PublicSkillListResponse)
def list_public_skills(
    category: str | None = Query(None, description="Filter by category"),
    source: str | None = Query(None, description="Filter by source (official/community)"),
    search: str | None = Query(None, description="Search in name and description"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(_resolve_request_language),
) -> PublicSkillListResponse:
    """List public skills with filtering and pagination."""
    # Build base query for approved skills
    conditions = [PublicSkill.status == "approved"]

    if category:
        conditions.append(PublicSkill.category == category)
    if source:
        conditions.append(PublicSkill.source == source)
    if search:
        search_pattern = f"%{search}%"
        search_condition = PublicSkill.name.ilike(search_pattern) | PublicSkill.description.ilike(search_pattern)
        # Non-zh-CN readers search the localized names they see across all supported locales; official rows are stored in Simplified Chinese.
        localized_matches = (
            official_names_matching(search, language=language)
            if language and language != "zh"
            else []
        )
        if localized_matches:
            search_condition = search_condition | (
                (PublicSkill.source == "official") & PublicSkill.name.in_(localized_matches)
            )
        conditions.append(search_condition)

    # Count total
    count_stmt = select(func.count(PublicSkill.id)).where(and_(*conditions))
    total = session.exec(count_stmt).one()

    # Get paginated results without transferring full TOAST instructions/skill_metadata blobs:
    # official instructions are always hidden and community previews only need 500 chars (+1 for truncation check).
    offset = (page - 1) * page_size
    preview_expr = case(
        (PublicSkill.source == "official", literal("")),
        else_=func.substr(
            func.coalesce(PublicSkill.instructions, literal("")),
            1,
            LIST_INSTRUCTIONS_PREVIEW_CHARS + 1,
        ),
    ).label("instructions_preview")
    stmt = (
        select(
            PublicSkill.id,
            PublicSkill.name,
            PublicSkill.description,
            preview_expr,
            PublicSkill.category,
            PublicSkill.tags,
            PublicSkill.source,
            PublicSkill.author_id,
            PublicSkill.status,
            PublicSkill.add_count,
            PublicSkill.created_at,
        )
        .where(and_(*conditions))
        .order_by(PublicSkill.add_count.desc(), PublicSkill.created_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    rows = session.exec(stmt).all()
    author_ids = {row.author_id for row in rows if row.author_id}
    author_name_map = (
        dict(session.exec(select(User.id, User.username).where(User.id.in_(author_ids))).all())
        if author_ids
        else {}
    )

    # Get user's collection / official opt-out overrides
    skill_ids = [row.id for row in rows]
    link_by_public_id: dict[str, UserAddedSkill] = {}
    if skill_ids:
        link_stmt = select(UserAddedSkill).where(
            UserAddedSkill.user_id == current_user.id,
            col(UserAddedSkill.public_skill_id).in_(skill_ids),
        )
        link_by_public_id = {
            row.public_skill_id: row for row in session.exec(link_stmt).all()
        }

    def _is_skill_active_for_user(skill_id: str, skill_source: str) -> bool:
        link = link_by_public_id.get(skill_id)
        if skill_source == "official":
            # Approved official skills are built-in/active by default unless opted out.
            return link is None or link.is_active
        return link is not None and link.is_active

    # Convert projected rows to response (identical contract to _skill_to_response)
    skill_responses: list[PublicSkillResponse] = []
    for row in rows:
        tags = parse_skill_json_array(
            row.tags,
            field_name="public_skill.tags",
            record_id=row.id,
        )
        hidden = row.source == "official"
        preview_text = "" if hidden else (row.instructions_preview or "")
        truncated = len(preview_text) > LIST_INSTRUCTIONS_PREVIEW_CHARS
        name, description = localized_skill_text(
            source=row.source, name=row.name, description=row.description, language=language
        )
        skill_responses.append(
            PublicSkillResponse(
                id=row.id,
                name=name,
                description=description,
                instructions=(
                    preview_text[:LIST_INSTRUCTIONS_PREVIEW_CHARS] if truncated else preview_text
                ),
                instructions_truncated=truncated,
                instructions_hidden=hidden,
                category=row.category,
                tags=tags,
                source=row.source,
                author_id=row.author_id,
                author_name=author_name_map.get(row.author_id),
                status=row.status,
                add_count=row.add_count,
                created_at=row.created_at,
                is_added=_is_skill_active_for_user(row.id, row.source),
            )
        )

    log_with_context(
        logger, 20, "Public skills listed",
        user_id=current_user.id,
        total=total,
        page=page,
        filters={"category": category, "source": source, "search": search}
    )

    return PublicSkillListResponse(
        skills=skill_responses,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{skill_id}", response_model=PublicSkillResponse)
def get_public_skill(
    skill_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
    language: str = Depends(_resolve_request_language),
) -> PublicSkillResponse:
    """Get a public skill by ID."""
    skill = session.get(PublicSkill, skill_id)

    if not skill or skill.status != "approved":
        raise APIException(
            status_code=404,
            error_code=ErrorCode.NOT_FOUND,
            detail="Skill not found",
        )

    # Check if skill is active for user (official skills are active by default unless opted out)
    added_stmt = select(UserAddedSkill).where(
        UserAddedSkill.user_id == current_user.id,
        UserAddedSkill.public_skill_id == skill_id,
    )
    link = session.exec(added_stmt).first()
    is_added = (
        (link is None or link.is_active)
        if skill.source == "official"
        else (link is not None and link.is_active)
    )
    author_name = None
    if skill.author_id:
        author = session.get(User, skill.author_id)
        author_name = author.username if author else None

    return _skill_to_response(skill, is_added=is_added, author_name=author_name, language=language)


def _add_skill_to_collection_sync(
    skill_id: str,
    session: Session,
    current_user: User,
) -> AddSkillResponse:
    """Add a public skill to user's collection."""
    # Check skill exists and is approved
    skill = session.get(PublicSkill, skill_id)
    if not skill or skill.status != "approved":
        raise APIException(
            status_code=404,
            error_code=ErrorCode.NOT_FOUND,
            detail="Skill not found",
        )

    # Check if already added
    existing_stmt = select(UserAddedSkill).where(
        UserAddedSkill.user_id == current_user.id,
        UserAddedSkill.public_skill_id == skill_id,
    )
    existing = session.exec(existing_stmt).first()

    # Official skills are default-enabled built-ins: do not insert redundant rows or
    # inflate add_count; only re-enable if the user previously opted out.
    if skill.source == "official":
        if existing is None:
            return AddSkillResponse(
                success=False,
                message="Skill already added",
                added_skill_id=skill.id,
            )
        if not existing.is_active:
            existing.is_active = True
            session.add(existing)
            session.commit()
            session.refresh(existing)

            log_with_context(
                logger, 20, "Official skill re-enabled in collection",
                user_id=current_user.id,
                skill_id=skill_id,
                added_skill_id=existing.id,
            )
            return AddSkillResponse(
                success=True,
                message="Skill re-enabled successfully",
                added_skill_id=existing.id,
            )
        return AddSkillResponse(
            success=False,
            message="Skill already added",
            added_skill_id=existing.id,
        )

    if existing:
        if not existing.is_active:
            existing.is_active = True
            session.add(existing)
            session.commit()
            session.refresh(existing)

            log_with_context(
                logger, 20, "Skill re-enabled in collection",
                user_id=current_user.id,
                skill_id=skill_id,
                added_skill_id=existing.id,
            )
            return AddSkillResponse(
                success=True,
                message="Skill re-enabled successfully",
                added_skill_id=existing.id,
            )

        return AddSkillResponse(
            success=False,
            message="Skill already added",
            added_skill_id=existing.id,
        )

    # Add skill
    added_skill = UserAddedSkill(
        user_id=current_user.id,
        public_skill_id=skill_id,
    )
    session.add(added_skill)

    try:
        # Flush the unique collection link before counting it, in the same transaction.
        session.flush()
        session.execute(
            update(PublicSkill)
            .where(col(PublicSkill.id) == skill_id)
            .values(add_count=col(PublicSkill.add_count) + 1)
            .execution_options(synchronize_session=False)
        )
        session.commit()
    except IntegrityError:
        # Handle concurrent add requests idempotently
        session.rollback()
        existing = session.exec(existing_stmt).first()
        if existing:
            return AddSkillResponse(
                success=False,
                message="Skill already added",
                added_skill_id=existing.id,
            )
        raise

    session.refresh(added_skill)

    log_with_context(
        logger, 20, "Skill added to collection",
        user_id=current_user.id,
        skill_id=skill_id,
        skill_name=skill.name,
    )

    return AddSkillResponse(
        success=True,
        message="Skill added successfully",
        added_skill_id=added_skill.id,
    )


@router.post("/{skill_id}/add", response_model=AddSkillResponse)
def add_skill_to_collection(
    skill_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> AddSkillResponse:
    """Add a public skill to user's collection (runs in FastAPI's threadpool)."""
    return _add_skill_to_collection_sync(skill_id, session, current_user)


def _remove_skill_from_collection_sync(
    skill_id: str,
    session: Session,
    current_user: User,
) -> AddSkillResponse:
    """Remove a public skill from user's collection (or persist opt-out for official skills)."""
    skill = session.get(PublicSkill, skill_id)

    # Find the added skill link if one exists
    stmt = select(UserAddedSkill).where(
        UserAddedSkill.user_id == current_user.id,
        UserAddedSkill.public_skill_id == skill_id,
    )
    added_skill = session.exec(stmt).first()

    # Official skills are default-enabled built-ins: persist opt-out as is_active=False
    # instead of deleting the row (otherwise it would immediately reappear as active).
    if skill is not None and skill.source == "official":
        if added_skill is not None and not added_skill.is_active:
            raise APIException(
                status_code=404,
                error_code=ErrorCode.NOT_FOUND,
                detail="Skill not in your collection",
            )
        if added_skill is None and skill.status != "approved":
            raise APIException(
                status_code=404,
                error_code=ErrorCode.NOT_FOUND,
                detail="Skill not in your collection",
            )
        set_official_skill_active(session, current_user.id, skill_id, is_active=False)
        session.commit()

        log_with_context(
            logger, 20, "Official skill opted out from collection",
            user_id=current_user.id,
            skill_id=skill_id,
        )
        return AddSkillResponse(
            success=True,
            message="Skill removed successfully",
        )

    if not added_skill:
        raise APIException(
            status_code=404,
            error_code=ErrorCode.NOT_FOUND,
            detail="Skill not in your collection",
        )

    # A concurrent request may already have removed the observed link.
    deleted_id = session.execute(
        delete(UserAddedSkill)
        .where(col(UserAddedSkill.id) == added_skill.id, col(UserAddedSkill.user_id) == current_user.id)
        .returning(col(UserAddedSkill.id))
        .execution_options(synchronize_session="fetch")
    ).scalar_one_or_none()
    if deleted_id is not None:
        session.execute(
            update(PublicSkill)
            .where(col(PublicSkill.id) == skill_id)
            .values(add_count=case((col(PublicSkill.add_count) > 0, col(PublicSkill.add_count) - 1), else_=0))
            .execution_options(synchronize_session=False)
        )
    session.commit()

    log_with_context(
        logger, 20, "Skill removed from collection",
        user_id=current_user.id,
        skill_id=skill_id,
    )

    return AddSkillResponse(
        success=True,
        message="Skill removed successfully",
    )


@router.delete("/{skill_id}/remove", response_model=AddSkillResponse)
def remove_skill_from_collection(
    skill_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
) -> AddSkillResponse:
    """Remove a public skill from user's collection (runs in FastAPI's threadpool)."""
    return _remove_skill_from_collection_sync(skill_id, session, current_user)
