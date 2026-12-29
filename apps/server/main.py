# ruff: noqa: E402, I001
"""
zenstory API - Main application entry point

对话式 AI 辅助写小说工作台
"""

# Load environment variables from .env file FIRST
import asyncio
import gzip
import hashlib
import logging
import os
from collections.abc import Mapping
from contextlib import asynccontextmanager

from dotenv import load_dotenv

from scripts.check_python_runtime import check_pyexpat

load_dotenv()
check_pyexpat()

from config.logger_config import configure_logging
from utils.logger import get_logger, log_with_context

configure_logging()
logger = get_logger(__name__)

# Import routers and other modules
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.activation import router as activation_router
from api.admin import router as admin_router
from api.announcements import router as announcements_router
from api.agent import router as agent_router
from api.agent_api import router as agent_api_router
from api.agent_api_keys import router as agent_api_keys_router
from api.auth import router as auth_router
from api.chat import router as chat_router
from api.export import router as export_router
from api.feedback import router as feedback_router
from api.files import router as files_router
from api.friction import router as friction_router
from api.materials import router as materials_router
from api.oauth import router as oauth_router
from api.payments import router as payments_router
from api.persona import router as persona_router
from api.projects import router as projects_router
from api.workspace_onboarding import router as workspace_onboarding_router
from api.public_skills import router as public_skills_router
from api.skills import router as skills_router
from api.subscription import router as subscription_router
from api.search import router as file_search_router
from api.verification import router as verification_router
from api.versions import router as versions_router
from api.voice import router as voice_router
from sqlalchemy.exc import IntegrityError

from core.error_handler import (
    APIException,
    api_exception_handler,
    general_exception_handler,
    http_exception_handler,
    integrity_error_handler,
    validation_exception_handler,
)
from config.payment_settings import get_creem_settings, get_payment_settings
from database import dispose_async_engine, init_db
from middleware.body_size_limit import BodySizeLimitMiddleware
from middleware.logging_middleware import LoggingMiddleware
from services.infra.readiness_service import check_readiness
from services.skill_md_service import skill_md_service
from services.subscription.creem_service import creem_service
from services.subscription.zpay_service import zpay_service

_HOSTED_DOCS_DISABLED_ENVS = frozenset({"production", "prod", "staging"})
_DOCS_ENV_KEYS = ("ENVIRONMENT", "APP_ENV", "RAILWAY_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME", "FASTAPI_ENV")


def _is_api_docs_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Disable Swagger/ReDoc/OpenAPI by default in hosted environments unless explicitly enabled."""
    source = os.environ if env is None else env
    override = (source.get("ENABLE_API_DOCS") or "").strip().lower()
    if override in {"1", "true", "yes", "on"}:
        return True
    if override in {"0", "false", "no", "off"}:
        return False
    for key in _DOCS_ENV_KEYS:
        val = (source.get(key) or "").strip().lower()
        if val in _HOSTED_DOCS_DISABLED_ENVS:
            return False
    return True


def _fastapi_docs_kwargs(env: Mapping[str, str] | None = None) -> dict[str, str | None]:
    enabled = _is_api_docs_enabled(env)
    return {
        "docs_url": "/docs" if enabled else None,
        "redoc_url": "/redoc" if enabled else None,
        "openapi_url": "/openapi.json" if enabled else None,
    }


_API_DOCS_KWARGS = _fastapi_docs_kwargs()
_API_DOCS_ENABLED = _API_DOCS_KWARGS["docs_url"] is not None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Application lifespan handler."""
    await init_db()
    await dispose_async_engine()
    zpay_service.log_configuration_status(get_payment_settings())
    creem_service.log_configuration_status(get_creem_settings())
    log_with_context(
        logger,
        logging.INFO,
        f"{os.getenv('APP_NAME', 'zenstory API')} started successfully",
        version=os.getenv("APP_VERSION", "1.0.0"),
        docs_url=_API_DOCS_KWARGS["docs_url"],
        log_level=os.getenv("LOG_LEVEL", "INFO"),
    )
    # Deploy handover: let running generations wrap up before Uvicorn's grace ends.
    from agent.core.server_drain import install_sigterm_drain

    install_sigterm_drain(asyncio.get_running_loop().call_soon_threadsafe)
    yield
    from agent.core.server_drain import is_draining, shutdown_budget_remaining_s
    from api.agent import wait_for_detachable_streams, wait_for_stream_cleanup

    # Runs that outlived their connection hold no HTTP connection, so Uvicorn's graceful
    # shutdown does not wait for them. On a deploy handover their deadline was already
    # moved up; give them until shortly before the kill. Any other shutdown ends them now.
    await wait_for_detachable_streams(
        max(0.0, shutdown_budget_remaining_s() - 25) if is_draining() else 0.0
    )
    # Refunds, round outcomes and partial-history saves of ended streams run in background tasks.
    await wait_for_stream_cleanup(min(30.0, max(0.0, shutdown_budget_remaining_s() - 5)))
    # Usage-ledger rows and cancelled-stream cost settlements run in background tasks;
    # let in-flight ones land before process exit.
    from services.features.friction_service import flush_pending_friction
    from services.usage.llm_usage_service import drain_pending_usage_records
    from services.usage.model_call_guard import drain_pending_cost_settlements

    try:
        await asyncio.wait_for(
            asyncio.gather(
                drain_pending_usage_records(),
                drain_pending_cost_settlements(),
                asyncio.to_thread(flush_pending_friction),
            ),
            timeout=5,
        )
    except TimeoutError:
        logger.warning("Timed out after 5s draining pending usage/cost records on shutdown")


