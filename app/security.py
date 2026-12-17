"""Security primitives: Argon2id, JWT/Cookie+CSRF, strict RBAC, upload validation, SHA-256 audit chain."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import jwt
from argon2 import PasswordHasher, Type as Argon2Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import (
    MAX_NATIONAL_REGISTERED_VOTERS,
    MAX_VOTERS_PER_STATION,
    UPLOADS_DIR,
    settings,
)
from app.database import get_db
from app.models import AuditLog, PollingStation, User, UserRole, utcnow

# ---------------------------------------------------------------------------
# Password Hashing (Argon2id — OWASP recommended)
# ---------------------------------------------------------------------------
_password_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Argon2Type.ID,
)


def hash_password(plain_password: str) -> str:
    """Hash a password using Argon2id."""
    if not plain_password or len(plain_password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


# ---------------------------------------------------------------------------
# Exact RBAC Permission Matrix (14 permissions across PA, CPA1, CPA2, NCA)
# ---------------------------------------------------------------------------
RBAC_PERMISSIONS: dict[str, set[UserRole]] = {
    "voting_record:post": {UserRole.PA},
    "voting_record:get": {UserRole.PA, UserRole.CPA1, UserRole.CPA2, UserRole.NCA},
    "voting_record:put": {UserRole.PA, UserRole.CPA1},
    "voting_record:delete": {UserRole.NCA},
    "votes_count:post": {UserRole.PA, UserRole.CPA1},
    "votes_count:get": {UserRole.PA, UserRole.CPA1, UserRole.CPA2, UserRole.NCA},
    "votes_count:put": {UserRole.PA, UserRole.CPA1},
    "votes_count:delete": {UserRole.NCA},
    "form_image:upload": {UserRole.PA, UserRole.CPA1},
    "form_image:delete": {UserRole.PA, UserRole.CPA1},
    "votes_count:transmit": {UserRole.PA, UserRole.CPA1},
    "audit_trail:get": {UserRole.CPA2, UserRole.NCA},
    "audit_trail:print_pdf": {UserRole.CPA2, UserRole.NCA},
    "user_management:manage": {UserRole.NCA},
}

ROLE_DESCRIPTIONS: dict[UserRole, str] = {
    UserRole.PA: "Party Agent (Polling Station)",
    UserRole.CPA1: "Constituency Party Agent",
    UserRole.CPA2: "County Party Agent",
    UserRole.NCA: "National Centre Agent / Control Centre Administrator",
}

RBAC_MATRIX_TABLE: list[dict[str, Any]] = [
    {
        "permission": "voting_record:post",
        "label": "Voting Record - POST",
        "PA": True,
        "CPA1": False,
        "CPA2": False,
        "NCA": False,
    },
    {
        "permission": "voting_record:get",
        "label": "Voting Record - GET",
        "PA": True,
        "CPA1": True,
        "CPA2": True,
        "NCA": True,
    },
    {
        "permission": "voting_record:put",
        "label": "Voting Record - PUT",
        "PA": True,
        "CPA1": True,
        "CPA2": False,
        "NCA": False,
    },
    {
        "permission": "voting_record:delete",
        "label": "Voting Record - DELETE",
        "PA": False,
        "CPA1": False,
        "CPA2": False,
        "NCA": True,
    },
    {
        "permission": "votes_count:post",
        "label": "Votes Count - POST",
        "PA": True,
        "CPA1": True,
        "CPA2": False,
        "NCA": False,
    },
    {
        "permission": "votes_count:get",
        "label": "Votes Count - GET",
        "PA": True,
        "CPA1": True,
        "CPA2": True,
        "NCA": True,
    },
    {
        "permission": "votes_count:put",
        "label": "Votes Count - PUT",
        "PA": True,
        "CPA1": True,
        "CPA2": False,
        "NCA": False,
    },
    {
        "permission": "votes_count:delete",
        "label": "Votes Count - DELETE",
        "PA": False,
        "CPA1": False,
        "CPA2": False,
        "NCA": True,
    },
    {
        "permission": "form_image:upload",
        "label": "Uploading Image (Statutory Form)",
        "PA": True,
        "CPA1": True,
        "CPA2": False,
        "NCA": False,
    },
    {
        "permission": "form_image:delete",
        "label": "Deleting Uploaded Image",
        "PA": True,
        "CPA1": True,
        "CPA2": False,
        "NCA": False,
    },
    {
        "permission": "votes_count:transmit",
        "label": "Transmitting to Total Votes Counted Tally",
        "PA": True,
        "CPA1": True,
        "CPA2": False,
        "NCA": False,
    },
    {
        "permission": "audit_trail:get",
        "label": "Audit Trail - GET",
        "PA": False,
        "CPA1": False,
        "CPA2": True,
        "NCA": True,
    },
    {
        "permission": "audit_trail:print_pdf",
        "label": "Audit Trail - Print (PDF)",
        "PA": False,
        "CPA1": False,
        "CPA2": True,
        "NCA": True,
    },
    {
        "permission": "user_management:manage",
        "label": "User & Role Allocation (Admin)",
        "PA": False,
        "CPA1": False,
        "CPA2": False,
        "NCA": True,
    },
]


def _coerce_role(role: UserRole | str) -> UserRole:
    if isinstance(role, UserRole):
        return role
    return UserRole(str(role).upper())


def has_permission(user_or_role: User | UserRole | str, permission: str) -> bool:
    """Return True if the user or role holds the given RBAC permission."""
    allowed = RBAC_PERMISSIONS.get(permission)
    if not allowed:
        return False
    role = user_or_role.role if isinstance(user_or_role, User) else _coerce_role(user_or_role)
    return role in allowed


def get_user_permissions(role: UserRole | str) -> list[str]:
    """Return sorted list of RBAC permission identifiers granted to a role."""
    coerced = _coerce_role(role)
    return sorted(perm for perm, roles in RBAC_PERMISSIONS.items() if coerced in roles)


# ---------------------------------------------------------------------------
# JWT Access Tokens & Double-Submit CSRF Cookies
# ---------------------------------------------------------------------------
def create_access_token(user: User, expires_delta: Optional[timedelta] = None) -> str:
    """Issue a signed HS256 JWT for the authenticated user."""
    now = utcnow()
    expire = now + (expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role.value,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and cryptographically validate a JWT access token."""
    try:
        return jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["sub", "exp", "role"]},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def generate_csrf_token() -> str:
    """Generate a cryptographically secure double-submit CSRF token."""
    return secrets.token_urlsafe(32)


