from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from schoolsync.api.logging_utils import RequestLoggingMiddleware, configure_logging
from schoolsync.api.problems import ProblemException, build_problem_response
from schoolsync.api.routes import builds, joins, suggestions, versions
from schoolsync.config import Settings, load_api_keys, load_settings
from schoolsync.db.pool import create_pool

logger = logging.getLogger("schoolsync.app")


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = cfg
        app.state.api_keys = load_api_keys(cfg.tenants_file)
        app.state.db_pool = create_pool(
            cfg.database_url,
            min_size=cfg.db_pool_min,
            max_size=cfg.db_pool_max,
        )
        app.state.build_executor = ThreadPoolExecutor(
            max_workers=cfg.build_workers,
            thread_name_prefix="schoolsync-build",
        )
        try:
            yield
        finally:
            app.state.build_executor.shutdown(wait=True)
            app.state.db_pool.close()

    app = FastAPI(
        title="SchoolSync Schema Registry & Clean-Table Service",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(RequestLoggingMiddleware)

    @app.exception_handler(ProblemException)
    async def _problem_handler(_request: Request, exc: ProblemException):
        return build_problem_response(
            status=exc.status,
            code=exc.code,
            title=exc.title,
            detail=exc.detail,
            result=exc.result,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(_request: Request, exc: RequestValidationError):
        parts = []
        for err in exc.errors()[:5]:
            loc = ".".join(str(x) for x in err.get("loc", []))
            msg = err.get("msg", "Invalid value")
            parts.append(f"{loc}: {msg}" if loc else msg)
        detail = "; ".join(parts) or "Request validation failed."
        return build_problem_response(
            status=422,
            code="validation_error",
            title="Unprocessable Entity",
            detail=detail,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_handler(_request: Request, exc: StarletteHTTPException):
        code = "not_found" if exc.status_code == 404 else f"http_{exc.status_code}"
        title = "Not Found" if exc.status_code == 404 else "HTTP Error"
        detail = str(exc.detail) if exc.detail else title
        return build_problem_response(
            status=exc.status_code,
            code=code,
            title=title,
            detail=detail,
        )

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, _exc: Exception):
        logger.exception(
            "unhandled_exception",
            extra={
                "request_id": getattr(request.state, "request_id", None),
                "tenant_id": getattr(request.state, "tenant_id", None),
                "method": request.method,
                "path": request.url.path,
            },
        )
        return build_problem_response(
            status=500,
            code="internal_error",
            title="Internal Server Error",
            detail="An unexpected error occurred.",
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    tenant_router = APIRouter(prefix="/v1/tenants/{tenant}")
    tenant_router.include_router(suggestions.router)
    tenant_router.include_router(versions.router)
    tenant_router.include_router(builds.router)
    tenant_router.include_router(joins.router)
    app.include_router(tenant_router)

    return app


app = create_app()
