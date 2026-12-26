import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from backend.core.config import get_settings
from backend.core.errors import (
    AppError,
    app_error_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_error_handler,
)
from backend.core.rate_limit import TokenBucketRateLimitMiddleware
from backend.db.session import create_redis_client, engine
from backend.modules.auth.router import router as auth_router
from backend.modules.orders.router import router as orders_router
from backend.modules.payments.router import router as payments_router
from backend.modules.riders.router import router as riders_router
from backend.modules.support.router import router as support_router


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        req_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:16]}"
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    redis = create_redis_client()
    app.state.redis = redis
    try:
        yield
    finally:
        await redis.aclose()
        await engine.dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    cors_origins = settings.cors_origins_list
    allow_wildcard = "*" in cors_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=not allow_wildcard,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    app.add_middleware(TokenBucketRateLimitMiddleware)
    app.add_middleware(RequestIdMiddleware)

    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)

    app.include_router(auth_router)
    app.include_router(orders_router)
    app.include_router(riders_router)
    app.include_router(payments_router)
    app.include_router(support_router)

    if settings.eval_mode:
        from backend.modules.eval.router import router as eval_router

        app.include_router(eval_router)

    async def _health_payload(request: Request) -> dict:
        redis_ok = False
        db_ok = False
        try:
            redis_ok = bool(await request.app.state.redis.ping())
        except Exception:
            redis_ok = False
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            db_ok = True
        except Exception:
            db_ok = False
        return {
            "status": "ok" if (redis_ok and db_ok) else "degraded",
            "service": settings.app_name,
            "version": settings.app_version,
            "redis": "up" if redis_ok else "down",
            "database": "up" if db_ok else "down",
            "eval_mode": settings.eval_mode,
        }

    @app.get("/health", tags=["health"])
    async def health(request: Request) -> dict:
        return await _health_payload(request)

    @app.get("/api/health", tags=["health"])
    async def api_health(request: Request) -> dict:
        return await _health_payload(request)

    return app


app = create_app()
