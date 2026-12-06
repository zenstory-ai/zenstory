"""
Export API endpoints.

Provides endpoints for exporting project content to downloadable files.
"""
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Response
from sqlmodel import Session

from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.project_access import verify_project_ownership
from database import get_session
from models import User
from services.core.auth_service import get_current_active_user
from services.features.export_service import export_drafts_to_txt
from services.quota_service import quota_service
from services.subscription.defaults import SUPPORTED_EXPORT_FORMATS, normalize_export_formats
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1", tags=["export"])

# Export filename suffix per locale: (draft_suffix, script_suffix)
_EXPORT_FILENAME_SUFFIXES: dict[str, tuple[str, str]] = {
    "zh": ("正文", "正文"),
    "zh-TW": ("正文", "劇本"),
    "en": ("Draft", "Script"),
    "id": ("Naskah", "Skrip"),
    "pt": ("Manuscrito", "Roteiro"),
    "es": ("Manuscrito", "Guion"),
    "ja": ("本文", "脚本"),
    "ko": ("원고", "대본"),
    "vi": ("Bản thảo", "Kịch bản"),
}


def _export_filename_suffix(lang: str | None, *, is_script: bool) -> str:
    from core.i18n import canonical_language

    resolved = "zh" if (not lang or not lang.strip()) else (canonical_language(lang) or "en")
    draft_suffix, script_suffix = _EXPORT_FILENAME_SUFFIXES.get(
        resolved, _EXPORT_FILENAME_SUFFIXES["en"]
    )
    return script_suffix if is_script else draft_suffix


@router.get("/projects/{project_id}/export/drafts")
def export_project_drafts(
    project_id: str,
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
    accept_language: str | None = Header(default=None),
):
    """
    Export all drafts from a project as a single TXT file.

    The drafts are merged in chapter order with titles and separators, under the
    work title.

    Args:
        project_id: The project ID to export drafts from

    Returns:
        A downloadable TXT file with all drafts merged

    Raises:
        403: If the user doesn't own the project
        404: If the project doesn't exist or has no drafts
    """
    log_with_context(
        logger,
        20,  # INFO
        "export_project_drafts called",
        project_id=project_id,
        user_id=current_user.id,
    )

    # 1. Verify project exists, is owned by current_user (or superuser), and is not soft-deleted
    project = verify_project_ownership(
        project_id,
        current_user,
        session,
        forbidden_error_code=ErrorCode.NOT_AUTHORIZED_TO_EXPORT,
    )

    # Check export format restriction
    requested_format = "txt"
    plan = quota_service.get_user_plan(session, current_user.id)
    raw_allowed_formats = plan.features.get("export_formats")
    if raw_allowed_formats is None:
        allowed_formats = list(SUPPORTED_EXPORT_FORMATS)
    else:
        allowed_formats = normalize_export_formats(raw_allowed_formats)
    if requested_format not in allowed_formats:
        raise APIException(
            error_code=ErrorCode.QUOTA_EXPORT_FORMAT_RESTRICTED,
            status_code=402,
            detail=f"Export format '{requested_format}' is not available on your plan. Available: {', '.join(allowed_formats)}",
        )

    # 3. Generate export content
    from core.i18n import resolve_user_language

    lang = resolve_user_language(session, current_user.id, accept_language)
    content = export_drafts_to_txt(session, project_id, title=project.name)
    is_script = project.project_type == "screenplay"
    suffix = _export_filename_suffix(lang, is_script=is_script)
    filename = f"{project.name}_{suffix}.txt"

    if not content:
        log_with_context(
            logger,
            20,  # INFO: valid business response for an empty project
            "export_project_drafts: No drafts found",
            project_id=project_id,
            user_id=current_user.id,
        )
        raise APIException(
            error_code=ErrorCode.EXPORT_NO_DRAFTS,
            status_code=404
        )

    log_with_context(
        logger,
        20,  # INFO
        "export_project_drafts completed",
        project_id=project_id,
        user_id=current_user.id,
        content_length=len(content),
        filename=filename,
    )

    # 4. Add UTF-8 BOM for Windows Notepad compatibility
    content = '\ufeff' + content

    # 5. Build filename with RFC 5987 encoding for Chinese characters
    encoded_filename = quote(filename)

    # 6. Return as downloadable file
    return Response(
        content=content.encode('utf-8'),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}"
        }
    )