def set_auth_cookies(response: Response, access_token: str, csrf_token: str) -> None:
    """Attach HttpOnly JWT cookie and readable SameSite=Lax CSRF cookie."""
    max_age = settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    response.set_cookie(
        key=settings.COOKIE_NAME,
        value=access_token,
        httponly=True,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        path="/",
        max_age=max_age,
    )
    response.set_cookie(
        key=settings.CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        path="/",
        max_age=max_age,
    )


def clear_auth_cookies(response: Response) -> None:
    """Expire authentication and CSRF cookies on logout."""
    response.delete_cookie(key=settings.COOKIE_NAME, path="/")
    response.delete_cookie(key=settings.CSRF_COOKIE_NAME, path="/")


def get_client_ip(request: Request) -> str:
    """Extract client IP safely; only honour X-Forwarded-For when TRUSTED_PROXY is enabled."""
    if settings.TRUSTED_PROXY:
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if forwarded:
            return forwarded[:64]
    if request.client and request.client.host:
        return str(request.client.host)[:64]
    return "unknown"


def _extract_token_and_source(request: Request) -> tuple[Optional[str], Optional[str]]:
    """Return (token, source) where source is 'bearer' or 'cookie'."""
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token, "bearer"
    cookie_token = request.cookies.get(settings.COOKIE_NAME)
    if cookie_token:
        return cookie_token, "cookie"
    return None, None


