"""Dashboard, Geo (47 Counties / 290 Constituencies / 52K+ Stations), Candidates, Simulation & AI Router."""

from __future__ import annotations

import math
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.config import (
    MAX_NATIONAL_REGISTERED_VOTERS,
    MAX_VOTERS_PER_STATION,
    TEMPLATES_DIR,
    settings,
)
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
    UserRole,
    VoteTally,
    VotingRecord,
    Ward,
)
from app.routers.counting_router import (
    _load_candidates_map,
    _serialize_form_upload,
    _serialize_tally,
    resolve_candidates_for_station_seat,
)
from app.security import (
    enforce_station_scope,
    get_client_ip,
    get_current_user,
    get_optional_user,
    log_audit,
    require_roles,
)
from app.services.ai_analyst import analyze_election_query
from app.services.simulation import simulation_engine

router = APIRouter(tags=["Dashboard, Geo, Candidates, Simulation & AI"])
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------
class SimulationControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "start",
        "pause",
        "resume",
        "speed",
        "trigger_voting_hour",
        "trigger_counting_batch",
        "reset",
    ]
    mode: Optional[Literal["voting", "counting"]] = None
    speed: Optional[float] = Field(default=None, ge=0.25, le=10.0)
    hour_slot: Optional[int] = Field(default=None, ge=6, le=17)
    batch_size: Optional[int] = Field(default=None, ge=1, le=2000)
    seat: Optional[Literal["all", "presidential", "governor", "women_rep", "senator", "mp"]] = None


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=2000)
    mode: Literal["voting", "counting"] = "counting"
    seat: SeatType = SeatType.PRESIDENTIAL
    county_id: Optional[int] = Field(default=None, ge=1)
    constituency_id: Optional[int] = Field(default=None, ge=1)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _serialize_candidate(c: Candidate, votes: int = 0, pct: float = 0.0) -> dict[str, Any]:
    return {
        "id": c.id,
        "seat_type": c.seat_type.value,
        "name": c.name,
        "party": c.party,
        "party_color": c.party_color,
        "avatar_url": c.avatar_url,
        "county_id": c.county_id,
        "constituency_id": c.constituency_id,
        "is_others": c.is_others,
        "running_mate": c.running_mate,
        "bio": c.bio,
        "incumbent": c.incumbent,
        "votes": votes,
        "pct": pct,
    }


def _resolve_candidates_for_scope(
    db: Session,
    *,
    seat: SeatType,
    county_id: Optional[int],
    constituency_id: Optional[int],
) -> tuple[list[Candidate], Optional[int], Optional[int]]:
    """Resolve the 3 candidates for (seat, county_id, constituency_id) with smart default anchoring."""
    if seat == SeatType.PRESIDENTIAL:
        rows = (
            db.execute(
                select(Candidate)
                .where(
                    Candidate.seat_type == SeatType.PRESIDENTIAL,
                    Candidate.county_id.is_(None),
                    Candidate.constituency_id.is_(None),
                )
                .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
                .limit(3)
            )
            .scalars()
            .all()
        )
        return list(rows), county_id, constituency_id

    if seat in (SeatType.GOVERNOR, SeatType.WOMEN_REP, SeatType.SENATOR):
        eff_county = county_id
        if eff_county is None and constituency_id is not None:
            con = db.get(Constituency, constituency_id)
            if con:
                eff_county = con.county_id
        if eff_county is None:
            # Prefer county with transmitted tallies for this seat, else Nairobi ('047'), else first county
            top_county = db.execute(
                select(PollingStation.county_id)
                .join(VoteTally, VoteTally.station_id == PollingStation.id)
                .where(VoteTally.seat_type == seat, VoteTally.is_transmitted.is_(True))
                .group_by(PollingStation.county_id)
                .order_by(func.sum(VoteTally.total_votes_cast).desc())
                .limit(1)
            ).scalar_one_or_none()
            if top_county is not None:
                eff_county = int(top_county)
            else:
                nairobi = db.execute(select(County.id).where(County.code == "047")).scalar_one_or_none()
                eff_county = (
                    int(nairobi)
                    if nairobi is not None
                    else db.execute(select(County.id).order_by(County.code.asc()).limit(1)).scalar_one_or_none()
                )
        if eff_county is None:
            return [], None, None
        rows = (
            db.execute(
                select(Candidate)
                .where(Candidate.seat_type == seat, Candidate.county_id == eff_county)
                .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
                .limit(3)
            )
            .scalars()
            .all()
        )
        return list(rows), eff_county, None

    # MP seat (290 constituencies)
    eff_const = constituency_id
    if eff_const is None:
        tx_q = (
            select(PollingStation.constituency_id)
            .join(VoteTally, VoteTally.station_id == PollingStation.id)
            .where(VoteTally.seat_type == SeatType.MP, VoteTally.is_transmitted.is_(True))
        )
        if county_id is not None:
            tx_q = tx_q.where(PollingStation.county_id == county_id)
        top_con = db.execute(
            tx_q.group_by(PollingStation.constituency_id)
            .order_by(func.sum(VoteTally.total_votes_cast).desc())
            .limit(1)
        ).scalar_one_or_none()
        if top_con is not None:
            eff_const = int(top_con)
        elif county_id is not None:
            eff_const = db.execute(
                select(Constituency.id)
                .where(Constituency.county_id == county_id)
                .order_by(Constituency.code.asc())
                .limit(1)
            ).scalar_one_or_none()
        else:
            nairobi = db.execute(select(County.id).where(County.code == "047")).scalar_one_or_none()
            if nairobi is not None:
                eff_const = db.execute(
                    select(Constituency.id)
                    .where(Constituency.county_id == nairobi)
                    .order_by(Constituency.code.asc())
                    .limit(1)
                ).scalar_one_or_none()
            if eff_const is None:
                eff_const = db.execute(
                    select(Constituency.id).order_by(Constituency.code.asc()).limit(1)
                ).scalar_one_or_none()

    if eff_const is None:
        return [], county_id, None
    rows = (
        db.execute(
            select(Candidate)
            .where(Candidate.seat_type == SeatType.MP, Candidate.constituency_id == eff_const)
            .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
            .limit(3)
        )
        .scalars()
        .all()
    )
    con_obj = db.get(Constituency, eff_const)
    return list(rows), (con_obj.county_id if con_obj else county_id), eff_const


