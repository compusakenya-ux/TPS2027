"""Counting / Transmission Mode API Router: vote tallies across 5 seats, transmission & statutory forms."""

from __future__ import annotations

import math
import re
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import FORM_TYPE_BY_SEAT, MAX_VOTERS_PER_STATION, settings
from app.database import get_db
from app.models import (
    Candidate,
    Constituency,
    County,
    FormUpload,
    PollingStation,
    SeatType,
    StationStatus,
    User,
    VoteTally,
    utcnow,
)
from app.security import (
    compute_tally_signature,
    enforce_station_scope,
    get_client_ip,
    get_current_user,
    log_audit,
    require_permission,
    resolve_upload_path,
    station_scope_filters,
    validate_and_store_upload,
    validate_national_voter_cap,
    validate_votes_against_station,
)

router = APIRouter(tags=["Counting, Transmission & Statutory Forms"])


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------
class VoteTallyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_id: int = Field(..., ge=1)
    seat_type: SeatType
    candidate_1_id: Optional[int] = Field(default=None, ge=1)
    candidate_1_votes: int = Field(..., ge=0, le=MAX_VOTERS_PER_STATION)
    candidate_2_id: Optional[int] = Field(default=None, ge=1)
    candidate_2_votes: int = Field(..., ge=0, le=MAX_VOTERS_PER_STATION)
    candidate_3_id: Optional[int] = Field(default=None, ge=1)
    candidate_3_votes: int = Field(..., ge=0, le=MAX_VOTERS_PER_STATION)
    rejected_votes: int = Field(default=0, ge=0, le=MAX_VOTERS_PER_STATION)
    form_type: Optional[str] = Field(default=None, max_length=32)


class VoteTallyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_1_votes: Optional[int] = Field(default=None, ge=0, le=MAX_VOTERS_PER_STATION)
    candidate_2_votes: Optional[int] = Field(default=None, ge=0, le=MAX_VOTERS_PER_STATION)
    candidate_3_votes: Optional[int] = Field(default=None, ge=0, le=MAX_VOTERS_PER_STATION)
    rejected_votes: Optional[int] = Field(default=None, ge=0, le=MAX_VOTERS_PER_STATION)
    form_type: Optional[str] = Field(default=None, max_length=32)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def resolve_candidates_for_station_seat(
    db: Session, station: PollingStation, seat_type: SeatType
) -> list[Candidate]:
    """Return the ordered 3 candidates for the given station and elective seat."""
    q = select(Candidate).where(Candidate.seat_type == seat_type)
    if seat_type == SeatType.PRESIDENTIAL:
        q = q.where(Candidate.county_id.is_(None), Candidate.constituency_id.is_(None))
    elif seat_type in (SeatType.GOVERNOR, SeatType.WOMEN_REP, SeatType.SENATOR):
        q = q.where(Candidate.county_id == station.county_id)
    elif seat_type == SeatType.MP:
        q = q.where(Candidate.constituency_id == station.constituency_id)

    return list(
        db.execute(
            q.order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc()).limit(3)
        ).scalars().all()
    )


def _validate_candidate_slot(
    db: Session,
    candidate_id: Optional[int],
    seat_type: SeatType,
    station: PollingStation,
    fallback: Optional[Candidate],
) -> Optional[int]:
    if candidate_id is None:
        return fallback.id if fallback else None
    cand = db.get(Candidate, candidate_id)
    if cand is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Candidate {candidate_id} not found.",
        )
    if cand.seat_type != seat_type:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Candidate {candidate_id} does not belong to seat '{seat_type.value}'.",
        )
    if seat_type in (SeatType.GOVERNOR, SeatType.WOMEN_REP, SeatType.SENATOR):
        if cand.county_id is not None and cand.county_id != station.county_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Candidate {candidate_id} does not belong to this station's county.",
            )
    elif seat_type == SeatType.MP:
        if cand.constituency_id is not None and cand.constituency_id != station.constituency_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Candidate {candidate_id} does not belong to this station's constituency.",
            )
    return cand.id