def verify_csrf(request: Request) -> None:
    """Enforce double-submit CSRF token validation for cookie-authenticated mutations."""
    if request.method.upper() in ("GET", "HEAD", "OPTIONS"):
        return
    cookie_csrf = request.cookies.get(settings.CSRF_COOKIE_NAME, "")
    header_csrf = request.headers.get(settings.CSRF_HEADER_NAME, "")
    if not cookie_csrf or not header_csrf or not hmac.compare_digest(cookie_csrf, header_csrf):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token.",
        )


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """FastAPI dependency returning the authenticated active User (enforcing CSRF on cookie mutations)."""
    token, source = _extract_token_and_source(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Cookie-based mutations require double-submit CSRF verification;
    # Bearer-authenticated API calls are immune to browser CSRF.
    if source == "cookie":
        verify_csrf(request)

    payload = decode_access_token(token)
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed authentication subject.",
        ) from exc

    user = db.get(User, user_id)
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive or no longer exists.",
        )
    return user


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> Optional[User]:
    """Return authenticated User if valid token is present, otherwise None."""
    token, _ = _extract_token_and_source(request)
    if not token:
        return None
    try:
        payload = decode_access_token(token)
        user_id = int(payload["sub"])
    except (HTTPException, KeyError, TypeError, ValueError):
        return None
    user = db.get(User, user_id)
    if not user or not user.is_active:
        return None
    return user


def require_roles(*roles: UserRole | str) -> Callable[..., User]:
    """FastAPI dependency factory enforcing membership in one of the allowed UserRoles."""
    allowed = {_coerce_role(r) for r in roles}

    def _dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied for role '{user.role.value}'.",
            )
        return user

    return _dependency


def require_permission(permission: str) -> Callable[..., User]:
    """FastAPI dependency factory enforcing an exact RBAC permission from RBAC_PERMISSIONS."""
    if permission not in RBAC_PERMISSIONS:
        raise ValueError(f"Unknown RBAC permission: {permission}")

    def _dependency(user: User = Depends(get_current_user)) -> User:
        if not has_permission(user, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{user.role.value}' is not authorized for '{permission}'.",
            )
        return user

    return _dependency


# ---------------------------------------------------------------------------
# Jurisdiction Scope Enforcement (Anti-IDOR)
# ---------------------------------------------------------------------------
def enforce_station_scope(user: User, station: PollingStation) -> None:
    """Ensure a user can only mutate/access records within their assigned jurisdiction."""
    if user.role == UserRole.NCA:
        return
    if user.role == UserRole.CPA2:
        if user.county_id is not None and station.county_id != user.county_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Station is outside your assigned county jurisdiction.",
            )
        return
    if user.role == UserRole.CPA1:
        if user.constituency_id is not None and station.constituency_id != user.constituency_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Station is outside your assigned constituency jurisdiction.",
            )
        return
    if user.role == UserRole.PA:
        if user.station_id is not None and station.id != user.station_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Station is outside your assigned polling station jurisdiction.",
            )
        if user.station_id is None and user.constituency_id is not None:
            if station.constituency_id != user.constituency_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Station is outside your assigned constituency jurisdiction.",
                )


def station_scope_filters(user: User) -> dict[str, int]:
    """Return jurisdiction filter dict for query scoping based on user role."""
    if user.role == UserRole.NCA:
        return {}
    if user.role == UserRole.CPA2 and user.county_id is not None:
        return {"county_id": user.county_id}
    if user.role == UserRole.CPA1 and user.constituency_id is not None:
        return {"constituency_id": user.constituency_id}
    if user.role == UserRole.PA:
        if user.station_id is not None:
            return {"station_id": user.station_id}
        if user.constituency_id is not None:
            return {"constituency_id": user.constituency_id}
    return {}


