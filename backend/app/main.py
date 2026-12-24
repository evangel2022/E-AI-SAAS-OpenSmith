"""FastAPI application factory for the OpenSmith API (v0.1.1)."""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .config import APP_VERSION, DATA_FORMAT_VERSION, get_settings
from .errors import error_body, install_exception_handlers
from .routers import (
    auth,
    dashboard,
    feedback,
    ingestion,
    orgs,
    otlp,
    projects,
    reads,
    system,
)

logger = logging.getLogger("opensmith.api")
request_logger = logging.getLogger("opensmith.access")

API_PREFIX = "/api/v1"


def _security_headers(settings) -> dict[str, str]:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Resource-Policy": "same-origin",
        "X-XSS-Protection": "0",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    }
    if settings.cookie_secure:
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return headers


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="OpenSmith API",
        description=(
            "OpenSmith v0.1.1 — LLM/agent observability. The sole AI execution "
            "engine is DeepSeek Harness. Data format version "
            f"{DATA_FORMAT_VERSION}. See docs/API.md for the normative contract."
        ),
        version=APP_VERSION,
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
    )
    install_exception_handlers(app)

    async def _tune_threadpool() -> None:
        """Size AnyIO's worker-thread limiter for concurrent API bursts.

        FastAPI runs sync dependencies and ``run_in_threadpool`` work on the
        AnyIO default limiter (40 tokens by default).  With >40 concurrent
        ingestion clients, requests holding a DB connection can wait for a
        thread token while auth calls occupy every token waiting for a DB
        connection from the bounded pool.  Raising the limiter above the
        expected burst avoids that starvation; DB concurrency remains bounded
        by the SQLAlchemy pool.
        """

        from anyio.to_thread import current_default_thread_limiter

        limiter = current_default_thread_limiter()
        if limiter.total_tokens < settings.threadpool_tokens:
            limiter.total_tokens = settings.threadpool_tokens
            logger.info(
                "api threadpool limiter raised to %s tokens", settings.threadpool_tokens
            )

    # FastAPI 0.168 removed ``add_event_handler``; ``on_event("startup")``
    # remains available and runs inside the serving event loop, where
    # AnyIO's default thread limiter can be resized.
    app.on_event("startup")(_tune_threadpool)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = uuid.uuid4().hex[:16]
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 - never leak details
            logger.exception("unhandled middleware error: %s", type(exc).__name__)
            response = JSONResponse(
                status_code=500,
                content=error_body("internal_error", "An unexpected error occurred."),
            )
        duration_ms = (time.perf_counter() - started) * 1000.0
        response.headers.setdefault("X-Request-ID", request_id)
        # Rate-limit dependencies store their X-RateLimit-* / Retry-After
        # headers on request.state so allowed responses, 429s and errors from
        # rate-limited endpoints all carry the same accounting headers.
        rate_limit_headers = getattr(request.state, "rate_limit_headers", None)
        if rate_limit_headers:
            for key, value in rate_limit_headers.items():
                response.headers.setdefault(key, value)
        for key, value in _security_headers(settings).items():
            response.headers.setdefault(key, value)
        path = request.url.path
        if path.startswith(API_PREFIX):
            response.headers.setdefault("Cache-Control", "no-store")
        # Structured, readable request log: no bodies, headers, query strings,
        # or credentials are ever logged.
        request_logger.info(
            "request method=%s path=%s status=%s duration_ms=%.1f request_id=%s",
            request.method,
            path,
            response.status_code,
            duration_ms,
            request_id,
        )
        return response

    for r in (
        system.router,
        auth.router,
        projects.router,
        orgs.router,
        orgs.admin_router,
        ingestion.router,
        otlp.router,
        reads.router,
        feedback.router,
        dashboard.router,
    ):
        app.include_router(r, prefix=API_PREFIX)

    return app


app = create_app()