def _serialize_tally(
    tally: VoteTally,
    station: PollingStation,
    *,
    county_name: Optional[str] = None,
    constituency_name: Optional[str] = None,
    candidate_map: Optional[dict[int, Candidate]] = None,
) -> dict[str, Any]:
    cmap = candidate_map or {}
    c1 = cmap.get(tally.candidate_1_id) if tally.candidate_1_id else None
    c2 = cmap.get(tally.candidate_2_id) if tally.candidate_2_id else None
    c3 = cmap.get(tally.candidate_3_id) if tally.candidate_3_id else None
    valid_votes = tally.candidate_1_votes + tally.candidate_2_votes + tally.candidate_3_votes
    return {
        "id": tally.id,
        "station_id": tally.station_id,
        "station_code": station.station_code,
        "station_name": station.name,
        "county_id": station.county_id,
        "county_name": county_name,
        "constituency_id": station.constituency_id,
        "constituency_name": constituency_name,
        "station_registered_voters": station.registered_voters,
        "seat_type": tally.seat_type.value,
        "form_type": tally.form_type,
        "candidate_1_id": tally.candidate_1_id,
        "candidate_1_name": c1.name if c1 else None,
        "candidate_1_party": c1.party if c1 else None,
        "candidate_1_votes": tally.candidate_1_votes,
        "candidate_2_id": tally.candidate_2_id,
        "candidate_2_name": c2.name if c2 else None,
        "candidate_2_party": c2.party if c2 else None,
        "candidate_2_votes": tally.candidate_2_votes,
        "candidate_3_id": tally.candidate_3_id,
        "candidate_3_name": c3.name if c3 else None,
        "candidate_3_party": c3.party if c3 else None,
        "candidate_3_votes": tally.candidate_3_votes,
        "rejected_votes": tally.rejected_votes,
        "valid_votes": valid_votes,
        "total_votes_cast": tally.total_votes_cast,
        "is_transmitted": tally.is_transmitted,
        "transmitted_at": tally.transmitted_at.isoformat() if tally.transmitted_at else None,
        "transmitted_by": tally.transmitted_by,
        "digital_signature": tally.digital_signature,
        "submitted_by": tally.submitted_by,
        "created_at": tally.created_at.isoformat() if tally.created_at else None,
        "updated_at": tally.updated_at.isoformat() if tally.updated_at else None,
    }


def _load_candidates_map(db: Session, tallies: list[VoteTally]) -> dict[int, Candidate]:
    cids: set[int] = set()
    for t in tallies:
        if t.candidate_1_id:
            cids.add(t.candidate_1_id)
        if t.candidate_2_id:
            cids.add(t.candidate_2_id)
        if t.candidate_3_id:
            cids.add(t.candidate_3_id)
    if not cids:
        return {}
    rows = db.execute(select(Candidate).where(Candidate.id.in_(cids))).scalars().all()
    return {c.id: c for c in rows}


def _recompute_station_tally_status(db: Session, station: PollingStation) -> None:
    has_tx = db.execute(
        select(VoteTally.id)
        .where(VoteTally.station_id == station.id, VoteTally.is_transmitted.is_(True))
        .limit(1)
    ).scalar_one_or_none()
    if has_tx is not None:
        station.status = StationStatus.VERIFIED
        return
    has_any_tally = db.execute(
        select(VoteTally.id).where(VoteTally.station_id == station.id).limit(1)
    ).scalar_one_or_none()
    has_any_form = db.execute(
        select(FormUpload.id)
        .where(FormUpload.station_id == station.id, FormUpload.is_deleted.is_(False))
        .limit(1)
    ).scalar_one_or_none()
    if has_any_tally is not None or has_any_form is not None:
        station.status = StationStatus.UPLOADED
    else:
        station.status = StationStatus.PENDING