# ---------------------------------------------------------------------------
# Login Rate Limiter (tracks failed attempts to block brute force)
# ---------------------------------------------------------------------------
class LoginRateLimiter:
    """Thread-safe sliding-window rate limiter for failed authentication attempts."""

    def __init__(self, max_attempts: int, window_seconds: int) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _prune(self, key: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        fresh = [ts for ts in self._failures.get(key, []) if ts >= cutoff]
        if fresh:
            self._failures[key] = fresh
        else:
            self._failures.pop(key, None)
        return fresh

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            attempts = self._prune(key, now)
            if len(attempts) >= self.max_attempts:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many failed login attempts. Please wait before trying again.",
                )

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            attempts = self._prune(key, now)
            attempts.append(now)
            self._failures[key] = attempts

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()


login_rate_limiter = LoginRateLimiter(
    max_attempts=settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
    window_seconds=settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS,
)


# ---------------------------------------------------------------------------
# Hard Electoral Cap Validators (Defense-in-Depth)
# ---------------------------------------------------------------------------
def validate_station_voter_cap(registered_voters: int) -> None:
    if registered_voters < 1 or registered_voters > MAX_VOTERS_PER_STATION:
        raise ValueError(
            f"Station registered_voters ({registered_voters}) must be between 1 and {MAX_VOTERS_PER_STATION}."
        )


def validate_votes_against_station(total_votes: int, station_registered_voters: int) -> None:
    if total_votes < 0:
        raise ValueError("Vote counts cannot be negative.")
    if total_votes > MAX_VOTERS_PER_STATION:
        raise ValueError(
            f"Total votes ({total_votes}) exceeds hard IEBC cap of {MAX_VOTERS_PER_STATION} per station."
        )
    if total_votes > station_registered_voters:
        raise ValueError(
            f"Total votes ({total_votes}) exceeds station registered voters ({station_registered_voters})."
        )


def validate_national_voter_cap(total_national_votes_or_voters: int) -> None:
    if total_national_votes_or_voters > MAX_NATIONAL_REGISTERED_VOTERS:
        raise ValueError(
            f"National count ({total_national_votes_or_voters}) exceeds hard cap of "
            f"{MAX_NATIONAL_REGISTERED_VOTERS:,}."
        )


# ---------------------------------------------------------------------------
# Strict Statutory Form Upload Validation & UUID Storage (Outside static/)
# ---------------------------------------------------------------------------
_FORBIDDEN_EXTENSIONS = {
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".php", ".jsp", ".asp",
    ".aspx", ".js", ".mjs", ".html", ".htm", ".svg", ".xml", ".py", ".rb", ".pl",
}
_ALLOWED_EXT_BY_MIME: dict[str, set[str]] = {
    "image/png": {".png"},
    "image/jpeg": {".jpg", ".jpeg"},
    "image/webp": {".webp"},
    "application/pdf": {".pdf"},
}
_CANONICAL_EXT_BY_MIME: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}
_STORED_FILENAME_RE = re.compile(r"^[a-f0-9]{32}\.(png|jpg|webp|pdf)$")
_POLYGLOT_MARKERS = (b"<script", b"<?php", b"<!doctype html", b"<html")


def _detect_magic_mime(data: bytes) -> Optional[str]:
    """Identify allowed file type strictly by leading magic bytes."""
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def _sanitize_original_filename(raw_name: str) -> str:
    """Validate and clean original upload filename, rejecting traversal & dangerous extensions."""
    if not raw_name or "\x00" in raw_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid filename.")
    if ".." in raw_name or "/" in raw_name or "\\" in raw_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path traversal characters are not permitted in filenames.",
        )
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", raw_name).strip()
    if not cleaned or cleaned.startswith("."):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid filename.")

    lower_parts = [p.lower() for p in Path(cleaned).suffixes]
    for ext in lower_parts:
        if ext in _FORBIDDEN_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Forbidden file extension '{ext}'. Only PNG, JPEG, WEBP, or PDF allowed.",
            )
    return cleaned[:200]


