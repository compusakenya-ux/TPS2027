"""Authentication, RBAC User Management, and Cryptographic Audit Trail Router."""

from __future__ import annotations

import math
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import AuditLog, Constituency, County, PollingStation, User, UserRole
from app.pdf_export import generate_audit_trail_pdf
from app.security import (
    RBAC_MATRIX_TABLE,
    ROLE_DESCRIPTIONS,
    clear_auth_cookies,
    create_access_token,
    generate_csrf_token,
    get_client_ip,
    get_current_user,
    get_optional_user,
    get_user_permissions,
    hash_password,
    log_audit,
    login_rate_limiter,
    require_permission,
    set_auth_cookies,
    verify_audit_chain,
    verify_password,
)

router = APIRouter(tags=["Authentication, RBAC & Audit"])


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------
class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=255, description="Username or email")
    password: str = Field(..., min_length=1, max_length=255)


class UserCreateRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    email: EmailStr
    full_name: str = Field(..., min_length=2, max_length=180)
    password: str = Field(..., min_length=8, max_length=128)
    role: UserRole
    county_id: Optional[int] = None
    constituency_id: Optional[int] = None
    station_id: Optional[int] = None
    is_active: bool = True

    @field_validator("username", "full_name")
    @classmethod
    def _strip_text(cls, v: str) -> str:
        return v.strip()


class UserUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Optional[EmailStr] = None
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=180)
    password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    role: Optional[UserRole] = None
    county_id: Optional[int] = None
    constituency_id: Optional[int] = None
    station_id: Optional[int] = None
    is_active: Optional[bool] = None


def _serialize_user(user: User, db: Session) -> dict[str, Any]:
    county_name: Optional[str] = None
    constituency_name: Optional[str] = None
    station_name: Optional[str] = None
    station_code: Optional[str] = None

    if user.county_id:
        c = db.get(County, user.county_id)
        county_name = c.name if c else None
    if user.constituency_id:
        con = db.get(Constituency, user.constituency_id)
        constituency_name = con.name if con else None
    if user.station_id:
        st = db.get(PollingStation, user.station_id)
        if st:
            station_name = st.name
            station_code = st.station_code

    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role.value,
        "role_description": ROLE_DESCRIPTIONS.get(user.role, user.role.value),
        "county_id": user.county_id,
        "county_name": county_name,
        "constituency_id": user.constituency_id,
        "constituency_name": constituency_name,
        "station_id": user.station_id,
        "station_name": station_name,
        "station_code": station_code,
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "permissions": get_user_permissions(user.role),
    }


def _validate_jurisdiction_ids(
    db: Session,
    *,
    county_id: Optional[int],
    constituency_id: Optional[int],
    station_id: Optional[int],
) -> tuple[Optional[int], Optional[int], Optional[int]]:
    """Verify referenced county/constituency/station IDs exist and are mutually consistent."""
    resolved_county = county_id
    resolved_const = constituency_id
    resolved_station = station_id

    if resolved_station is not None:
        st = db.get(PollingStation, resolved_station)
        if not st:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")
        resolved_const = st.constituency_id
        resolved_county = st.county_id

    if resolved_const is not None:
        con = db.get(Constituency, resolved_const)
        if not con:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Constituency not found.")
        if resolved_county is not None and con.county_id != resolved_county:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Constituency does not belong to the specified county.",
            )
        resolved_county = con.county_id

    if resolved_county is not None:
        c = db.get(County, resolved_county)
        if not c:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="County not found.")

    return resolved_county, resolved_const, resolved_station


# ---------------------------------------------------------------------------
# Authentication Endpoints
# ---------------------------------------------------------------------------
@router.post("/api/auth/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Authenticate via username or email + Argon2id password, issuing HttpOnly JWT + CSRF cookies."""
    client_ip = get_client_ip(request)
    identifier = payload.username.strip().lower()
    rate_key = f"{client_ip}:{identifier}"
    account_key = f"acct:{identifier}"
    login_rate_limiter.check(rate_key)
    login_rate_limiter.check(account_key)

    user = db.execute(
        select(User).where(
            or_(
                func.lower(User.username) == identifier,
                func.lower(User.email) == identifier,
            )
        )
    ).scalar_one_or_none()

    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        login_rate_limiter.record_failure(rate_key)
        login_rate_limiter.record_failure(account_key)
        log_audit(
            db,
            actor=None,
            actor_username=identifier[:80] or "unknown",
            actor_role="ANONYMOUS",
            action="LOGIN_FAILED",
            resource_type="auth",
            ip_address=client_ip,
            details={"identifier": identifier[:80]},
            commit=True,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/email or password.",
        )

    login_rate_limiter.record_success(rate_key)
    login_rate_limiter.record_success(account_key)
    access_token = create_access_token(user)
    csrf_token = generate_csrf_token()
    set_auth_cookies(response, access_token, csrf_token)

    log_audit(
        db,
        actor=user,
        action="LOGIN_SUCCESS",
        resource_type="auth",
        resource_id=user.id,
        ip_address=client_ip,
        details={"role": user.role.value},
        commit=True,
    )

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "csrf_token": csrf_token,
        "user": _serialize_user(user, db),
    }