# ---------------------------------------------------------------------------
# Vote Tally Endpoints
# ---------------------------------------------------------------------------
@router.post("/api/counting/tallies", status_code=status.HTTP_201_CREATED)
def create_vote_tally(
    payload: VoteTallyCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("votes_count:post")),
) -> dict[str, Any]:
    """PA, CPA1 ONLY: Record station vote counts (saved untransmitted until /transmit)."""
    station = db.get(PollingStation, payload.station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    enforce_station_scope(current_user, station)

    existing = db.execute(
        select(VoteTally.id).where(
            VoteTally.station_id == station.id,
            VoteTally.seat_type == payload.seat_type,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"A tally for seat '{payload.seat_type.value}' already exists at station "
                f"{station.station_code}. Use PUT /api/counting/tallies/{existing} to update."
            ),
        )

    total_votes_cast = (
        payload.candidate_1_votes
        + payload.candidate_2_votes
        + payload.candidate_3_votes
        + payload.rejected_votes
    )
    try:
        validate_votes_against_station(total_votes_cast, station.registered_voters)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    national_seat_total = int(
        db.execute(
            select(func.coalesce(func.sum(VoteTally.total_votes_cast), 0)).where(
                VoteTally.seat_type == payload.seat_type
            )
        ).scalar_one()
    )
    try:
        validate_national_voter_cap(national_seat_total + total_votes_cast)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    defaults = resolve_candidates_for_station_seat(db, station, payload.seat_type)
    c1_id = _validate_candidate_slot(
        db, payload.candidate_1_id, payload.seat_type, station, defaults[0] if len(defaults) > 0 else None
    )
    c2_id = _validate_candidate_slot(
        db, payload.candidate_2_id, payload.seat_type, station, defaults[1] if len(defaults) > 1 else None
    )
    c3_id = _validate_candidate_slot(
        db, payload.candidate_3_id, payload.seat_type, station, defaults[2] if len(defaults) > 2 else None
    )
    resolved_ids = [cid for cid in (c1_id, c2_id, c3_id) if cid is not None]
    if len(resolved_ids) != len(set(resolved_ids)):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Candidate slots must reference distinct candidates for this race.",
        )
    if defaults:
        allowed_ids = {d.id for d in defaults}
        if any(cid not in allowed_ids for cid in resolved_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="One or more candidate IDs do not match this race's official ballot candidates.",
            )

    now = utcnow()
    form_type = (payload.form_type or FORM_TYPE_BY_SEAT[payload.seat_type.value]).strip()[:32]
    tally = VoteTally(
        station_id=station.id,
        seat_type=payload.seat_type,
        candidate_1_id=c1_id,
        candidate_1_votes=payload.candidate_1_votes,
        candidate_2_id=c2_id,
        candidate_2_votes=payload.candidate_2_votes,
        candidate_3_id=c3_id,
        candidate_3_votes=payload.candidate_3_votes,
        rejected_votes=payload.rejected_votes,
        total_votes_cast=total_votes_cast,
        is_transmitted=False,
        form_type=form_type,
        submitted_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(tally)

    if station.status == StationStatus.PENDING:
        station.status = StationStatus.UPLOADED

    db.flush()

    log_audit(
        db,
        actor=current_user,
        action="VOTE_TALLY_CREATE",
        resource_type="vote_tally",
        resource_id=tally.id,
        station_code=station.station_code,
        ip_address=get_client_ip(request),
        details={
            "station_id": station.id,
            "seat_type": tally.seat_type.value,
            "c1_votes": tally.candidate_1_votes,
            "c2_votes": tally.candidate_2_votes,
            "c3_votes": tally.candidate_3_votes,
            "rejected_votes": tally.rejected_votes,
            "total_votes_cast": tally.total_votes_cast,
            "is_transmitted": False,
        },
    )
    db.commit()
    db.refresh(tally)

    county = db.get(County, station.county_id)
    constituency = db.get(Constituency, station.constituency_id)
    cmap = _load_candidates_map(db, [tally])
    return _serialize_tally(
        tally,
        station,
        county_name=county.name if county else None,
        constituency_name=constituency.name if constituency else None,
        candidate_map=cmap,
    )


@router.get("/api/counting/tallies")
def list_vote_tallies(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    seat_type: Optional[SeatType] = Query(default=None),
    county_id: Optional[int] = Query(default=None, ge=1),
    constituency_id: Optional[int] = Query(default=None, ge=1),
    station_id: Optional[int] = Query(default=None, ge=1),
    is_transmitted: Optional[bool] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("votes_count:get")),
) -> dict[str, Any]:
    """PA, CPA1, CPA2, NCA: List vote tallies scoped to user jurisdiction."""
    scope = station_scope_filters(current_user)

    base = (
        select(VoteTally, PollingStation, County.name, Constituency.name)
        .join(PollingStation, VoteTally.station_id == PollingStation.id)
        .join(County, PollingStation.county_id == County.id)
        .join(Constituency, PollingStation.constituency_id == Constituency.id)
    )
    count_q = (
        select(func.count(VoteTally.id))
        .join(PollingStation, VoteTally.station_id == PollingStation.id)
    )

    conditions = []
    if "station_id" in scope:
        conditions.append(PollingStation.id == scope["station_id"])
    if "constituency_id" in scope:
        conditions.append(PollingStation.constituency_id == scope["constituency_id"])
    if "county_id" in scope:
        conditions.append(PollingStation.county_id == scope["county_id"])

    if seat_type is not None:
        conditions.append(VoteTally.seat_type == seat_type)
    if county_id is not None:
        conditions.append(PollingStation.county_id == county_id)
    if constituency_id is not None:
        conditions.append(PollingStation.constituency_id == constituency_id)
    if station_id is not None:
        conditions.append(VoteTally.station_id == station_id)
    if is_transmitted is not None:
        conditions.append(VoteTally.is_transmitted.is_(is_transmitted))

    for cond in conditions:
        base = base.where(cond)
        count_q = count_q.where(cond)

    total = int(db.execute(count_q).scalar_one())
    pages = max(1, math.ceil(total / limit)) if total else 1
    offset = (page - 1) * limit

    rows = db.execute(
        base.order_by(VoteTally.updated_at.desc(), VoteTally.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()

    tallies = [r[0] for r in rows]
    cmap = _load_candidates_map(db, tallies)
    items = [
        _serialize_tally(
            t,
            st,
            county_name=c_name,
            constituency_name=con_name,
            candidate_map=cmap,
        )
        for t, st, c_name, con_name in rows
    ]

    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "pages": pages,
    }


@router.put("/api/counting/tallies/{tally_id}")
def update_vote_tally(
    tally_id: int,
    payload: VoteTallyUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("votes_count:put")),
) -> dict[str, Any]:
    """PA, CPA1 ONLY: Update a vote tally while enforcing station <=700 and national <=27M caps."""
    tally = db.get(VoteTally, tally_id)
    if tally is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote tally not found.")

    station = db.get(PollingStation, tally.station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    enforce_station_scope(current_user, station)

    if tally.is_transmitted:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Transmitted tallies are cryptographically sealed and cannot be modified. "
                "An NCA administrator must delete the tally before a corrected submission can be filed."
            ),
        )

    c1 = payload.candidate_1_votes if payload.candidate_1_votes is not None else tally.candidate_1_votes
    c2 = payload.candidate_2_votes if payload.candidate_2_votes is not None else tally.candidate_2_votes
    c3 = payload.candidate_3_votes if payload.candidate_3_votes is not None else tally.candidate_3_votes
    rej = payload.rejected_votes if payload.rejected_votes is not None else tally.rejected_votes
    new_total = c1 + c2 + c3 + rej

    try:
        validate_votes_against_station(new_total, station.registered_voters)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    other_national_total = int(
        db.execute(
            select(func.coalesce(func.sum(VoteTally.total_votes_cast), 0)).where(
                VoteTally.seat_type == tally.seat_type,
                VoteTally.id != tally.id,
            )
        ).scalar_one()
    )
    try:
        validate_national_voter_cap(other_national_total + new_total)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    before_snapshot = {
        "c1_votes": tally.candidate_1_votes,
        "c2_votes": tally.candidate_2_votes,
        "c3_votes": tally.candidate_3_votes,
        "rejected_votes": tally.rejected_votes,
        "total_votes_cast": tally.total_votes_cast,
    }

    tally.candidate_1_votes = c1
    tally.candidate_2_votes = c2
    tally.candidate_3_votes = c3
    tally.rejected_votes = rej
    tally.total_votes_cast = new_total
    if payload.form_type is not None:
        tally.form_type = payload.form_type.strip()[:32]
    tally.updated_at = utcnow()

    db.flush()

    log_audit(
        db,
        actor=current_user,
        action="VOTE_TALLY_UPDATE",
        resource_type="vote_tally",
        resource_id=tally.id,
        station_code=station.station_code,
        ip_address=get_client_ip(request),
        details={
            "seat_type": tally.seat_type.value,
            "before": before_snapshot,
            "after": {
                "c1_votes": tally.candidate_1_votes,
                "c2_votes": tally.candidate_2_votes,
                "c3_votes": tally.candidate_3_votes,
                "rejected_votes": tally.rejected_votes,
                "total_votes_cast": tally.total_votes_cast,
            },
        },
    )
    db.commit()
    db.refresh(tally)

    county = db.get(County, station.county_id)
    constituency = db.get(Constituency, station.constituency_id)
    cmap = _load_candidates_map(db, [tally])
    return _serialize_tally(
        tally,
        station,
        county_name=county.name if county else None,
        constituency_name=constituency.name if constituency else None,
        candidate_map=cmap,
    )