_UNCOMPRESSIBLE_EXACT_CONTENT_TYPES = frozenset({
    "text/event-stream",
    "application/zip",
    "application/gzip",
    "application/x-gzip",
    "application/pdf",
    "application/octet-stream",
})
_UNCOMPRESSIBLE_PREFIXES = (
    "audio/",
    "video/",
    "application/vnd.openxmlformats-officedocument.",
)


def _accepts_gzip(accept_encoding: str) -> bool:
    """Return True when the client's Accept-Encoding header permits gzip (q != 0)."""
    for raw_part in accept_encoding.split(","):
        part = raw_part.strip().lower()
        if not part:
            continue
        encoding, *params = (piece.strip() for piece in part.split(";"))
        if encoding != "gzip":
            continue
        q_val = 1.0
        for param in params:
            if param.startswith("q="):
                try:
                    q_val = float(param[2:].strip())
                except ValueError:
                    q_val = 0.0
        if q_val > 0.0:
            return True
    return False


def _is_uncompressible_content_type(content_type: str) -> bool:
    """Return True for SSE streams and already-compressed binary media types."""
    media_type = content_type.split(";", 1)[0].strip().lower()
    if not media_type:
        return False
    if media_type in _UNCOMPRESSIBLE_EXACT_CONTENT_TYPES:
        return True
    if media_type.startswith("image/") and media_type != "image/svg+xml":
        return True
    return media_type.startswith(_UNCOMPRESSIBLE_PREFIXES)


class SSESafeGZipMiddleware:
    """ASGI GZip middleware that strictly bypasses SSE and streaming responses.

    Unlike Starlette's stock ``GZipMiddleware``, this middleware:
    - Immediately forwards ``http.response.start`` for ``text/event-stream`` and
      already-compressed binary responses without holding headers until the first chunk.
    - Never compresses or buffers any multi-chunk streaming response (``more_body=True``).
    - Compresses complete non-streaming responses (JSON, plain text, HTML, SVG) >=
      ``minimum_size`` bytes with ``compresslevel`` and sets ``Vary: Accept-Encoding``.
    """

    def __init__(self, app: ASGIApp, minimum_size: int = 500, compresslevel: int = 6) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_headers = Headers(scope=scope)
        accepts_gzip = _accepts_gzip(request_headers.get("accept-encoding", ""))
        initial_message: Message | None = None
        started = False
        passthrough = False

        async def send_wrapper(message: Message) -> None:
            nonlocal initial_message, started, passthrough

            message_type = message["type"]
            if message_type == "http.response.start":
                status = int(message.get("status", 200))
                headers = Headers(raw=message.get("headers", []))
                if (
                    status < 200
                    or status in {204, 304}
                    or "content-encoding" in headers
                    or _is_uncompressible_content_type(headers.get("content-type", ""))
                ):
                    passthrough = True
                    started = True
                    await send(message)
                    return
                initial_message = {**message, "headers": list(message.get("headers", []))}
                return

            if message_type == "http.response.body":
                if passthrough:
                    await send(message)
                    return
                if not started:
                    started = True
                    assert initial_message is not None
                    more_body = bool(message.get("more_body", False))
                    body = message.get("body", b"")
                    if more_body:
                        # Any streaming response bypasses compression completely so chunks flush immediately.
                        passthrough = True
                        await send(initial_message)
                        await send(message)
                        return
                    if len(body) >= self.minimum_size:
                        mutable = MutableHeaders(raw=initial_message["headers"])
                        mutable.add_vary_header("Accept-Encoding")
                        if accepts_gzip:
                            compressed = gzip.compress(body, compresslevel=self.compresslevel)
                            if len(compressed) < len(body):
                                mutable["Content-Encoding"] = "gzip"
                                mutable["Content-Length"] = str(len(compressed))
                                message = {**message, "body": compressed}
                    await send(initial_message)
                    await send(message)
                    return
                await send(message)
                return

            if not started and initial_message is not None:
                started = True
                passthrough = True
                await send(initial_message)
            await send(message)

        await self.app(scope, receive, send_wrapper)