# ---------------------------------------------------------------------------
# HTML Pages & Public Config
# ---------------------------------------------------------------------------
@router.get("/", response_class=HTMLResponse)
def serve_dashboard(
    request: Request,
    current_user: Optional[User] = Depends(get_optional_user),
):
    """Serve Decision 2027 Command HQ dashboard or redirect unauthenticated visitors to /login."""
    if current_user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "project_title": settings.PROJECT_TITLE,
            "project_subtitle": settings.PROJECT_SUBTITLE,
            "election_date": settings.ELECTION_DATE,
            "google_maps_api_key": settings.GOOGLE_MAPS_API_KEY,
            "user": current_user,
        },
    )


@router.get("/login", response_class=HTMLResponse)
def serve_login(request: Request):
    """Serve public Decision 2027 Login portal."""
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "project_title": settings.PROJECT_TITLE,
            "project_subtitle": settings.PROJECT_SUBTITLE,
            "election_date": settings.ELECTION_DATE,
        },
    )


@router.get("/api/config")
def get_public_config() -> dict[str, Any]:
    """Public safe runtime configuration & immutable IEBC electoral constants."""
    return {
        "project_title": settings.PROJECT_TITLE,
        "project_subtitle": settings.PROJECT_SUBTITLE,
        "election_date": settings.ELECTION_DATE,
        "election_date_iso": f"{settings.ELECTION_DATE}T06:00:00+03:00",
        "googleMapsApiKey": settings.GOOGLE_MAPS_API_KEY,
        "maxVotersPerStation": MAX_VOTERS_PER_STATION,
        "maxNationalRegistered": MAX_NATIONAL_REGISTERED_VOTERS,
        "seats": [s.value for s in SeatType],
    }


