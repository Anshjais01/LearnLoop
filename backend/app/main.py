"""Kramet Learn FastAPI application factory, middleware, error handlers, and router mounting."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.api.routers import (
    analytics,
    assistant,
    auth,
    byok,
    courses,
    health,
    jobs,
    lessons,
    notes,
    profile,
    progress,
    quizzes,
    schedule,
    streaks,
)
from app.core.config import Settings, get_settings
from app.core.crypto import validate_master_key_on_startup
from app.core.db import configure_session_local
from app.core.errors import AppError
from app.core.rate_limit import limiter
from app.services.llm.provider import LLMError
from app.services.transcripts.provider import TranscriptError
from app.services.youtube.client import YouTubeError

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Prevent httpx from logging full request URLs containing API key query parameters.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    cfg: Settings = getattr(app.state, "settings", None) or get_settings()
    if cfg.is_restricted_env:
        validate_master_key_on_startup(cfg)
        if cfg.inline_job_execution:
            logger.warning(
                "INLINE_JOB_EXECUTION=true in %s environment. Set INLINE_JOB_EXECUTION=false "
                "when running a dedicated worker container to prevent API replicas from "
                "executing long-running jobs or spawning Node extractors.",
                cfg.environment,
            )
    configure_session_local()
    yield


_CSP_POLICY = (
    b"default-src 'self'; "
    b"script-src 'self' https://www.youtube.com https://s.ytimg.com; "
    b"style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    b"font-src 'self' https://fonts.gstatic.com data:; "
    b"img-src 'self' data: https://i.ytimg.com https://yt3.ggpht.com https:; "
    b"frame-src https://www.youtube.com https://www.youtube-nocookie.com; "
    b"connect-src 'self'; "
    b"object-src 'none'; "
    b"base-uri 'self'; "
    b"frame-ancestors 'none'"
)

_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    (b"content-security-policy", _CSP_POLICY),
)

_HSTS_HEADER: tuple[bytes, bytes] = (
    b"strict-transport-security",
    b"max-age=31536000; includeSubDomains",
)


class _SecurityHeadersMiddleware:
    """Pure ASGI middleware adding security headers without buffering SSE streams."""

    def __init__(self, app: object, *, enable_hsts: bool = False) -> None:
        self.app = app
        self._enable_hsts = enable_hsts

    async def __call__(self, scope: object, receive: object, send: object) -> None:
        if not isinstance(scope, dict) or scope.get("type") != "http":
            await self.app(scope, receive, send)  # type: ignore[operator]
            return

        req_headers = {
            bytes(k).lower(): bytes(v).lower()
            for k, v in (scope.get("headers") or [])
        }
        is_https = (
            scope.get("scheme") == "https"
            or req_headers.get(b"x-forwarded-proto") == b"https"
        )

        async def _send_with_headers(message: dict[str, object]) -> None:
            if message.get("type") == "http.response.start":
                raw_val = message.get("headers")
                raw_headers: list[tuple[bytes, bytes]] = (
                    list(raw_val) if isinstance(raw_val, (list, tuple)) else []
                )
                existing = {k.lower() for k, _ in raw_headers}
                for name, value in _SECURITY_HEADERS:
                    if name not in existing:
                        raw_headers.append((name, value))
                if self._enable_hsts and is_https and _HSTS_HEADER[0] not in existing:
                    raw_headers.append(_HSTS_HEADER)
                message["headers"] = raw_headers
            await send(message)  # type: ignore[operator]

        await self.app(scope, receive, _send_with_headers)  # type: ignore[operator]


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the Kramet Learn FastAPI application."""
    cfg = settings or get_settings()
    app = FastAPI(
        title=f"{cfg.app_name} API",
        version="0.1.0",
        docs_url="/api/docs" if not cfg.is_restricted_env else None,
        openapi_url="/openapi.json" if not cfg.is_restricted_env else None,
        redoc_url=None,
        lifespan=_lifespan,
    )

    app.state.settings = cfg
    app.state.limiter = limiter

    app.add_middleware(_SecurityHeadersMiddleware, enable_hsts=cfg.is_restricted_env)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", cfg.csrf_header_name],
        expose_headers=["Content-Disposition"],
    )

    @app.exception_handler(AppError)
    async def _app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(YouTubeError)
    async def _yt_error_handler(_request: Request, exc: YouTubeError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(LLMError)
    async def _llm_error_handler(_request: Request, exc: LLMError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(TranscriptError)
    async def _transcript_error_handler(_request: Request, exc: TranscriptError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(RateLimitExceeded)
    async def _rate_limit_handler(_request: Request, exc: RateLimitExceeded) -> JSONResponse:
        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "code": "rate_limited",
                    "message": f"Rate limit exceeded: {exc.detail}",
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Invalid request payload.",
                    "details": {"errors": exc.errors()},
                }
            },
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(
        _request: Request, _exc: Exception
    ) -> JSONResponse:
        logger.exception("Unhandled server exception")
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "An unexpected internal error occurred.",
                }
            },
            headers={k.decode("ascii"): v.decode("ascii") for k, v in _SECURITY_HEADERS},
        )

    app.include_router(health.router, prefix="/api")

    api_v1_routers = [
        auth.router,
        byok.router,
        profile.router,
        courses.router,
        jobs.router,
        schedule.router,
        lessons.router,
        notes.router,
        quizzes.router,
        progress.router,
        streaks.router,
        assistant.router,
        analytics.router,
    ]
    for router in api_v1_routers:
        app.include_router(router, prefix="/api/v1")

    @app.get("/")
    async def root() -> dict[str, str]:
        return {"message": "Welcome to the Kramet Learn API"}

    return app


app = create_app()