@router.delete("/api/counting/tallies/{tally_id}")
def delete_vote_tally(
    tally_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("votes_count:delete")),
) -> dict[str, Any]:
    """NCA ONLY: Permanently delete a vote tally and audit the action."""
    tally = db.get(VoteTally, tally_id)
    if tally is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote tally not found.")

    station = db.get(PollingStation, tally.station_id)
    station_code = station.station_code if station else None
    snapshot = {
        "station_id": tally.station_id,
        "seat_type": tally.seat_type.value,
        "total_votes_cast": tally.total_votes_cast,
        "is_transmitted": tally.is_transmitted,
    }

    # Unlink any FormUpload referencing this tally so foreign keys remain clean
    linked_uploads = db.execute(
        select(FormUpload).where(FormUpload.tally_id == tally.id)
    ).scalars().all()
    for up in linked_uploads:
        up.tally_id = None

    db.delete(tally)
    db.flush()

    if station is not None:
        _recompute_station_tally_status(db, station)

    log_audit(
        db,
        actor=current_user,
        action="VOTE_TALLY_DELETE",
        resource_type="vote_tally",
        resource_id=tally_id,
        station_code=station_code,
        ip_address=get_client_ip(request),
        details=snapshot,
    )
    db.commit()
    return {"deleted": True, "id": tally_id}