@router.post("/api/auth/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Sign out the current user and clear HttpOnly JWT and CSRF cookies."""
    user = get_optional_user(request, db)
    clear_auth_cookies(response)
    if user is not None:
        log_audit(
            db,
            actor=user,
            action="LOGOUT",
            resource_type="auth",
            resource_id=user.id,
            ip_address=get_client_ip(request),
            commit=True,
        )
    return {"ok": True, "message": "Signed out successfully."}


@router.get("/api/auth/me")
def get_me(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return authenticated user profile, jurisdiction, permissions, and active CSRF token."""
    csrf_token = request.cookies.get(settings.CSRF_COOKIE_NAME)
    if not csrf_token:
        csrf_token = generate_csrf_token()
        response.set_cookie(
            key=settings.CSRF_COOKIE_NAME,
            value=csrf_token,
            httponly=False,
            samesite="lax",
            secure=settings.COOKIE_SECURE,
            path="/",
            max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        )
    user_data = _serialize_user(current_user, db)
    return {
        **user_data,
        "csrf_token": csrf_token,
        "user": user_data,
    }


@router.get("/api/auth/rbac-matrix")
def get_rbac_matrix() -> dict[str, Any]:
    """Return the official Decision 2027 RBAC permission matrix across PA, CPA1, CPA2, and NCA."""
    return {
        "roles": [
            {"code": role.value, "description": desc}
            for role, desc in ROLE_DESCRIPTIONS.items()
        ],
        "matrix": RBAC_MATRIX_TABLE,
    }


# ---------------------------------------------------------------------------
# User & Role Management (NCA ONLY)
# ---------------------------------------------------------------------------
@router.get("/api/auth/users")
def list_users(
    _admin: User = Depends(require_permission("user_management:manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """List all users and their RBAC role allocations (NCA only)."""
    users = db.execute(select(User).order_by(User.id.asc())).scalars().all()
    return {
        "total": len(users),
        "users": [_serialize_user(u, db) for u in users],
    }


@router.post("/api/auth/users", status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateRequest,
    request: Request,
    admin: User = Depends(require_permission("user_management:manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Create a new user and allocate RBAC designation & jurisdiction (NCA only)."""
    existing = db.execute(
        select(User).where(
            or_(
                func.lower(User.username) == payload.username.lower(),
                func.lower(User.email) == payload.email.lower(),
            )
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A user with that username or email already exists.",
        )

    county_id, constituency_id, station_id = _validate_jurisdiction_ids(
        db,
        county_id=payload.county_id,
        constituency_id=payload.constituency_id,
        station_id=payload.station_id,
    )

    user = User(
        username=payload.username,
        email=str(payload.email).lower(),
        full_name=payload.full_name,
        password_hash=hash_password(payload.password),
        role=payload.role,
        county_id=county_id,
        constituency_id=constituency_id,
        station_id=station_id,
        is_active=payload.is_active,
    )
    db.add(user)
    db.flush()

    log_audit(
        db,
        actor=admin,
        action="USER_CREATED",
        resource_type="user",
        resource_id=user.id,
        ip_address=get_client_ip(request),
        details={
            "username": user.username,
            "role": user.role.value,
            "county_id": county_id,
            "constituency_id": constituency_id,
            "station_id": station_id,
        },
        commit=True,
    )
    db.refresh(user)
    return {"user": _serialize_user(user, db)}


@router.put("/api/auth/users/{user_id}")
def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    request: Request,
    admin: User = Depends(require_permission("user_management:manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Update a user's RBAC designation, jurisdiction, status, or password (NCA only)."""
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    update_fields = payload.model_fields_set
    previous_role = user.role.value

    # Prevent locking out the last active NCA administrator
    if user.role == UserRole.NCA:
        demoting = ("role" in update_fields and payload.role is not None and payload.role != UserRole.NCA)
        deactivating = ("is_active" in update_fields and payload.is_active is False)
        if demoting or deactivating:
            active_ncas = db.execute(
                select(func.count(User.id)).where(
                    User.role == UserRole.NCA,
                    User.is_active.is_(True),
                    User.id != user.id,
                )
            ).scalar_one()
            if active_ncas < 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot demote or deactivate the last active NCA administrator.",
                )

    if "email" in update_fields and payload.email is not None:
        new_email = str(payload.email).lower()
        dup = db.execute(
            select(User).where(func.lower(User.email) == new_email, User.id != user.id)
        ).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email is already in use.")
        user.email = new_email

    if "full_name" in update_fields and payload.full_name is not None:
        user.full_name = payload.full_name.strip()

    if "password" in update_fields and payload.password is not None:
        user.password_hash = hash_password(payload.password)

    if "role" in update_fields and payload.role is not None:
        user.role = payload.role

    if "is_active" in update_fields and payload.is_active is not None:
        user.is_active = payload.is_active

    if any(k in update_fields for k in ("county_id", "constituency_id", "station_id")):
        c_id = payload.county_id if "county_id" in update_fields else user.county_id
        con_id = payload.constituency_id if "constituency_id" in update_fields else user.constituency_id
        st_id = payload.station_id if "station_id" in update_fields else user.station_id
        c_id, con_id, st_id = _validate_jurisdiction_ids(
            db, county_id=c_id, constituency_id=con_id, station_id=st_id
        )
        user.county_id = c_id
        user.constituency_id = con_id
        user.station_id = st_id

    log_audit(
        db,
        actor=admin,
        action="USER_UPDATED",
        resource_type="user",
        resource_id=user.id,
        ip_address=get_client_ip(request),
        details={
            "username": user.username,
            "previous_role": previous_role,
            "new_role": user.role.value,
            "is_active": user.is_active,
            "county_id": user.county_id,
            "constituency_id": user.constituency_id,
            "station_id": user.station_id,
        },
        commit=True,
    )
    db.refresh(user)
    return {"user": _serialize_user(user, db)}


# ---------------------------------------------------------------------------
# Audit Trail Endpoints (CPA2 & NCA ONLY)
# ---------------------------------------------------------------------------
def _build_audit_query(
    *,
    action: Optional[str],
    actor_role: Optional[str],
    actor_username: Optional[str],
    resource_type: Optional[str],
    station_code: Optional[str],
):
    stmt = select(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action == action.strip())
    if actor_role:
        stmt = stmt.where(AuditLog.actor_role == actor_role.strip().upper())
    if actor_username:
        stmt = stmt.where(func.lower(AuditLog.actor_username) == actor_username.strip().lower())
    if resource_type:
        stmt = stmt.where(AuditLog.resource_type == resource_type.strip())
    if station_code:
        stmt = stmt.where(AuditLog.station_code == station_code.strip())
    return stmt


@router.get("/api/audit-logs")
def get_audit_logs(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    action: Optional[str] = Query(default=None),
    actor_role: Optional[str] = Query(default=None),
    actor_username: Optional[str] = Query(default=None),
    resource_type: Optional[str] = Query(default=None),
    station_code: Optional[str] = Query(default=None),
    _user: User = Depends(require_permission("audit_trail:get")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Retrieve paginated, tamper-evident SHA-256 hash-chained audit logs (CPA2 & NCA only)."""
    base_stmt = _build_audit_query(
        action=action,
        actor_role=actor_role,
        actor_username=actor_username,
        resource_type=resource_type,
        station_code=station_code,
    )
    total = db.execute(select(func.count()).select_from(base_stmt.subquery())).scalar_one()
    offset = (page - 1) * limit
    rows = (
        db.execute(base_stmt.order_by(AuditLog.id.desc()).offset(offset).limit(limit))
        .scalars()
        .all()
    )
    chain_status = verify_audit_chain(db)

    return {
        "items": [
            {
                "id": row.id,
                "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                "actor_id": row.actor_id,
                "actor_username": row.actor_username,
                "actor_role": row.actor_role,
                "action": row.action,
                "resource_type": row.resource_type,
                "resource_id": row.resource_id,
                "station_code": row.station_code,
                "ip_address": row.ip_address,
                "details": row.details,
                "prev_hash": row.prev_hash,
                "entry_hash": row.entry_hash,
            }
            for row in rows
        ],
        "total": total,
        "page": page,
        "limit": limit,
        "pages": max(1, math.ceil(total / limit)) if total else 1,
        "chain_verification": chain_status,
    }


@router.get("/api/audit-logs/export.pdf")
def export_audit_logs_pdf(
    request: Request,
    limit: int = Query(default=500, ge=1, le=2000),
    action: Optional[str] = Query(default=None),
    actor_role: Optional[str] = Query(default=None),
    actor_username: Optional[str] = Query(default=None),
    resource_type: Optional[str] = Query(default=None),
    station_code: Optional[str] = Query(default=None),
    current_user: User = Depends(require_permission("audit_trail:print_pdf")),
    db: Session = Depends(get_db),
) -> Response:
    """Export official ReportLab PDF of the cryptographic audit trail (CPA2 & NCA only)."""
    filters = {
        "action": action,
        "actor_role": actor_role,
        "actor_username": actor_username,
        "resource_type": resource_type,
        "station_code": station_code,
    }

    log_audit(
        db,
        actor=current_user,
        action="AUDIT_TRAIL_EXPORT_PDF",
        resource_type="audit_log",
        ip_address=get_client_ip(request),
        details={k: v for k, v in filters.items() if v},
        commit=True,
    )

    stmt = _build_audit_query(
        action=action,
        actor_role=actor_role,
        actor_username=actor_username,
        resource_type=resource_type,
        station_code=station_code,
    )
    entries = db.execute(stmt.order_by(AuditLog.id.desc()).limit(limit)).scalars().all()
    entries_chronological = list(reversed(entries))
    chain_verification = verify_audit_chain(db)

    pdf_bytes = generate_audit_trail_pdf(
        entries=entries_chronological,
        chain_verification=chain_verification,
        generated_by=current_user,
        filters=filters,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="decision2027_audit_trail.pdf"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