# ---------------------------------------------------------------------------
# Unified Dashboard Telemetry (/api/stats)
# ---------------------------------------------------------------------------
@router.get("/api/stats")
def get_dashboard_stats(
    mode: Literal["voting", "counting"] = Query(default="counting"),
    seat: SeatType = Query(default=SeatType.PRESIDENTIAL),
    county_id: Optional[int] = Query(default=None, ge=1),
    constituency_id: Optional[int] = Query(default=None, ge=1),
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Live aggregated telemetry for Voting Mode & Counting Mode across all 5 elective seats."""
    st_conds = []
    scope_label = "Republic of Kenya (National)"
    if constituency_id is not None:
        st_conds.append(PollingStation.constituency_id == constituency_id)
        con = db.get(Constituency, constituency_id)
        if con is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Constituency not found.")
        scope_label = f"{con.name} Constituency"
    elif county_id is not None:
        st_conds.append(PollingStation.county_id == county_id)
        c = db.get(County, county_id)
        if c is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="County not found.")
        scope_label = f"{c.name} County"

    # 1. Station metrics
    st_q = select(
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
        func.coalesce(
            func.sum(case((PollingStation.status == StationStatus.VERIFIED, 1), else_=0)), 0
        ),
        func.coalesce(func.sum(PollingStation.registered_voters), 0),
    )
    for cond in st_conds:
        st_q = st_q.where(cond)
    total_st, open_st, closed_st, verified_st, reg_voters = db.execute(st_q).one()
    total_st = int(total_st or 0)
    open_st = int(open_st or 0)
    closed_st = int(closed_st or 0)
    verified_st = int(verified_st or 0)
    pending_st = max(0, total_st - open_st - closed_st)
    reg_voters = int(reg_voters or 0)

    # 2. Voting Mode metrics (hourly series + biometric/manual)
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
    for cond in st_conds:
        vr_q = vr_q.where(cond)
    by_hr = {int(h): (int(b), int(m), int(t)) for h, b, m, t in db.execute(vr_q).all()}

    hourly_series = []
    cum = 0
    bio_total = 0
    man_total = 0
    voting_ballots_cast = 0
    for hr in range(6, 18):
        b, m, t = by_hr.get(hr, (0, 0, 0))
        cum += t
        bio_total += b
        man_total += m
        voting_ballots_cast += t
        hourly_series.append(
            {
                "hour_slot": hr,
                "label": f"{hr:02d}:00",
                "biometric": b,
                "manual": m,
                "total": t,
                "cumulative": cum,
            }
        )

    # 3. Counting Mode metrics (STRICTLY transmitted tallies ONLY!)
    cands, cand_county_id, cand_const_id = _resolve_candidates_for_scope(
        db, seat=seat, county_id=county_id, constituency_id=constituency_id
    )

    tx_q = (
        select(
            func.count(VoteTally.id),
            func.coalesce(func.sum(VoteTally.candidate_1_votes), 0),
            func.coalesce(func.sum(VoteTally.candidate_2_votes), 0),
            func.coalesce(func.sum(VoteTally.candidate_3_votes), 0),
            func.coalesce(func.sum(VoteTally.rejected_votes), 0),
            func.coalesce(func.sum(VoteTally.total_votes_cast), 0),
        )
        .join(PollingStation, VoteTally.station_id == PollingStation.id)
        .where(VoteTally.seat_type == seat, VoteTally.is_transmitted.is_(True))
    )
    for cond in st_conds:
        tx_q = tx_q.where(cond)
    tx_count, s_c1, s_c2, s_c3, s_rej, s_cast = db.execute(tx_q).one()
    tx_count = int(tx_count or 0)
    s_rej = int(s_rej or 0)
    counting_votes_cast = int(s_cast or 0)
    valid_votes = int(s_c1 or 0) + int(s_c2 or 0) + int(s_c3 or 0)

    # For local races when viewed nationally without explicit county/const filter,
    # compute exact candidate vote totals for the anchored county/constituency!
    if seat == SeatType.PRESIDENTIAL:
        cand_votes = [int(s_c1 or 0), int(s_c2 or 0), int(s_c3 or 0)]
        cand_valid_denom = valid_votes
    else:
        cand_tx_q = (
            select(
                func.coalesce(func.sum(VoteTally.candidate_1_votes), 0),
                func.coalesce(func.sum(VoteTally.candidate_2_votes), 0),
                func.coalesce(func.sum(VoteTally.candidate_3_votes), 0),
            )
            .join(PollingStation, VoteTally.station_id == PollingStation.id)
            .where(VoteTally.seat_type == seat, VoteTally.is_transmitted.is_(True))
        )
        if seat == SeatType.MP and cand_const_id is not None:
            cand_tx_q = cand_tx_q.where(PollingStation.constituency_id == cand_const_id)
        elif cand_county_id is not None:
            cand_tx_q = cand_tx_q.where(PollingStation.county_id == cand_county_id)
        cc1, cc2, cc3 = db.execute(cand_tx_q).one()
        cand_votes = [int(cc1 or 0), int(cc2 or 0), int(cc3 or 0)]
        cand_valid_denom = sum(cand_votes)

    candidates_out = []
    for idx, c in enumerate(cands):
        v = cand_votes[idx] if idx < 3 else 0
        pct = round((v / cand_valid_denom) * 100, 2) if cand_valid_denom > 0 else 0.0
        candidates_out.append(_serialize_candidate(c, votes=v, pct=pct))

    candidates_sorted = sorted(candidates_out, key=lambda item: (item["votes"], not item["is_others"]), reverse=True)
    leader = candidates_sorted[0] if candidates_sorted else None

    # 4. Article 138(4) Constitutional Tracker (Presidential)
    if seat == SeatType.PRESIDENTIAL:
        county_tx = db.execute(
            select(
                PollingStation.county_id,
                func.coalesce(func.sum(VoteTally.candidate_1_votes), 0),
                func.coalesce(func.sum(VoteTally.candidate_2_votes), 0),
                func.coalesce(func.sum(VoteTally.candidate_3_votes), 0),
            )
            .join(PollingStation, VoteTally.station_id == PollingStation.id)
            .where(VoteTally.seat_type == SeatType.PRESIDENTIAL, VoteTally.is_transmitted.is_(True))
            .group_by(PollingStation.county_id)
        ).all()

        # Identify national presidential leader slot (0, 1, or 2)
        nat_c1 = sum(int(r[1]) for r in county_tx)
        nat_c2 = sum(int(r[2]) for r in county_tx)
        nat_c3 = sum(int(r[3]) for r in county_tx)
        nat_valid = nat_c1 + nat_c2 + nat_c3
        nat_slots = [nat_c1, nat_c2, nat_c3]
        leader_slot = max(range(3), key=lambda i: nat_slots[i])
        leader_nat_pct = round((nat_slots[leader_slot] / nat_valid) * 100, 2) if nat_valid > 0 else 0.0

        counties_25 = 0
        for _, cc1, cc2, cc3 in county_tx:
            c_valid = int(cc1) + int(cc2) + int(cc3)
            if c_valid > 0 and ([int(cc1), int(cc2), int(cc3)][leader_slot] / c_valid) >= 0.25:
                counties_25 += 1

        article_138 = {
            "applicable": True,
            "threshold_50_plus_1_met": leader_nat_pct > 50.0 and nat_valid > 0,
            "leader_pct": leader_nat_pct,
            "counties_over_25_pct": counties_25,
            "required_counties": 24,
            "counties_threshold_met": counties_25 >= 24,
            "constitutional_winner_met": (leader_nat_pct > 50.0 and nat_valid > 0 and counties_25 >= 24),
        }
    else:
        article_138 = {
            "applicable": False,
            "threshold_50_plus_1_met": False,
            "leader_pct": leader["pct"] if leader else 0.0,
            "counties_over_25_pct": 0,
            "required_counties": 24,
            "counties_threshold_met": False,
            "constitutional_winner_met": False,
        }

    active_cast = voting_ballots_cast if mode == "voting" else counting_votes_cast
    turnout_pct = round((active_cast / reg_voters) * 100, 2) if reg_voters > 0 else 0.0
    pct_of_27m = round((active_cast / MAX_NATIONAL_REGISTERED_VOTERS) * 100, 2)
    bio_pct = round((bio_total / voting_ballots_cast) * 100, 2) if voting_ballots_cast > 0 else 0.0
    man_pct = round((man_total / voting_ballots_cast) * 100, 2) if voting_ballots_cast > 0 else 0.0
    tx_pct = round((tx_count / total_st) * 100, 2) if total_st > 0 else 0.0

    cand_scope_label = scope_label
    if seat in (SeatType.GOVERNOR, SeatType.WOMEN_REP, SeatType.SENATOR) and county_id is None and cand_county_id:
        cc = db.get(County, cand_county_id)
        if cc:
            cand_scope_label = f"{cc.name} County"
    elif seat == SeatType.MP and constituency_id is None and cand_const_id:
        co = db.get(Constituency, cand_const_id)
        if co:
            cand_scope_label = f"{co.name} Constituency"

    return {
        "mode": mode,
        "seat": seat.value,
        "scope": {
            "county_id": county_id,
            "constituency_id": constituency_id,
            "label": scope_label,
            "candidates_county_id": cand_county_id,
            "candidates_constituency_id": cand_const_id,
            "candidates_scope_label": cand_scope_label,
        },
        "leader": leader,
        "candidates": candidates_out,
        "stations": {
            "total": total_st,
            "opened": open_st,
            "closed": closed_st,
            "pending": pending_st,
            "transmitted": tx_count,
            "verified": verified_st,
            "transmitted_pct": tx_pct,
        },
        "turnout": {
            "registered_voters": reg_voters,
            "max_national_registered": MAX_NATIONAL_REGISTERED_VOTERS,
            "total_ballots_cast": active_cast,
            "total_votes_cast": counting_votes_cast,
            "voting_ballots_cast": voting_ballots_cast,
            "counting_votes_cast": counting_votes_cast,
            "valid_votes": valid_votes,
            "rejected_votes": s_rej,
            "turnout_pct": turnout_pct,
            "pct_of_27m": pct_of_27m,
            "biometric_identified": bio_total,
            "manual_identified": man_total,
            "biometric_pct": bio_pct,
            "manual_pct": man_pct,
        },
        "hourly_series": hourly_series,
        "article_138": article_138,
        "simulation": simulation_engine.get_state(),
    }


# ---------------------------------------------------------------------------
# Geo Endpoints: 47 Counties, 290 Constituencies, 52,751+ Polling Stations
# ---------------------------------------------------------------------------
@router.get("/api/counties")
def list_counties(
    mode: Literal["voting", "counting"] = Query(default="counting"),
    seat: SeatType = Query(default=SeatType.PRESIDENTIAL),
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return all 47 Kenyan counties with geolocation, turnout, and leading candidate/party."""
    counties = db.execute(select(County).order_by(County.code.asc())).scalars().all()

    # Station open/closed counts per county
    st_rows = db.execute(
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
    st_map = {
        int(cid): (int(tot), int(opn), int(cls), int(reg)) for cid, tot, opn, cls, reg in st_rows
    }

    # Voting totals per county
    vr_rows = db.execute(
        select(
            PollingStation.county_id,
            func.coalesce(func.sum(VotingRecord.biometric_identified), 0),
            func.coalesce(func.sum(VotingRecord.manual_identified), 0),
            func.coalesce(func.sum(VotingRecord.total_voted), 0),
        )
        .join(PollingStation, VotingRecord.station_id == PollingStation.id)
        .group_by(PollingStation.county_id)
    ).all()
    vr_map = {int(cid): (int(b), int(m), int(t)) for cid, b, m, t in vr_rows}

    # Transmitted tallies per county for selected seat
    tx_rows = db.execute(
        select(
            PollingStation.county_id,
            func.count(VoteTally.id),
            func.coalesce(func.sum(VoteTally.candidate_1_votes), 0),
            func.coalesce(func.sum(VoteTally.candidate_2_votes), 0),
            func.coalesce(func.sum(VoteTally.candidate_3_votes), 0),
            func.coalesce(func.sum(VoteTally.rejected_votes), 0),
            func.coalesce(func.sum(VoteTally.total_votes_cast), 0),
        )
        .join(PollingStation, VoteTally.station_id == PollingStation.id)
        .where(VoteTally.seat_type == seat, VoteTally.is_transmitted.is_(True))
        .group_by(PollingStation.county_id)
    ).all()
    tx_map = {
        int(cid): (int(cnt), int(c1), int(c2), int(c3), int(rej), int(tot))
        for cid, cnt, c1, c2, c3, rej, tot in tx_rows
    }

    # Candidate map for selected seat
    pres_cands: list[Candidate] = []
    county_cands_map: dict[int, list[Candidate]] = {}
    if seat == SeatType.PRESIDENTIAL:
        pres_cands = list(
            db.execute(
                select(Candidate)
                .where(Candidate.seat_type == SeatType.PRESIDENTIAL)
                .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
                .limit(3)
            )
            .scalars()
            .all()
        )
    elif seat in (SeatType.GOVERNOR, SeatType.WOMEN_REP, SeatType.SENATOR):
        all_cands = (
            db.execute(
                select(Candidate)
                .where(Candidate.seat_type == seat)
                .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
            )
            .scalars()
            .all()
        )
        for cand in all_cands:
            if cand.county_id is not None:
                bucket = county_cands_map.setdefault(cand.county_id, [])
                if len(bucket) < 3:
                    bucket.append(cand)

    items = []
    for c in counties:
        tot_st, opn_st, cls_st, reg = st_map.get(c.id, (c.total_stations, 0, 0, c.registered_voters))
        bio, man, v_cast = vr_map.get(c.id, (0, 0, 0))
        tx_cnt, c1_v, c2_v, c3_v, rej_v, t_cast = tx_map.get(c.id, (0, 0, 0, 0, 0, 0))
        valid_v = c1_v + c2_v + c3_v

        cands = pres_cands if seat == SeatType.PRESIDENTIAL else county_cands_map.get(c.id, [])
        c_votes = [c1_v, c2_v, c3_v]
        cand_list = []
        for idx, cand in enumerate(cands):
            v = c_votes[idx] if idx < 3 else 0
            pct = round((v / valid_v) * 100, 2) if valid_v > 0 else 0.0
            cand_list.append(
                {
                    "id": cand.id,
                    "name": cand.name,
                    "party": cand.party,
                    "party_color": cand.party_color,
                    "votes": v,
                    "pct": pct,
                }
            )

        leader = None
        if cand_list:
            top = max(cand_list, key=lambda x: x["votes"])
            if valid_v > 0:
                leader = top
            else:
                leader = {**cand_list[0], "votes": 0, "pct": 0.0}
        elif seat == SeatType.MP and valid_v > 0:
            # County aggregate across constituent MP races
            leader = {
                "id": None,
                "name": "MP Races Reporting",
                "party": f"{tx_cnt} Stations",
                "party_color": "#10b981",
                "votes": valid_v,
                "pct": round((tx_cnt / tot_st) * 100, 2) if tot_st else 0.0,
            }

        active_cast = v_cast if mode == "voting" else t_cast
        turnout_pct = round((active_cast / reg) * 100, 2) if reg > 0 else 0.0
        items.append(
            {
                "id": c.id,
                "code": c.code,
                "name": c.name,
                "lat": c.lat,
                "lng": c.lng,
                "registered_voters": reg,
                "total_stations": tot_st,
                "stations_opened": opn_st,
                "stations_closed": cls_st,
                "stations_transmitted": tx_cnt,
                "total_ballots_cast": active_cast,
                "voting_ballots_cast": v_cast,
                "counting_votes_cast": t_cast,
                "biometric_identified": bio,
                "manual_identified": man,
                "turnout_pct": turnout_pct,
                "valid_votes": valid_v,
                "rejected_votes": rej_v,
                "leader": leader,
                "candidates": cand_list,
            }
        )

    return {"mode": mode, "seat": seat.value, "counties": items}


@router.get("/api/constituencies")
def list_constituencies(
    county_id: Optional[int] = Query(default=None, ge=1),
    seat: SeatType = Query(default=SeatType.MP),
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return all 290 Kenyan constituencies (filterable by county) with live leaders & stats."""
    q = (
        select(Constituency, County.name)
        .join(County, Constituency.county_id == County.id)
        .order_by(Constituency.code.asc())
    )
    if county_id is not None:
        q = q.where(Constituency.county_id == county_id)
    rows = db.execute(q).all()
    if not rows:
        return {"seat": seat.value, "constituencies": []}

    con_ids = [con.id for con, _ in rows]

    st_rows = db.execute(
        select(
            PollingStation.constituency_id,
            func.count(PollingStation.id),
            func.coalesce(func.sum(case((PollingStation.is_open.is_(True), 1), else_=0)), 0),
            func.coalesce(func.sum(PollingStation.registered_voters), 0),
        )
        .where(PollingStation.constituency_id.in_(con_ids))
        .group_by(PollingStation.constituency_id)
    ).all()
    st_map = {int(cid): (int(tot), int(opn), int(reg)) for cid, tot, opn, reg in st_rows}

    tx_rows = db.execute(
        select(
            PollingStation.constituency_id,
            func.count(VoteTally.id),
            func.coalesce(func.sum(VoteTally.candidate_1_votes), 0),
            func.coalesce(func.sum(VoteTally.candidate_2_votes), 0),
            func.coalesce(func.sum(VoteTally.candidate_3_votes), 0),
            func.coalesce(func.sum(VoteTally.total_votes_cast), 0),
        )
        .join(PollingStation, VoteTally.station_id == PollingStation.id)
        .where(
            PollingStation.constituency_id.in_(con_ids),
            VoteTally.seat_type == seat,
            VoteTally.is_transmitted.is_(True),
        )
        .group_by(PollingStation.constituency_id)
    ).all()
    tx_map = {
        int(cid): (int(cnt), int(c1), int(c2), int(c3), int(tot))
        for cid, cnt, c1, c2, c3, tot in tx_rows
    }

    mp_cands_map: dict[int, list[Candidate]] = {}
    pres_cands: list[Candidate] = []
    county_cands_map: dict[int, list[Candidate]] = {}
    if seat == SeatType.MP:
        all_mp = (
            db.execute(
                select(Candidate)
                .where(Candidate.seat_type == SeatType.MP, Candidate.constituency_id.in_(con_ids))
                .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
            )
            .scalars()
            .all()
        )
        for cand in all_mp:
            if cand.constituency_id is not None:
                bucket = mp_cands_map.setdefault(cand.constituency_id, [])
                if len(bucket) < 3:
                    bucket.append(cand)
    elif seat == SeatType.PRESIDENTIAL:
        pres_cands = list(
            db.execute(
                select(Candidate)
                .where(Candidate.seat_type == SeatType.PRESIDENTIAL)
                .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
                .limit(3)
            )
            .scalars()
            .all()
        )
    else:
        cids = {con.county_id for con, _ in rows}
        all_cc = (
            db.execute(
                select(Candidate)
                .where(Candidate.seat_type == seat, Candidate.county_id.in_(cids))
                .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
            )
            .scalars()
            .all()
        )
        for cand in all_cc:
            if cand.county_id is not None:
                bucket = county_cands_map.setdefault(cand.county_id, [])
                if len(bucket) < 3:
                    bucket.append(cand)

    items = []
    for con, cname in rows:
        tot_st, opn_st, reg = st_map.get(con.id, (con.total_stations, 0, con.registered_voters))
        tx_cnt, c1_v, c2_v, c3_v, cast_v = tx_map.get(con.id, (0, 0, 0, 0, 0))
        valid_v = c1_v + c2_v + c3_v

        if seat == SeatType.MP:
            cands = mp_cands_map.get(con.id, [])
        elif seat == SeatType.PRESIDENTIAL:
            cands = pres_cands
        else:
            cands = county_cands_map.get(con.county_id, [])

        leader = None
        if cands:
            votes_arr = [c1_v, c2_v, c3_v]
            best_idx = max(range(min(3, len(cands))), key=lambda i: votes_arr[i]) if valid_v > 0 else 0
            best_cand = cands[best_idx]
            best_v = votes_arr[best_idx] if valid_v > 0 else 0
            leader = {
                "id": best_cand.id,
                "name": best_cand.name,
                "party": best_cand.party,
                "party_color": best_cand.party_color,
                "votes": best_v,
                "pct": round((best_v / valid_v) * 100, 2) if valid_v > 0 else 0.0,
            }

        items.append(
            {
                "id": con.id,
                "code": con.code,
                "name": con.name,
                "county_id": con.county_id,
                "county_name": cname,
                "lat": con.lat,
                "lng": con.lng,
                "registered_voters": reg,
                "total_stations": tot_st,
                "stations_opened": opn_st,
                "stations_transmitted": tx_cnt,
                "total_ballots_cast": cast_v,
                "turnout_pct": round((cast_v / reg) * 100, 2) if reg > 0 else 0.0,
                "leader": leader,
            }
        )

    return {"seat": seat.value, "constituencies": items}


@router.get("/api/stations")
def list_polling_stations(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=200),
    county_id: Optional[int] = Query(default=None, ge=1),
    constituency_id: Optional[int] = Query(default=None, ge=1),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    search: Optional[str] = Query(default=None, max_length=120),
    bbox: Optional[str] = Query(
        default=None, description="Optional map viewport bbox: minLng,minLat,maxLng,maxLat"
    ),
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Fast indexed pagination over all 52,751+ actual named Kenyan polling stations."""
    base = (
        select(PollingStation, County.name, Constituency.name, Ward.name)
        .join(County, PollingStation.county_id == County.id)
        .join(Constituency, PollingStation.constituency_id == Constituency.id)
        .outerjoin(Ward, PollingStation.ward_id == Ward.id)
    )
    count_q = select(func.count(PollingStation.id))

    conditions = []
    if county_id is not None:
        conditions.append(PollingStation.county_id == county_id)
    if constituency_id is not None:
        conditions.append(PollingStation.constituency_id == constituency_id)

    if status_filter:
        sf = status_filter.strip().lower()
        if sf == "open":
            conditions.append(PollingStation.is_open.is_(True))
        elif sf == "closed":
            conditions.append(
                (PollingStation.is_open.is_(False)) & (PollingStation.closed_at.is_not(None))
            )
        elif sf in ("pending", "uploaded", "verified"):
            conditions.append(PollingStation.status == StationStatus(sf))
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid status filter. Allowed: pending, uploaded, verified, open, closed.",
            )

    if search and search.strip():
        term = f"%{search.strip()}%"
        conditions.append(
            or_(PollingStation.name.ilike(term), PollingStation.station_code.ilike(term))
        )

    if bbox and bbox.strip():
        try:
            parts = [float(p.strip()) for p in bbox.split(",")]
            if len(parts) != 4:
                raise ValueError("Expected 4 comma-separated coordinates")
            min_lng, min_lat, max_lng, max_lat = parts
            conditions.append(PollingStation.lng >= min_lng)
            conditions.append(PollingStation.lng <= max_lng)
            conditions.append(PollingStation.lat >= min_lat)
            conditions.append(PollingStation.lat <= max_lat)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid bbox format. Use minLng,minLat,maxLng,maxLat.",
            ) from exc

    for cond in conditions:
        base = base.where(cond)
        count_q = count_q.where(cond)

    total = int(db.execute(count_q).scalar_one())
    pages = max(1, math.ceil(total / limit)) if total else 1
    offset = (page - 1) * limit

    rows = db.execute(
        base.order_by(PollingStation.id.asc()).offset(offset).limit(limit)
    ).all()

    station_ids = [st.id for st, _, _, _ in rows]
    vr_map: dict[int, tuple[int, int, int, Optional[int]]] = {}
    tx_seats_map: dict[int, list[str]] = {}

    if station_ids:
        vr_rows = db.execute(
            select(
                VotingRecord.station_id,
                func.coalesce(func.sum(VotingRecord.biometric_identified), 0),
                func.coalesce(func.sum(VotingRecord.manual_identified), 0),
                func.coalesce(func.sum(VotingRecord.total_voted), 0),
                func.max(VotingRecord.hour_slot),
            )
            .where(VotingRecord.station_id.in_(station_ids))
            .group_by(VotingRecord.station_id)
        ).all()
        vr_map = {
            int(sid): (int(b), int(m), int(t), int(hr) if hr is not None else None)
            for sid, b, m, t, hr in vr_rows
        }

        tx_rows = db.execute(
            select(VoteTally.station_id, VoteTally.seat_type)
            .where(VoteTally.station_id.in_(station_ids), VoteTally.is_transmitted.is_(True))
        ).all()
        for sid, stype in tx_rows:
            tx_seats_map.setdefault(int(sid), []).append(stype.value)

    items = []
    for st, c_name, con_name, w_name in rows:
        bio, man, cum, last_hr = vr_map.get(st.id, (0, 0, 0, None))
        items.append(
            {
                "id": st.id,
                "station_code": st.station_code,
                "name": st.name,
                "county_id": st.county_id,
                "county_name": c_name,
                "constituency_id": st.constituency_id,
                "constituency_name": con_name,
                "ward_id": st.ward_id,
                "ward_name": w_name,
                "lat": st.lat,
                "lng": st.lng,
                "registered_voters": st.registered_voters,
                "is_open": st.is_open,
                "opened_at": st.opened_at.isoformat() if st.opened_at else None,
                "closed_at": st.closed_at.isoformat() if st.closed_at else None,
                "status": st.status.value,
                "po_name": st.po_name,
                "biometric_total": bio,
                "manual_total": man,
                "cumulative_voted": cum,
                "turnout_pct": round((cum / st.registered_voters) * 100, 2)
                if st.registered_voters > 0
                else 0.0,
                "latest_hour_slot": last_hr,
                "transmitted_seats": sorted(set(tx_seats_map.get(st.id, []))),
            }
        )

    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "pages": pages,
    }