@router.post("/api/counting/tallies/{tally_id}/transmit")
def transmit_vote_tally(
    tally_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("votes_count:transmit")),
) -> dict[str, Any]:
    """PA, CPA1 ONLY: Cryptographically sign and transmit a tally to live Total Votes Counted."""
    tally = db.get(VoteTally, tally_id)
    if tally is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote tally not found.")

    station = db.get(PollingStation, tally.station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    enforce_station_scope(current_user, station)

    if tally.is_transmitted:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Vote tally has already been cryptographically transmitted.",
        )

    try:
        validate_votes_against_station(tally.total_votes_cast, station.registered_voters)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    other_tx_total = int(
        db.execute(
            select(func.coalesce(func.sum(VoteTally.total_votes_cast), 0)).where(
                VoteTally.seat_type == tally.seat_type,
                VoteTally.is_transmitted.is_(True),
                VoteTally.id != tally.id,
            )
        ).scalar_one()
    )
    try:
        validate_national_voter_cap(other_tx_total + tally.total_votes_cast)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    now = utcnow()
    signature = compute_tally_signature(
        station_code=station.station_code,
        seat_type=tally.seat_type.value,
        c1_votes=tally.candidate_1_votes,
        c2_votes=tally.candidate_2_votes,
        c3_votes=tally.candidate_3_votes,
        rejected_votes=tally.rejected_votes,
        total_votes_cast=tally.total_votes_cast,
        transmitted_by=current_user.id,
        transmitted_at=now,
    )

    tally.is_transmitted = True
    tally.transmitted_at = now
    tally.transmitted_by = current_user.id
    tally.digital_signature = signature
    tally.updated_at = now

    station.status = StationStatus.VERIFIED
    db.flush()

    log_audit(
        db,
        actor=current_user,
        action="VOTE_TALLY_TRANSMIT",
        resource_type="vote_tally",
        resource_id=tally.id,
        station_code=station.station_code,
        ip_address=get_client_ip(request),
        details={
            "seat_type": tally.seat_type.value,
            "form_type": tally.form_type,
            "total_votes_cast": tally.total_votes_cast,
            "digital_signature": signature,
        },
    )
    db.commit()
    db.refresh(tally)

    county = db.get(County, station.county_id)
    constituency = db.get(Constituency, station.constituency_id)
    cmap = _load_candidates_map(db, [tally])
    return _serialize_tally(
        tally,
        station,
        county_name=county.name if county else None,
        constituency_name=constituency.name if constituency else None,
        candidate_map=cmap,
    )


# ---------------------------------------------------------------------------
# Statutory Form Image Upload / Delete / Download Endpoints
# ---------------------------------------------------------------------------
def _serialize_form_upload(upload: FormUpload) -> dict[str, Any]:
    return {
        "id": upload.id,
        "station_id": upload.station_id,
        "seat_type": upload.seat_type.value,
        "form_type": FORM_TYPE_BY_SEAT.get(upload.seat_type.value, "Form 34A"),
        "tally_id": upload.tally_id,
        "original_filename": upload.original_filename,
        "mime_type": upload.mime_type,
        "file_size": upload.file_size,
        "sha256_hash": upload.sha256_hash,
        "uploaded_by": upload.uploaded_by,
        "created_at": upload.created_at.isoformat() if upload.created_at else None,
        "url": f"/api/forms/{upload.id}",
    }


