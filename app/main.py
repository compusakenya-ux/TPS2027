"""FastAPI application entrypoint, security headers middleware, static mounts, and startup bootstrap."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import DATA_DIR, STATIC_DIR, UPLOADS_DIR, settings
from app.database import SessionLocal, init_db
from app.models import County
from app.routers.auth_router import router as auth_router
from app.routers.counting_router import router as counting_router
from app.routers.dashboard_router import router as dashboard_router
from app.routers.voting_router import router as voting_router
from app.security import seed_default_users
from app.services.simulation import simulation_engine

logger = logging.getLogger(__name__)

# Strict Content Security Policy allowing only self + vetted visualization CDNs (zero unsafe-eval)
CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://unpkg.com https://cdn.jsdelivr.net "
    "https://maps.googleapis.com https://maps.gstatic.com; "
    "style-src 'self' 'unsafe-inline' https://unpkg.com https://cdnjs.cloudflare.com "
    "https://fonts.googleapis.com https://maps.googleapis.com; "
    "font-src 'self' data: https://cdnjs.cloudflare.com https://fonts.gstatic.com; "
    "img-src 'self' data: blob: https://*.basemaps.cartocdn.com https://*.tile.openstreetmap.org "
    "https://maps.googleapis.com https://maps.gstatic.com https://unpkg.com; "
    "connect-src 'self' https://maps.googleapis.com https://maps.gstatic.com "
    "https://*.basemaps.cartocdn.com https://*.tile.openstreetmap.org; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self';"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach hardened security response headers to every HTTP response."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=(), payment=()",
        )
        response.headers.setdefault("Content-Security-Policy", CSP_POLICY)
        if settings.ENVIRONMENT == "production":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response


def _bootstrap_database() -> None:
    """Initialize schema, auto-seed IEBC dataset if DB is empty and seed archive exists, and seed default users."""
    init_db()
    db = SessionLocal()
    try:
        county_count = int(db.execute(select(func.count(County.id))).scalar_one() or 0)
        seed_file = DATA_DIR / "seed" / "iebc_2027_seed.json.gz"
        if county_count == 0 and seed_file.is_file():
            try:
                from scripts.import_iebc_data import import_into_db

                logger.info("Database empty; auto-bootstrapping IEBC dataset from %s", seed_file)
                import_into_db()
            except Exception as exc:
                logger.warning("Auto-bootstrap of IEBC seed skipped/failed: %s", exc)
        seed_default_users(db)
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Startup & graceful shutdown lifecycle hooks."""
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    _bootstrap_database()
    try:
        yield
    finally:
        simulation_engine.stop_background()


def create_app() -> FastAPI:
    """Build and configure the Decision 2027 FastAPI application."""
    application = FastAPI(
        title=f"{settings.PROJECT_TITLE} — {settings.PROJECT_SUBTITLE}",
        description=(
            "Kenya August 10, 2027 General Election Command Center: "
            "Voting Mode, 5-Seat Transmission/Counting Mode, RBAC, Cryptographic Audit Trail & AI Analyst."
        ),
        version="2027.1.0",
        lifespan=lifespan,
    )

    application.add_middleware(SecurityHeadersMiddleware)

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    application.include_router(auth_router)
    application.include_router(voting_router)
    application.include_router(counting_router)
    application.include_router(dashboard_router)

    return application


app = create_app()