@router.get("/api/stations/{station_id}")
def get_station_detail(
    station_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Full inspection detail for a single polling station (scope-safe drafts & forms)."""
    station = db.get(PollingStation, station_id)
    if station is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Polling station not found.")

    in_scope = True
    try:
        enforce_station_scope(current_user, station)
    except HTTPException:
        in_scope = False

    county = db.get(County, station.county_id)
    constituency = db.get(Constituency, station.constituency_id)
    ward = db.get(Ward, station.ward_id) if station.ward_id else None

    v_records = (
        db.execute(
            select(VotingRecord)
            .where(VotingRecord.station_id == station.id)
            .order_by(VotingRecord.hour_slot.asc(), VotingRecord.id.asc())
        )
        .scalars()
        .all()
    )
    cum_voted = sum(r.total_voted for r in v_records)
    bio_total = sum(r.biometric_identified for r in v_records)
    man_total = sum(r.manual_identified for r in v_records)

    tally_q = select(VoteTally).where(VoteTally.station_id == station.id)
    if not in_scope:
        tally_q = tally_q.where(VoteTally.is_transmitted.is_(True))
    tallies = (
        db.execute(tally_q.order_by(VoteTally.seat_type.asc(), VoteTally.id.asc()))
        .scalars()
        .all()
    )
    cmap = _load_candidates_map(db, tallies)

    if in_scope:
        forms = (
            db.execute(
                select(FormUpload)
                .where(FormUpload.station_id == station.id, FormUpload.is_deleted.is_(False))
                .order_by(FormUpload.created_at.desc())
            )
            .scalars()
            .all()
        )
    else:
        forms = []

    candidates_by_seat: dict[str, list[dict[str, Any]]] = {}
    for stype in SeatType:
        cands = resolve_candidates_for_station_seat(db, station, stype)
        candidates_by_seat[stype.value] = [_serialize_candidate(c) for c in cands]

    return {
        "station": {
            "id": station.id,
            "station_code": station.station_code,
            "name": station.name,
            "county_id": station.county_id,
            "county_name": county.name if county else None,
            "constituency_id": station.constituency_id,
            "constituency_name": constituency.name if constituency else None,
            "ward_id": station.ward_id,
            "ward_name": ward.name if ward else None,
            "lat": station.lat,
            "lng": station.lng,
            "registered_voters": station.registered_voters,
            "max_voters_cap": MAX_VOTERS_PER_STATION,
            "is_open": station.is_open,
            "opened_at": station.opened_at.isoformat() if station.opened_at else None,
            "closed_at": station.closed_at.isoformat() if station.closed_at else None,
            "status": station.status.value,
            "po_name": station.po_name,
            "biometric_total": bio_total,
            "manual_total": man_total,
            "cumulative_voted": cum_voted,
            "remaining_voter_headroom": max(0, station.registered_voters - cum_voted),
        },
        "voting_records": [
            {
                "id": r.id,
                "hour_slot": r.hour_slot,
                "hour_label": f"{r.hour_slot:02d}:00",
                "biometric_identified": r.biometric_identified,
                "manual_identified": r.manual_identified,
                "total_voted": r.total_voted,
                "station_status": r.station_status.value,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in v_records
        ],
        "tallies": [
            _serialize_tally(
                t,
                station,
                county_name=county.name if county else None,
                constituency_name=constituency.name if constituency else None,
                candidate_map=cmap,
            )
            for t in tallies
        ],
        "forms": [_serialize_form_upload(f) for f in forms],
        "candidates_by_seat": candidates_by_seat,
    }


# ---------------------------------------------------------------------------
# Candidates & Recent Transmitted Stream
# ---------------------------------------------------------------------------
@router.get("/api/candidates")
def list_candidates(
    seat: SeatType = Query(default=SeatType.PRESIDENTIAL),
    county_id: Optional[int] = Query(default=None, ge=1),
    constituency_id: Optional[int] = Query(default=None, ge=1),
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return the 3 pre-loaded candidate profiles for the requested seat and jurisdiction."""
    cands, eff_county, eff_const = _resolve_candidates_for_scope(
        db, seat=seat, county_id=county_id, constituency_id=constituency_id
    )
    return {
        "seat": seat.value,
        "county_id": eff_county,
        "constituency_id": eff_const,
        "candidates": [_serialize_candidate(c) for c in cands],
    }


@router.get("/api/results/recent")
def list_recent_transmitted_results(
    seat: Optional[Literal["all", "presidential", "governor", "women_rep", "senator", "mp"]] = Query(
        default="presidential"
    ),
    limit: int = Query(default=25, ge=1, le=100),
    county_id: Optional[int] = Query(default=None, ge=1),
    constituency_id: Optional[int] = Query(default=None, ge=1),
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Live stream of recently transmitted & cryptographically signed vote tallies."""
    q = (
        select(VoteTally, PollingStation, County.name, Constituency.name)
        .join(PollingStation, VoteTally.station_id == PollingStation.id)
        .join(County, PollingStation.county_id == County.id)
        .join(Constituency, PollingStation.constituency_id == Constituency.id)
        .where(VoteTally.is_transmitted.is_(True))
    )
    if seat and seat != "all":
        q = q.where(VoteTally.seat_type == SeatType(seat))
    if county_id is not None:
        q = q.where(PollingStation.county_id == county_id)
    if constituency_id is not None:
        q = q.where(PollingStation.constituency_id == constituency_id)

    rows = db.execute(
        q.order_by(VoteTally.transmitted_at.desc(), VoteTally.id.desc()).limit(limit)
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
    return {"seat": seat or "all", "items": items}


# ---------------------------------------------------------------------------
# Live Simulation Control & Gemini AI Electoral Analyst
# ---------------------------------------------------------------------------
@router.post("/api/simulation/control")
def control_simulation(
    payload: SimulationControlRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.NCA)),
) -> dict[str, Any]:
    """NCA ONLY: Control live Voting Mode & Counting Mode simulation (prevents non-admin DB mutation/reset)."""
    try:
        result = simulation_engine.control(
            db,
            action=payload.action,
            mode=payload.mode,
            speed=payload.speed,
            hour_slot=payload.hour_slot,
            batch_size=payload.batch_size,
            seat=payload.seat,
            actor=current_user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    log_audit(
        db,
        actor=current_user,
        action=f"SIMULATION_{payload.action.upper()}",
        resource_type="simulation",
        resource_id=payload.action,
        ip_address=get_client_ip(request),
        details={
            "mode": result.get("mode"),
            "speed": result.get("speed"),
            "affected_stations": result.get("affected_stations"),
            "seat": payload.seat,
            "hour_slot": payload.hour_slot,
        },
        commit=True,
    )
    return result


@router.post("/api/chat")
def chat_with_ai_analyst(
    payload: ChatRequest,
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Gemini AI Electoral Analyst grounded in live Decision 2027 DB telemetry."""
    return analyze_election_query(
        db,
        message=payload.message,
        mode=payload.mode,
        seat=payload.seat,
        county_id=payload.county_id,
        constituency_id=payload.constituency_id,
    )
