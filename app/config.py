"""Central configuration and hard electoral invariants for Decision 2027 — Elections Control HQ."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Project directories
BASE_DIR: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = BASE_DIR / "data"
TEMPLATES_DIR: Path = BASE_DIR / "templates"
STATIC_DIR: Path = BASE_DIR / "static"

# Load .env from project root if present
load_dotenv(BASE_DIR / ".env")

# Allow UPLOAD_DIR env override (e.g., Docker/Cloud Run persistent volume)
UPLOADS_DIR: Path = Path(os.getenv("UPLOAD_DIR", str(BASE_DIR / "uploads"))).resolve()
UPLOAD_DIR: Path = UPLOADS_DIR

# Immutable IEBC / Electoral Hard Caps
MAX_VOTERS_PER_STATION: int = 700
MAX_NATIONAL_REGISTERED_VOTERS: int = 27_000_000

# Statutory Form mapping per elective seat
FORM_TYPE_BY_SEAT: dict[str, str] = {
    "presidential": "Form 34A",
    "mp": "Form 35A",
    "women_rep": "Form 36A",
    "governor": "Form 37A",
    "senator": "Form 38A",
}

_DEV_FALLBACK_SECRET = "decision-2027-dev-only-secret-key-change-in-production-64bytes!!"


def _resolve_secret_key() -> str:
    env = os.getenv("ENVIRONMENT", "development").strip().lower()
    secret = os.getenv("SECRET_KEY", "").strip()
    if secret:
        if len(secret) < 32:
            logger.warning("SECRET_KEY is shorter than 32 characters; use a strong 32+ byte secret in production.")
        return secret
    if env == "production":
        raise RuntimeError("SECRET_KEY environment variable MUST be set in production.")
    return _DEV_FALLBACK_SECRET


def _resolve_database_url() -> str:
    raw = os.getenv("DATABASE_URL", "").strip()
    if raw:
        return raw
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db_path = (DATA_DIR / "decision2027.db").resolve()
    return f"sqlite:///{db_path.as_posix()}"


@dataclass(frozen=True)
class Settings:
    PROJECT_TITLE: str = "Decision 2027"
    PROJECT_SUBTITLE: str = "Elections Control HQ"
    ELECTION_DATE: str = os.getenv("ELECTION_DATE", "2027-08-10")
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development").strip().lower()

    # Hard electoral caps (immutable)
    MAX_VOTERS_PER_STATION: int = MAX_VOTERS_PER_STATION
    MAX_NATIONAL_REGISTERED_VOTERS: int = MAX_NATIONAL_REGISTERED_VOTERS

    # Database
    DATABASE_URL: str = _resolve_database_url()

    # Auth / JWT / Cookies / CSRF
    SECRET_KEY: str = _resolve_secret_key()
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "480"))
    COOKIE_NAME: str = "d2027_access_token"
    CSRF_COOKIE_NAME: str = "d2027_csrf_token"
    CSRF_HEADER_NAME: str = "X-CSRF-Token"
    COOKIE_SECURE: bool = os.getenv("COOKIE_SECURE", "false").strip().lower() == "true"

    # Rate Limiting & Proxy Trust
    TRUSTED_PROXY: bool = os.getenv("TRUSTED_PROXY", "false").strip().lower() == "true"
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS: int = int(os.getenv("LOGIN_RATE_LIMIT_MAX_ATTEMPTS", "10"))
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = int(os.getenv("LOGIN_RATE_LIMIT_WINDOW_SECONDS", "300"))

    # Uploads (stored outside static/)
    MAX_UPLOAD_BYTES: int = 5 * 1024 * 1024  # 5 MB hard cap
    ALLOWED_UPLOAD_MIMES: tuple[str, ...] = (
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/pdf",
    )

    # External APIs & Deployment Metadata
    GOOGLE_MAPS_API_KEY: str = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
    GCP_PROJECT_ID: str = os.getenv("GCP_PROJECT_ID", "pkmombasa").strip()
    DOCKERHUB_REPO: str = os.getenv("DOCKERHUB_REPO", "pkmombasa/decision-2027").strip()

    # Default Demo Credentials (env-overridable)
    DEFAULT_PA_PASSWORD: str = os.getenv("DEFAULT_PA_PASSWORD", "PA2027!Secure")
    DEFAULT_CPA1_PASSWORD: str = os.getenv("DEFAULT_CPA1_PASSWORD", "CPA12027!Secure")
    DEFAULT_CPA2_PASSWORD: str = os.getenv("DEFAULT_CPA2_PASSWORD", "CPA22027!Secure")
    DEFAULT_NCA_PASSWORD: str = os.getenv("DEFAULT_NCA_PASSWORD", "NCA2027!Secure")


settings = Settings()
