"""Voting Mode API Router: hourly voting records, biometric vs manual tracking, and summary stats."""

from __future__ import annotations

import math
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import MAX_NATIONAL_REGISTERED_VOTERS, MAX_VOTERS_PER_STATION
from app.database import get_db
from app.models import (
    Constituency,
    County,
    PollingStation,
    User,
    VotingRecord,
    VotingStationStatus,
    utcnow,
)
from app.security import (
    enforce_station_scope,
    get_client_ip,
    log_audit,
    require_permission,
    station_scope_filters,
    validate_national_voter_cap,
    validate_votes_against_station,
)

router = APIRouter(prefix="/api/voting", tags=["Voting Mode"])


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------
class VotingRecordCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_id: int = Field(..., ge=1)
    hour_slot: int = Field(..., ge=6, le=17, description="Polling hour slot (06:00 to 17:00 EAT)")
    biometric_identified: int = Field(..., ge=0, le=MAX_VOTERS_PER_STATION)
    manual_identified: int = Field(..., ge=0, le=MAX_VOTERS_PER_STATION)
    station_status: VotingStationStatus = Field(default=VotingStationStatus.OPEN)


class VotingRecordUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hour_slot: Optional[int] = Field(default=None, ge=6, le=17)
    biometric_identified: Optional[int] = Field(default=None, ge=0, le=MAX_VOTERS_PER_STATION)
    manual_identified: Optional[int] = Field(default=None, ge=0, le=MAX_VOTERS_PER_STATION)
    station_status: Optional[VotingStationStatus] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _serialize_voting_record(
    record: VotingRecord,
    station: PollingStation,
    *,
    county_name: Optional[str] = None,
    constituency_name: Optional[str] = None,
    station_cumulative: Optional[int] = None,
) -> dict[str, Any]:
    return {
        "id": record.id,
        "station_id": record.station_id,
        "station_code": station.station_code,
        "station_name": station.name,
        "county_id": station.county_id,
        "county_name": county_name,
        "constituency_id": station.constituency_id,
        "constituency_name": constituency_name,
        "hour_slot": record.hour_slot,
        "hour_label": f"{record.hour_slot:02d}:00",
        "biometric_identified": record.biometric_identified,
        "manual_identified": record.manual_identified,
        "total_voted": record.total_voted,
        "station_status": record.station_status.value,
        "station_registered_voters": station.registered_voters,
        "station_cumulative_voted": station_cumulative,
        "submitted_by": record.submitted_by,
        "updated_by": record.updated_by,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


def _recompute_station_voting_state(db: Session, station: PollingStation) -> None:
    """Sync station.is_open / opened_at / closed_at from its voting_records."""
    latest = db.execute(
        select(VotingRecord)
        .where(VotingRecord.station_id == station.id)
        .order_by(VotingRecord.hour_slot.desc(), VotingRecord.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if latest is None:
        station.is_open = False
        station.opened_at = None
        station.closed_at = None
        return

    now = utcnow()
    if station.opened_at is None:
        station.opened_at = latest.created_at or now
    if latest.station_status == VotingStationStatus.CLOSED:
        station.is_open = False
        station.closed_at = latest.updated_at or now
    else:
        station.is_open = True
        station.closed_at = None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.post("/records", status_code=status.HTTP_201_CREATED)
def create_voting_record(
    payload: VotingRecordCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("voting_record:post")),
) -> dict[str, Any]:
    """PA ONLY: Submit an hourly voting record with biometric/manual counts and strict caps."""
    station = db.get(PollingStation, payload.station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    enforce_station_scope(current_user, station)

    existing_slot = db.execute(
        select(VotingRecord.id).where(
            VotingRecord.station_id == station.id,
            VotingRecord.hour_slot == payload.hour_slot,
        )
    ).scalar_one_or_none()
    if existing_slot is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Voting record already exists for station {station.station_code} "
                f"at {payload.hour_slot:02d}:00. Use PUT /api/voting/records/{existing_slot} to update."
            ),
        )

    total_voted = payload.biometric_identified + payload.manual_identified
    try:
        validate_votes_against_station(total_voted, station.registered_voters)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    existing_station_total = int(
        db.execute(
            select(func.coalesce(func.sum(VotingRecord.total_voted), 0)).where(
                VotingRecord.station_id == station.id
            )
        ).scalar_one()
    )
    cumulative_station_total = existing_station_total + total_voted
    try:
        validate_votes_against_station(cumulative_station_total, station.registered_voters)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    existing_national_total = int(
        db.execute(select(func.coalesce(func.sum(VotingRecord.total_voted), 0))).scalar_one()
    )
    try:
        validate_national_voter_cap(existing_national_total + total_voted)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    now = utcnow()
    record = VotingRecord(
        station_id=station.id,
        hour_slot=payload.hour_slot,
        biometric_identified=payload.biometric_identified,
        manual_identified=payload.manual_identified,
        total_voted=total_voted,
        station_status=payload.station_status,
        submitted_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(record)

    if payload.station_status == VotingStationStatus.OPEN:
        station.is_open = True
        if station.opened_at is None:
            station.opened_at = now
        station.closed_at = None
    else:
        station.is_open = False
        if station.opened_at is None:
            station.opened_at = now
        station.closed_at = now

    db.flush()

    log_audit(
        db,
        actor=current_user,
        action="VOTING_RECORD_CREATE",
        resource_type="voting_record",
        resource_id=record.id,
        station_code=station.station_code,
        ip_address=get_client_ip(request),
        details={
            "station_id": station.id,
            "hour_slot": record.hour_slot,
            "biometric_identified": record.biometric_identified,
            "manual_identified": record.manual_identified,
            "total_voted": record.total_voted,
            "station_cumulative_voted": cumulative_station_total,
            "station_status": record.station_status.value,
        },
    )
    db.commit()
    db.refresh(record)

    county = db.get(County, station.county_id)
    constituency = db.get(Constituency, station.constituency_id)
    return _serialize_voting_record(
        record,
        station,
        county_name=county.name if county else None,
        constituency_name=constituency.name if constituency else None,
        station_cumulative=cumulative_station_total,
    )


@router.get("/records")
def list_voting_records(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    county_id: Optional[int] = Query(default=None, ge=1),
    constituency_id: Optional[int] = Query(default=None, ge=1),
    station_id: Optional[int] = Query(default=None, ge=1),
    hour_slot: Optional[int] = Query(default=None, ge=6, le=17),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("voting_record:get")),
) -> dict[str, Any]:
    """PA, CPA1, CPA2, NCA: List voting records scoped to user jurisdiction."""
    scope = station_scope_filters(current_user)

    base = (
        select(VotingRecord, PollingStation, County.name, Constituency.name)
        .join(PollingStation, VotingRecord.station_id == PollingStation.id)
        .join(County, PollingStation.county_id == County.id)
        .join(Constituency, PollingStation.constituency_id == Constituency.id)
    )
    count_q = (
        select(func.count(VotingRecord.id))
        .join(PollingStation, VotingRecord.station_id == PollingStation.id)
    )

    conditions = []
    if "station_id" in scope:
        conditions.append(PollingStation.id == scope["station_id"])
    if "constituency_id" in scope:
        conditions.append(PollingStation.constituency_id == scope["constituency_id"])
    if "county_id" in scope:
        conditions.append(PollingStation.county_id == scope["county_id"])

    if county_id is not None:
        conditions.append(PollingStation.county_id == county_id)
    if constituency_id is not None:
        conditions.append(PollingStation.constituency_id == constituency_id)
    if station_id is not None:
        conditions.append(VotingRecord.station_id == station_id)
    if hour_slot is not None:
        conditions.append(VotingRecord.hour_slot == hour_slot)

    for cond in conditions:
        base = base.where(cond)
        count_q = count_q.where(cond)

    total = int(db.execute(count_q).scalar_one())
    pages = max(1, math.ceil(total / limit)) if total else 1
    offset = (page - 1) * limit

    rows = db.execute(
        base.order_by(VotingRecord.updated_at.desc(), VotingRecord.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()

    station_ids = {st.id for _, st, _, _ in rows}
    cumulative_map: dict[int, int] = {}
    if station_ids:
        cum_rows = db.execute(
            select(VotingRecord.station_id, func.coalesce(func.sum(VotingRecord.total_voted), 0))
            .where(VotingRecord.station_id.in_(station_ids))
            .group_by(VotingRecord.station_id)
        ).all()
        cumulative_map = {sid: int(tot) for sid, tot in cum_rows}

    items = [
        _serialize_voting_record(
            rec,
            st,
            county_name=c_name,
            constituency_name=con_name,
            station_cumulative=cumulative_map.get(st.id, rec.total_voted),
        )
        for rec, st, c_name, con_name in rows
    ]

    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "pages": pages,
    }


@router.put("/records/{record_id}")
def update_voting_record(
    record_id: int,
    payload: VotingRecordUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("voting_record:put")),
) -> dict[str, Any]:
    """PA, CPA1 ONLY: Update an existing voting record with jurisdiction & cap enforcement."""
    record = db.get(VotingRecord, record_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Voting record not found.")

    station = db.get(PollingStation, record.station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    enforce_station_scope(current_user, station)

    new_hour = payload.hour_slot if payload.hour_slot is not None else record.hour_slot
    new_bio = (
        payload.biometric_identified
        if payload.biometric_identified is not None
        else record.biometric_identified
    )
    new_man = (
        payload.manual_identified
        if payload.manual_identified is not None
        else record.manual_identified
    )
    new_status = payload.station_status if payload.station_status is not None else record.station_status
    new_total = new_bio + new_man

    if new_hour != record.hour_slot:
        dup = db.execute(
            select(VotingRecord.id).where(
                VotingRecord.station_id == station.id,
                VotingRecord.hour_slot == new_hour,
                VotingRecord.id != record.id,
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Another voting record already exists for {new_hour:02d}:00 at this station.",
            )

    try:
        validate_votes_against_station(new_total, station.registered_voters)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    other_station_total = int(
        db.execute(
            select(func.coalesce(func.sum(VotingRecord.total_voted), 0)).where(
                VotingRecord.station_id == station.id,
                VotingRecord.id != record.id,
            )
        ).scalar_one()
    )
    new_cumulative = other_station_total + new_total
    try:
        validate_votes_against_station(new_cumulative, station.registered_voters)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    other_national_total = int(
        db.execute(
            select(func.coalesce(func.sum(VotingRecord.total_voted), 0)).where(
                VotingRecord.id != record.id
            )
        ).scalar_one()
    )
    try:
        validate_national_voter_cap(other_national_total + new_total)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    before_snapshot = {
        "hour_slot": record.hour_slot,
        "biometric_identified": record.biometric_identified,
        "manual_identified": record.manual_identified,
        "total_voted": record.total_voted,
        "station_status": record.station_status.value,
    }

    record.hour_slot = new_hour
    record.biometric_identified = new_bio
    record.manual_identified = new_man
    record.total_voted = new_total
    record.station_status = new_status
    record.updated_by = current_user.id
    record.updated_at = utcnow()
    db.flush()

    _recompute_station_voting_state(db, station)

    log_audit(
        db,
        actor=current_user,
        action="VOTING_RECORD_UPDATE",
        resource_type="voting_record",
        resource_id=record.id,
        station_code=station.station_code,
        ip_address=get_client_ip(request),
        details={
            "before": before_snapshot,
            "after": {
                "hour_slot": record.hour_slot,
                "biometric_identified": record.biometric_identified,
                "manual_identified": record.manual_identified,
                "total_voted": record.total_voted,
                "station_status": record.station_status.value,
            },
        },
    )
    db.commit()
    db.refresh(record)

    county = db.get(County, station.county_id)
    constituency = db.get(Constituency, station.constituency_id)
    return _serialize_voting_record(
        record,
        station,
        county_name=county.name if county else None,
        constituency_name=constituency.name if constituency else None,
        station_cumulative=new_cumulative,
    )


@router.delete("/records/{record_id}")
def delete_voting_record(
    record_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("voting_record:delete")),
) -> dict[str, Any]:
    """NCA ONLY: Permanently delete a voting record and audit the deletion."""
    record = db.get(VotingRecord, record_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Voting record not found.")

    station = db.get(PollingStation, record.station_id)
    station_code = station.station_code if station else None
    deleted_snapshot = {
        "station_id": record.station_id,
        "hour_slot": record.hour_slot,
        "biometric_identified": record.biometric_identified,
        "manual_identified": record.manual_identified,
        "total_voted": record.total_voted,
    }

    db.delete(record)
    db.flush()

    if station is not None:
        _recompute_station_voting_state(db, station)

    log_audit(
        db,
        actor=current_user,
        action="VOTING_RECORD_DELETE",
        resource_type="voting_record",
        resource_id=record_id,
        station_code=station_code,
        ip_address=get_client_ip(request),
        details=deleted_snapshot,
    )
    db.commit()
    return {"deleted": True, "id": record_id}


@router.get("/summary")
def get_voting_summary(
    county_id: Optional[int] = Query(default=None, ge=1),
    constituency_id: Optional[int] = Query(default=None, ge=1),
    db: Session = Depends(get_db),
    _current_user: User = Depends(require_permission("voting_record:get")),
) -> dict[str, Any]:
    """Aggregated Voting Mode telemetry: stations opened/closed, biometric vs manual, hourly curve & counties."""
    st_conditions = []
    if county_id is not None:
        st_conditions.append(PollingStation.county_id == county_id)
    if constituency_id is not None:
        st_conditions.append(PollingStation.constituency_id == constituency_id)

    st_agg_q = select(
        func.count(PollingStation.id),
        func.coalesce(func.sum(case((PollingStation.is_open.is_(True), 1), else_=0)), 0),
        func.coalesce(
            func.sum(
                case(
                    (
                        (PollingStation.is_open.is_(False)) & (PollingStation.closed_at.is_not(None)),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        ),
        func.coalesce(func.sum(PollingStation.registered_voters), 0),
    )
    for cond in st_conditions:
        st_agg_q = st_agg_q.where(cond)

    total_stations, stations_opened, stations_closed, total_registered = db.execute(st_agg_q).one()
    total_stations = int(total_stations or 0)
    stations_opened = int(stations_opened or 0)
    stations_closed = int(stations_closed or 0)
    stations_pending = max(0, total_stations - stations_opened - stations_closed)
    total_registered = int(total_registered or 0)

    vr_q = (
        select(
            VotingRecord.hour_slot,
            func.coalesce(func.sum(VotingRecord.biometric_identified), 0),
            func.coalesce(func.sum(VotingRecord.manual_identified), 0),
            func.coalesce(func.sum(VotingRecord.total_voted), 0),
        )
        .join(PollingStation, VotingRecord.station_id == PollingStation.id)
        .group_by(VotingRecord.hour_slot)
    )
    for cond in st_conditions:
        vr_q = vr_q.where(cond)

    by_hour: dict[int, tuple[int, int, int]] = {}
    for hr, bio, man, tot in db.execute(vr_q).all():
        by_hour[int(hr)] = (int(bio), int(man), int(tot))

    hourly_series: list[dict[str, Any]] = []
    running_cum = 0
    biometric_total = 0
    manual_total = 0
    total_ballots_cast = 0
    for hr in range(6, 18):
        bio, man, tot = by_hour.get(hr, (0, 0, 0))
        running_cum += tot
        biometric_total += bio
        manual_total += man
        total_ballots_cast += tot
        hourly_series.append(
            {
                "hour_slot": hr,
                "label": f"{hr:02d}:00",
                "biometric": bio,
                "manual": man,
                "total": tot,
                "cumulative": running_cum,
            }
        )

    turnout_pct = round((total_ballots_cast / total_registered) * 100, 2) if total_registered > 0 else 0.0
    pct_of_27m = round((total_ballots_cast / MAX_NATIONAL_REGISTERED_VOTERS) * 100, 2)
    biometric_pct = round((biometric_total / total_ballots_cast) * 100, 2) if total_ballots_cast > 0 else 0.0
    manual_pct = round((manual_total / total_ballots_cast) * 100, 2) if total_ballots_cast > 0 else 0.0

    # County breakdown (2 grouped SQL queries — O(47), never N+1)
    county_st_rows = db.execute(
        select(
            PollingStation.county_id,
            func.count(PollingStation.id),
            func.coalesce(func.sum(case((PollingStation.is_open.is_(True), 1), else_=0)), 0),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (PollingStation.is_open.is_(False))
                            & (PollingStation.closed_at.is_not(None)),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(func.sum(PollingStation.registered_voters), 0),
        ).group_by(PollingStation.county_id)
    ).all()
    county_st_map = {
        int(cid): (int(cnt), int(opn), int(cls), int(reg))
        for cid, cnt, opn, cls, reg in county_st_rows
    }

    county_vr_rows = db.execute(
        select(
            PollingStation.county_id,
            func.coalesce(func.sum(VotingRecord.biometric_identified), 0),
            func.coalesce(func.sum(VotingRecord.manual_identified), 0),
            func.coalesce(func.sum(VotingRecord.total_voted), 0),
        )
        .join(PollingStation, VotingRecord.station_id == PollingStation.id)
        .group_by(PollingStation.county_id)
    ).all()
    county_vr_map = {
        int(cid): (int(bio), int(man), int(tot)) for cid, bio, man, tot in county_vr_rows
    }

    all_counties = db.execute(select(County).order_by(County.code.asc())).scalars().all()
    counties_summary: list[dict[str, Any]] = []
    for c in all_counties:
        if county_id is not None and c.id != county_id:
            continue
        c_total_st, c_open, c_closed, c_reg = county_st_map.get(
            c.id, (c.total_stations, 0, 0, c.registered_voters)
        )
        c_bio, c_man, c_cast = county_vr_map.get(c.id, (0, 0, 0))
        c_turnout = round((c_cast / c_reg) * 100, 2) if c_reg > 0 else 0.0
        counties_summary.append(
            {
                "id": c.id,
                "code": c.code,
                "name": c.name,
                "lat": c.lat,
                "lng": c.lng,
                "total_stations": c_total_st,
                "stations_opened": c_open,
                "stations_closed": c_closed,
                "registered_voters": c_reg,
                "total_ballots_cast": c_cast,
                "biometric_total": c_bio,
                "manual_total": c_man,
                "turnout_pct": c_turnout,
            }
        )

    return {
        "total_stations": total_stations,
        "stations_opened": stations_opened,
        "stations_closed": stations_closed,
        "stations_pending": stations_pending,
        "total_registered_voters": total_registered,
        "max_national_registered": MAX_NATIONAL_REGISTERED_VOTERS,
        "total_ballots_cast": total_ballots_cast,
        "turnout_pct": turnout_pct,
        "pct_of_27m": pct_of_27m,
        "biometric_total": biometric_total,
        "manual_total": manual_total,
        "biometric_pct": biometric_pct,
        "manual_pct": manual_pct,
        "hourly_series": hourly_series,
        "counties": counties_summary,
    }