def validate_and_store_upload(
    file_bytes: bytes,
    original_filename: str,
    uploads_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Validate statutory form file (size, filename, magic bytes, polyglot) and save with UUID name."""
    if not file_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
    if len(file_bytes) > settings.MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Uploaded file exceeds maximum allowed size of {settings.MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )

    safe_original = _sanitize_original_filename(original_filename)

    # Reject Windows PE / ELF binaries explicitly
    if file_bytes.startswith((b"MZ", b"\x7fELF", b"#!")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Executable files are strictly prohibited.",
        )

    detected_mime = _detect_magic_mime(file_bytes)
    if detected_mime not in settings.ALLOWED_UPLOAD_MIMES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported or spoofed file content. Allowed formats: PNG, JPEG, WEBP, PDF.",
        )

    # Check extension matches magic-byte type (prevents renamed/polyglot uploads)
    ext = Path(safe_original).suffix.lower()
    if ext not in _ALLOWED_EXT_BY_MIME[detected_mime]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File extension '{ext or 'none'}' does not match detected content type '{detected_mime}'.",
        )

    # Scan leading/trailing chunks for HTML/PHP/script polyglot payloads
    sample = (file_bytes[:4096] + file_bytes[-4096:]).lower()
    for marker in _POLYGLOT_MARKERS:
        if marker in sample:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Potentially malicious polyglot payload detected in uploaded file.",
            )

    canonical_ext = _CANONICAL_EXT_BY_MIME[detected_mime]
    stored_filename = f"{uuid.uuid4().hex}{canonical_ext}"
    base_dir = (uploads_dir or UPLOADS_DIR).resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    target_path = (base_dir / stored_filename).resolve()

    if target_path.parent != base_dir:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsafe upload storage path.")

    sha256_hash = hashlib.sha256(file_bytes).hexdigest()
    target_path.write_bytes(file_bytes)

    return {
        "original_filename": safe_original,
        "stored_filename": stored_filename,
        "mime_type": detected_mime,
        "file_size": len(file_bytes),
        "sha256_hash": sha256_hash,
        "stored_path": target_path,
    }


def resolve_upload_path(stored_filename: str, uploads_dir: Optional[Path] = None) -> Path:
    """Safely resolve a UUID stored upload filename inside UPLOADS_DIR without traversal."""
    if not stored_filename or not _STORED_FILENAME_RE.match(stored_filename):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid stored file reference.")
    base_dir = (uploads_dir or UPLOADS_DIR).resolve()
    target = (base_dir / stored_filename).resolve()
    if target.parent != base_dir:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsafe file path.")
    return target


# ---------------------------------------------------------------------------
# SHA-256 Hash-Chained Immutable Audit Trail
# ---------------------------------------------------------------------------
GENESIS_HASH: str = "0" * 64
_audit_lock = threading.Lock()


def _normalize_timestamp_iso(dt: datetime) -> str:
    """Normalize datetime (naive SQLite or aware UTC) into deterministic canonical ISO-8601."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compute_audit_hash(
    *,
    timestamp: datetime,
    actor_id: Optional[int],
    actor_username: str,
    actor_role: str,
    action: str,
    resource_type: str,
    resource_id: Optional[str],
    station_code: Optional[str],
    ip_address: Optional[str],
    details: Optional[str],
    prev_hash: str,
) -> str:
    """Compute canonical SHA-256 chain hash for an AuditLog row."""
    canonical = json.dumps(
        {
            "timestamp": _normalize_timestamp_iso(timestamp),
            "actor_id": actor_id,
            "actor_username": actor_username,
            "actor_role": actor_role,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "station_code": station_code,
            "ip_address": ip_address,
            "details": details,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def log_audit(
    db: Session,
    *,
    actor: Optional[User] = None,
    actor_username: Optional[str] = None,
    actor_role: Optional[str] = None,
    action: str,
    resource_type: str,
    resource_id: Optional[Any] = None,
    station_code: Optional[str] = None,
    ip_address: Optional[str] = None,
    details: Optional[str | dict[str, Any]] = None,
    commit: bool = False,
) -> AuditLog:
    """Append an immutable, SHA-256 hash-chained entry to audit_logs."""
    resolved_actor_id = actor.id if actor else None
    resolved_username = actor.username if actor else (actor_username or "system")
    resolved_role = actor.role.value if actor else (actor_role or "SYSTEM")
    resolved_resource_id = str(resource_id) if resource_id is not None else None
    if isinstance(details, dict):
        details_str: Optional[str] = json.dumps(details, sort_keys=True, ensure_ascii=True)
    elif details is None:
        details_str = None
    else:
        details_str = str(details)

    with _audit_lock:
        # Commit any pending caller writes and close any stale WAL read snapshot
        # so the SELECT below strictly observes the latest committed chain head.
        db.commit()
        latest = db.execute(
            select(AuditLog.entry_hash).order_by(AuditLog.id.desc()).limit(1)
        ).scalar_one_or_none()
        prev_hash = latest or GENESIS_HASH
        ts = utcnow()
        entry_hash = compute_audit_hash(
            timestamp=ts,
            actor_id=resolved_actor_id,
            actor_username=resolved_username,
            actor_role=resolved_role,
            action=action,
            resource_type=resource_type,
            resource_id=resolved_resource_id,
            station_code=station_code,
            ip_address=ip_address,
            details=details_str,
            prev_hash=prev_hash,
        )
        entry = AuditLog(
            timestamp=ts,
            actor_id=resolved_actor_id,
            actor_username=resolved_username,
            actor_role=resolved_role,
            action=action,
            resource_type=resource_type,
            resource_id=resolved_resource_id,
            station_code=station_code,
            ip_address=ip_address,
            details=details_str,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        db.add(entry)
        # Always commit inside _audit_lock to prevent WAL hash-chain forks across threads
        db.commit()
        db.refresh(entry)
        return entry


def verify_audit_chain(db: Session) -> dict[str, Any]:
    """Cryptographically verify the entire SHA-256 audit log hash chain."""
    entries = db.execute(select(AuditLog).order_by(AuditLog.id.asc())).scalars().all()
    expected_prev = GENESIS_HASH
    for entry in entries:
        if entry.prev_hash != expected_prev:
            return {
                "valid": False,
                "total_entries": len(entries),
                "broken_at_id": entry.id,
                "reason": "prev_hash mismatch",
                "latest_hash": expected_prev,
                "checked_at": _normalize_timestamp_iso(utcnow()),
            }
        recomputed = compute_audit_hash(
            timestamp=entry.timestamp,
            actor_id=entry.actor_id,
            actor_username=entry.actor_username,
            actor_role=entry.actor_role,
            action=entry.action,
            resource_type=entry.resource_type,
            resource_id=entry.resource_id,
            station_code=entry.station_code,
            ip_address=entry.ip_address,
            details=entry.details,
            prev_hash=entry.prev_hash,
        )
        if not hmac.compare_digest(recomputed, entry.entry_hash):
            return {
                "valid": False,
                "total_entries": len(entries),
                "broken_at_id": entry.id,
                "reason": "entry_hash tamper detected",
                "latest_hash": expected_prev,
                "checked_at": _normalize_timestamp_iso(utcnow()),
            }
        expected_prev = entry.entry_hash

    return {
        "valid": True,
        "total_entries": len(entries),
        "broken_at_id": None,
        "reason": None,
        "latest_hash": expected_prev,
        "checked_at": _normalize_timestamp_iso(utcnow()),
    }


def compute_tally_signature(
    *,
    station_code: str,
    seat_type: str,
    c1_votes: int,
    c2_votes: int,
    c3_votes: int,
    rejected_votes: int,
    total_votes_cast: int,
    transmitted_by: int,
    transmitted_at: datetime,
) -> str:
    """Compute a tamper-evident SHA-256 HMAC digital signature for a transmitted tally."""
    payload = json.dumps(
        {
            "station_code": station_code,
            "seat_type": seat_type,
            "c1": c1_votes,
            "c2": c2_votes,
            "c3": c3_votes,
            "rejected": rejected_votes,
            "total": total_votes_cast,
            "transmitted_by": transmitted_by,
            "transmitted_at": _normalize_timestamp_iso(transmitted_at),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), payload, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Default Demo Account Seeder (4 RBAC Roles)
# ---------------------------------------------------------------------------
def seed_default_users(db: Session) -> dict[str, User]:
    """Idempotently seed the 4 default RBAC demo users and bind real jurisdictions if present."""
    # Prefer a Nairobi (047) polling station if imported, else first available station
    from app.models import County

    anchor_station: Optional[PollingStation] = None
    nairobi = db.execute(select(County).where(County.code == "047")).scalar_one_or_none()
    if nairobi:
        anchor_station = db.execute(
            select(PollingStation)
            .where(PollingStation.county_id == nairobi.id)
            .order_by(PollingStation.id.asc())
            .limit(1)
        ).scalar_one_or_none()
    if anchor_station is None:
        anchor_station = db.execute(
            select(PollingStation).order_by(PollingStation.id.asc()).limit(1)
        ).scalar_one_or_none()

    specs = [
        {
            "username": "pa_agent",
            "email": "pa@decision2027.ke",
            "full_name": "Wanjiku Kamau (PA)",
            "password": settings.DEFAULT_PA_PASSWORD,
            "role": UserRole.PA,
            "county_id": anchor_station.county_id if anchor_station else None,
            "constituency_id": anchor_station.constituency_id if anchor_station else None,
            "station_id": anchor_station.id if anchor_station else None,
        },
        {
            "username": "cpa1_agent",
            "email": "cpa1@decision2027.ke",
            "full_name": "Otieno Ochieng (CPA1)",
            "password": settings.DEFAULT_CPA1_PASSWORD,
            "role": UserRole.CPA1,
            "county_id": anchor_station.county_id if anchor_station else None,
            "constituency_id": anchor_station.constituency_id if anchor_station else None,
            "station_id": None,
        },
        {
            "username": "cpa2_agent",
            "email": "cpa2@decision2027.ke",
            "full_name": "Fatuma Hassan (CPA2)",
            "password": settings.DEFAULT_CPA2_PASSWORD,
            "role": UserRole.CPA2,
            "county_id": anchor_station.county_id if anchor_station else None,
            "constituency_id": None,
            "station_id": None,
        },
        {
            "username": "nca_admin",
            "email": "nca@decision2027.ke",
            "full_name": "Dr. Kiprop Mutai (NCA)",
            "password": settings.DEFAULT_NCA_PASSWORD,
            "role": UserRole.NCA,
            "county_id": None,
            "constituency_id": None,
            "station_id": None,
        },
    ]

    result: dict[str, User] = {}
    changed = False
    for spec in specs:
        existing = db.execute(
            select(User).where(User.username == spec["username"])
        ).scalar_one_or_none()
        if existing is None:
            user = User(
                username=spec["username"],
                email=spec["email"],
                full_name=spec["full_name"],
                password_hash=hash_password(spec["password"]),
                role=spec["role"],
                county_id=spec["county_id"],
                constituency_id=spec["constituency_id"],
                station_id=spec["station_id"],
                is_active=True,
            )
            db.add(user)
            db.flush()
            result[spec["username"]] = user
            changed = True
        else:
            # Backfill real jurisdiction IDs once IEBC stations are imported
            if anchor_station is not None:
                if existing.role == UserRole.PA and existing.station_id is None:
                    existing.station_id = anchor_station.id
                    existing.constituency_id = anchor_station.constituency_id
                    existing.county_id = anchor_station.county_id
                    changed = True
                elif existing.role == UserRole.CPA1 and existing.constituency_id is None:
                    existing.constituency_id = anchor_station.constituency_id
                    existing.county_id = anchor_station.county_id
                    changed = True
                elif existing.role == UserRole.CPA2 and existing.county_id is None:
                    existing.county_id = anchor_station.county_id
                    changed = True
            result[spec["username"]] = existing

    if changed:
        db.commit()
    return result
