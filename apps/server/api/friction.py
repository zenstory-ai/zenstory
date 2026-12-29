"""Refusals and failed uploads the server never sees, reported by the web app.

A file stopped in the page (too large, wrong type, too long) or an upload that ended
without an API answer leaves no trace here. Everything the server does answer is recorded
by the server itself (``services/features/friction_service.py``), so the web app must not
report those. Authenticated, rate limited, enums and integers only: no file name or text
can be sent. See feature/2026-12-29-user-friction-daily.md.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field

from core.error_codes import ErrorCode
from core.error_handler import APIException
from middleware.rate_limit import check_rate_limit
from models import User
from services.core.auth_service import get_current_active_user
from services.features.friction_service import (
    SURFACE_DRAFT_IMPORT,
    SURFACE_MATERIAL_UPLOAD,
    SURFACE_REFERENCE_UPLOAD,
    FrictionExtension,
    record_friction,
)

router = APIRouter(prefix="/api/v1/friction", tags=["friction"])

# The page reports against the route it would have called, so a file refused in the page
# and the same file refused by the server count as one problem.
_SURFACES = {
    "draft_import": SURFACE_DRAFT_IMPORT,
    "reference_upload": SURFACE_REFERENCE_UPLOAD,
    "material_upload": SURFACE_MATERIAL_UPLOAD,
}

Count = Annotated[int, Field(strict=True, ge=0, le=10**12)]


class ClientFrictionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface: Literal["draft_import", "reference_upload", "material_upload"]
    code: Literal[
        "ERR_FILE_TOO_LARGE",
        "ERR_FILE_TYPE_INVALID",
        "ERR_FILE_CONTENT_TOO_LONG",
        "UPLOAD_NETWORK_FAILED",
        "UPLOAD_GATEWAY_FAILED",
    ]
    extension: FrictionExtension | None = None
    bytes: Count | None = None
    count: Count | None = None
    limit: Count | None = None
    http_status: Annotated[int, Field(strict=True, ge=100, le=599)] | None = None


@router.post("/events", status_code=status.HTTP_204_NO_CONTENT)
def record_client_friction(
    body: ClientFrictionRequest,
    http_request: Request,
    current_user: User = Depends(get_current_active_user),
) -> None:
    """Count one refusal the page made itself, or one upload that got no API answer."""
    # Per account, not per account and IP: a phone changing networks keeps one budget.
    allowed, _ = check_rate_limit(
        http_request, f"friction_events:{current_user.id}", 60, 60, include_client_ip=False
    )
    if not allowed:
        raise APIException(
            error_code=ErrorCode.AUTH_RATE_LIMIT_EXCEEDED,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )
    record_friction(
        current_user.id, _SURFACES[body.surface], body.code, body.model_dump(exclude={"surface", "code"})
    )