# Create FastAPI app
app = FastAPI(
    title=os.getenv("APP_NAME", "zenstory API"),
    description="对话式 AI 辅助写小说工作台",
    version=os.getenv("APP_VERSION", "1.0.0"),
    lifespan=lifespan,
    **_API_DOCS_KWARGS,
)

# Register global exception handlers
app.add_exception_handler(APIException, api_exception_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(IntegrityError, integrity_error_handler)
app.add_exception_handler(Exception, general_exception_handler)

# Middleware order: the last one added is the outermost, so requests flow
# CORS -> Logging -> GZip -> BodySizeLimit -> app. Logging sits inside CORS so even
# 500s it produces carry CORS headers, and outside GZip/BodySizeLimit so 413s and
# compressed wire sizes are logged with a request id.
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(SSESafeGZipMiddleware, minimum_size=500, compresslevel=6)
app.add_middleware(LoggingMiddleware)

# Configure CORS
environment = os.getenv("ENVIRONMENT", "development").strip().lower()
is_production_like = environment in {"production", "staging"}
cors_origins_env = os.getenv("CORS_ORIGINS", "")
configured_cors_origins = [origin.strip() for origin in cors_origins_env.split(",") if origin.strip()]

default_dev_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]

if is_production_like:
    all_origins = sorted(set(configured_cors_origins))
else:
    all_origins = sorted(set(configured_cors_origins + default_dev_origins))

app.add_middleware(
    CORSMiddleware,
    allow_origins=all_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Let the browser read correlation ids so feedback reports can be matched
    # to server logs, and the download filename the export endpoints send
    # (cross-origin JS cannot read Content-Disposition unless it is exposed).
    expose_headers=[
        "ETag",
        "X-Has-More",
        "X-Request-ID",
        "X-Trace-ID",
        "X-Agent-Run-ID",
        "X-Agent-Detach",
        "Content-Disposition",
    ],
    max_age=7200,
)

if is_production_like and not all_origins:
    log_with_context(
        logger,
        logging.WARNING,
        "CORS_ORIGINS is empty in production-like environment; browsers will reject cross-origin credentials requests",
        environment=environment,
    )

# Register routers
app.include_router(auth_router)
app.include_router(verification_router)
app.include_router(oauth_router)
app.include_router(projects_router)
app.include_router(files_router)
app.include_router(versions_router)
app.include_router(export_router)
app.include_router(agent_router)
app.include_router(chat_router)
app.include_router(voice_router)
app.include_router(skills_router)
app.include_router(public_skills_router)
app.include_router(materials_router)
app.include_router(admin_router)
app.include_router(announcements_router)
app.include_router(persona_router)
app.include_router(activation_router)
app.include_router(friction_router)
app.include_router(workspace_onboarding_router)
app.include_router(subscription_router)
app.include_router(payments_router)
app.include_router(agent_api_keys_router)
app.include_router(agent_api_router)
app.include_router(file_search_router)
app.include_router(feedback_router)


# Root endpoint
@app.get("/")
def read_root():
    """Health check endpoint."""
    payload = {
        "message": f"Welcome to {os.getenv('APP_NAME', 'zenstory API')} - ZenStory写作助手",
        "version": os.getenv("APP_VERSION", "1.0.0"),
    }
    if _API_DOCS_ENABLED:
        payload["docs"] = "/docs"
    return payload


# Health check endpoint
@app.get("/health")
def health_check():
    """Liveness check for the Railway deploy healthcheck; touches no dependency."""
    return {"status": "healthy"}


@app.get("/health/ready")
async def readiness_check():
    """Readiness check: database and (when configured) Redis, with short timeouts."""
    ready, payload = await check_readiness()
    return JSONResponse(status_code=200 if ready else 503, content=payload)


# SKILL.md endpoint (public, no authentication required)
@app.get("/skill.md", response_class=PlainTextResponse)
async def get_skill_md(request: Request, lang: str = "zh"):
    """Return SKILL.md documentation for AI agents.

    Args:
        lang: Language for documentation ("zh" for Chinese, "en" for English)

    Returns:
        SKILL.md content as plain text with cache headers
    """
    content = skill_md_service.generate_skill_md(lang)
    etag = '"' + hashlib.md5(content.encode()).hexdigest()[:16] + '"'

    if_none_match = request.headers.get("if-none-match")
    if if_none_match and if_none_match == etag:
        from starlette.responses import Response
        return Response(status_code=304, headers={"ETag": etag})

    return PlainTextResponse(
        content=content,
        headers={
            "Cache-Control": "public, max-age=300",
            "ETag": etag,
        },
    )


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