@router.post("/api/forms/upload", status_code=status.HTTP_201_CREATED)
async def upload_statutory_form(
    request: Request,
    file: UploadFile = File(...),
    station_id: int = Form(..., ge=1),
    seat_type: SeatType = Form(default=SeatType.PRESIDENTIAL),
    tally_id: Optional[int] = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("form_image:upload")),
) -> dict[str, Any]:
    """PA, CPA1 ONLY: Validate (magic bytes, size <=5MB, anti-polyglot) & store statutory form."""
    station = db.get(PollingStation, station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    enforce_station_scope(current_user, station)

    if tally_id is not None:
        tally = db.get(VoteTally, tally_id)
        if tally is None or tally.station_id != station.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Referenced vote tally does not exist for this station.",
            )
        if tally.seat_type != seat_type:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Form seat_type '{seat_type.value}' does not match referenced tally seat_type "
                    f"'{tally.seat_type.value}'."
                ),
            )

    file_bytes = await file.read(settings.MAX_UPLOAD_BYTES + 1)
    stored = validate_and_store_upload(file_bytes, file.filename or "")

    upload = FormUpload(
        station_id=station.id,
        seat_type=seat_type,
        tally_id=tally_id,
        original_filename=stored["original_filename"],
        stored_filename=stored["stored_filename"],
        mime_type=stored["mime_type"],
        file_size=stored["file_size"],
        sha256_hash=stored["sha256_hash"],
        uploaded_by=current_user.id,
        created_at=utcnow(),
        is_deleted=False,
    )
    db.add(upload)

    if station.status == StationStatus.PENDING:
        station.status = StationStatus.UPLOADED

    db.flush()

    log_audit(
        db,
        actor=current_user,
        action="FORM_IMAGE_UPLOAD",
        resource_type="form_upload",
        resource_id=upload.id,
        station_code=station.station_code,
        ip_address=get_client_ip(request),
        details={
            "station_id": station.id,
            "seat_type": seat_type.value,
            "tally_id": tally_id,
            "original_filename": upload.original_filename,
            "mime_type": upload.mime_type,
            "file_size": upload.file_size,
            "sha256_hash": upload.sha256_hash,
        },
    )
    db.commit()
    db.refresh(upload)
    return _serialize_form_upload(upload)


@router.delete("/api/forms/{upload_id}")
def delete_statutory_form(
    upload_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("form_image:delete")),
) -> dict[str, Any]:
    """PA, CPA1 ONLY: Soft-delete statutory form record and remove file from disk securely."""
    upload = db.get(FormUpload, upload_id)
    if upload is None or upload.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Uploaded form not found.")

    station = db.get(PollingStation, upload.station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    enforce_station_scope(current_user, station)

    upload.is_deleted = True
    try:
        path = resolve_upload_path(upload.stored_filename)
        if path.exists():
            path.unlink()
    except HTTPException:
        pass

    db.flush()
    _recompute_station_tally_status(db, station)

    log_audit(
        db,
        actor=current_user,
        action="FORM_IMAGE_DELETE",
        resource_type="form_upload",
        resource_id=upload.id,
        station_code=station.station_code,
        ip_address=get_client_ip(request),
        details={
            "station_id": station.id,
            "seat_type": upload.seat_type.value,
            "original_filename": upload.original_filename,
            "sha256_hash": upload.sha256_hash,
        },
    )
    db.commit()
    return {"deleted": True, "id": upload_id}


@router.get("/api/forms/{upload_id}")
def get_statutory_form(
    upload_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    """PA, CPA1, CPA2, NCA: Securely serve an uploaded statutory form image/PDF."""
    upload = db.get(FormUpload, upload_id)
    if upload is None or upload.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Uploaded form not found.")

    station = db.get(PollingStation, upload.station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    enforce_station_scope(current_user, station)

    path = resolve_upload_path(upload.stored_filename)
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored file not found on disk.")

    safe_disp_name = re.sub(r'[^A-Za-z0-9._-]', "_", upload.original_filename)[:180] or "form"
    return FileResponse(
        path=str(path),
        media_type=upload.mime_type,
        headers={
            "Content-Disposition": f'inline; filename="{safe_disp_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=300",
        },
    )
