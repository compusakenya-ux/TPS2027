"""Gemini AI Electoral Analyst with live-DB grounding and intelligent offline fallback."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import MAX_NATIONAL_REGISTERED_VOTERS, MAX_VOTERS_PER_STATION, settings
from app.models import (
    Candidate,
    Constituency,
    County,
    PollingStation,
    SeatType,
    VoteTally,
    VotingRecord,
    utcnow,
)

logger = logging.getLogger(__name__)


def _build_live_context(
    db: Session,
    *,
    mode: str,
    seat: SeatType,
    county_id: Optional[int],
    constituency_id: Optional[int],
) -> dict[str, Any]:
    """Assemble a concise, live DB-grounded electoral telemetry snapshot for the AI Analyst."""
    st_conds = []
    scope_label = "Republic of Kenya (National)"
    if constituency_id is not None:
        st_conds.append(PollingStation.constituency_id == constituency_id)
        con = db.get(Constituency, constituency_id)
        if con:
            scope_label = f"{con.name} Constituency"
    elif county_id is not None:
        st_conds.append(PollingStation.county_id == county_id)
        c = db.get(County, county_id)
        if c:
            scope_label = f"{c.name} County"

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
        func.coalesce(func.sum(PollingStation.registered_voters), 0),
    )
    for cond in st_conds:
        st_q = st_q.where(cond)
    total_stations, stations_open, stations_closed, registered = db.execute(st_q).one()

    # Voting metrics
    vr_q = (
        select(
            func.coalesce(func.sum(VotingRecord.biometric_identified), 0),
            func.coalesce(func.sum(VotingRecord.manual_identified), 0),
            func.coalesce(func.sum(VotingRecord.total_voted), 0),
        )
        .join(PollingStation, VotingRecord.station_id == PollingStation.id)
    )
    for cond in st_conds:
        vr_q = vr_q.where(cond)
    bio_total, man_total, voting_total = db.execute(vr_q).one()
    bio_total, man_total, voting_total = int(bio_total), int(man_total), int(voting_total)

    hourly_q = (
        select(
            VotingRecord.hour_slot,
            func.coalesce(func.sum(VotingRecord.total_voted), 0),
            func.coalesce(func.sum(VotingRecord.biometric_identified), 0),
            func.coalesce(func.sum(VotingRecord.manual_identified), 0),
        )
        .join(PollingStation, VotingRecord.station_id == PollingStation.id)
        .group_by(VotingRecord.hour_slot)
        .order_by(VotingRecord.hour_slot.asc())
    )
    for cond in st_conds:
        hourly_q = hourly_q.where(cond)
    hourly_rows = [
        {"hour": f"{int(h):02d}:00", "total": int(t), "biometric": int(b), "manual": int(m)}
        for h, t, b, m in db.execute(hourly_q).all()
    ]

    # Counting metrics (transmitted ONLY!)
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
    tx_count, c1_v, c2_v, c3_v, rej_v, cast_v = db.execute(tx_q).one()
    tx_count = int(tx_count or 0)
    c1_v, c2_v, c3_v, rej_v, cast_v = int(c1_v), int(c2_v), int(c3_v), int(rej_v), int(cast_v)
    valid_v = c1_v + c2_v + c3_v

    # Candidates for scope
    cand_q = select(Candidate).where(Candidate.seat_type == seat)
    if seat == SeatType.PRESIDENTIAL:
        cand_q = cand_q.where(Candidate.county_id.is_(None), Candidate.constituency_id.is_(None))
    elif seat in (SeatType.GOVERNOR, SeatType.WOMEN_REP, SeatType.SENATOR):
        if county_id is not None:
            cand_q = cand_q.where(Candidate.county_id == county_id)
        else:
            cand_q = cand_q.where(Candidate.county_id == 47)  # Sample Nairobi if national
    elif seat == SeatType.MP:
        if constituency_id is not None:
            cand_q = cand_q.where(Candidate.constituency_id == constituency_id)
        elif county_id is not None:
            first_con = db.execute(
                select(Constituency.id).where(Constituency.county_id == county_id).limit(1)
            ).scalar_one_or_none()
            if first_con:
                cand_q = cand_q.where(Candidate.constituency_id == first_con)
        else:
            cand_q = cand_q.limit(3)

    cands = list(
        db.execute(
            cand_q.order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc()).limit(3)
        )
        .scalars()
        .all()
    )

    votes_list = [c1_v, c2_v, c3_v]
    standings = []
    for idx, c in enumerate(cands):
        v = votes_list[idx] if idx < 3 else 0
        pct = round((v / valid_v) * 100, 2) if valid_v > 0 else 0.0
        standings.append({"name": c.name, "party": c.party, "votes": v, "pct": pct})
    standings.sort(key=lambda x: x["votes"], reverse=True)

    # Article 138(4) county >=25% tracker for Presidential
    article_138 = None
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

        leader_slot = 0 if c1_v >= c2_v and c1_v >= c3_v else (1 if c2_v >= c3_v else 2)
        counties_25 = 0
        for _, sc1, sc2, sc3 in county_tx:
            s_valid = int(sc1) + int(sc2) + int(sc3)
            if s_valid > 0:
                slot_v = [int(sc1), int(sc2), int(sc3)][leader_slot]
                if (slot_v / s_valid) >= 0.25:
                    counties_25 += 1
        leader_pct = standings[0]["pct"] if standings else 0.0
        article_138 = {
            "leader_name": standings[0]["name"] if standings else "N/A",
            "leader_party": standings[0]["party"] if standings else "N/A",
            "leader_pct": leader_pct,
            "threshold_50_plus_1_met": leader_pct > 50.0 and valid_v > 0,
            "counties_over_25_pct": counties_25,
            "required_counties": 24,
            "counties_threshold_met": counties_25 >= 24,
            "constitutional_winner_met": (leader_pct > 50.0 and valid_v > 0 and counties_25 >= 24),
        }

    # Manual-identification anomaly check (>12% manual across reporting counties)
    county_anom_rows = db.execute(
        select(
            County.name,
            func.coalesce(func.sum(VotingRecord.biometric_identified), 0),
            func.coalesce(func.sum(VotingRecord.manual_identified), 0),
            func.coalesce(func.sum(VotingRecord.total_voted), 0),
        )
        .join(PollingStation, PollingStation.county_id == County.id)
        .join(VotingRecord, VotingRecord.station_id == PollingStation.id)
        .group_by(County.id, County.name)
    ).all()
    high_manual_counties = []
    for cname, cb, cm, ct in county_anom_rows:
        ct_i = int(ct)
        if ct_i >= 50:
            m_pct = round((int(cm) / ct_i) * 100, 2)
            if m_pct > 12.0:
                high_manual_counties.append({"county": cname, "manual_pct": m_pct, "total_voted": ct_i})

    return {
        "mode": mode,
        "seat": seat.value,
        "scope": scope_label,
        "election_date": settings.ELECTION_DATE,
        "caps": {
            "max_voters_per_station": MAX_VOTERS_PER_STATION,
            "max_national_registered": MAX_NATIONAL_REGISTERED_VOTERS,
        },
        "stations": {
            "total": int(total_stations or 0),
            "opened": int(stations_open or 0),
            "closed": int(stations_closed or 0),
            "transmitted": tx_count,
            "transmitted_pct": round((tx_count / int(total_stations)) * 100, 2)
            if total_stations
            else 0.0,
        },
        "voting": {
            "registered_voters": int(registered or 0),
            "total_ballots_cast": voting_total,
            "turnout_pct": round((voting_total / int(registered)) * 100, 2) if registered else 0.0,
            "pct_of_27m": round((voting_total / MAX_NATIONAL_REGISTERED_VOTERS) * 100, 2),
            "biometric_identified": bio_total,
            "manual_identified": man_total,
            "biometric_pct": round((bio_total / voting_total) * 100, 2) if voting_total else 0.0,
            "manual_pct": round((man_total / voting_total) * 100, 2) if voting_total else 0.0,
            "hourly_series": hourly_rows,
            "high_manual_anomalies": high_manual_counties[:5],
        },
        "counting": {
            "transmitted_stations": tx_count,
            "valid_votes": valid_v,
            "rejected_votes": rej_v,
            "total_votes_cast": cast_v,
            "rejected_pct": round((rej_v / cast_v) * 100, 2) if cast_v else 0.0,
            "standings": standings,
            "article_138": article_138,
        },
    }


def _generate_local_analysis(message: str, ctx: dict[str, Any]) -> str:
    """Grounded deterministic electoral analysis when GEMINI_API_KEY is not configured."""
    q = message.lower()
    mode = ctx["mode"]
    seat = ctx["seat"].replace("_", " ").title()
    scope = ctx["scope"]
    st = ctx["stations"]
    vt = ctx["voting"]
    ct = ctx["counting"]
    a138 = ct.get("article_138")

    # Article 138 / Constitutional Threshold query
    if any(k in q for k in ("138", "threshold", "50%", "50+1", "24 count", "winner", "runoff", "constitutional")):
        if a138 and ct["valid_votes"] > 0:
            status_str = (
                "CONSTITUTIONAL THRESHOLD MET"
                if a138["constitutional_winner_met"]
                else "THRESHOLD NOT YET MET / TALLYING IN PROGRESS"
            )
            needed_counties = max(0, 24 - a138["counties_over_25_pct"])
            counties_status = "PASSED" if a138["counties_threshold_met"] else f"needs {needed_counties} more"
            return (
                f"**Article 138(4) Constitutional Tracker — {scope}**\n"
                f"- **Current Leader:** {a138['leader_name']} ({a138['leader_party']}) at **{a138['leader_pct']:.2f}%** of {ct['valid_votes']:,} valid transmitted votes.\n"
                f"- **Rule 1 (50% + 1 National):** {'PASSED' if a138['threshold_50_plus_1_met'] else 'PENDING'} (requires >50.00%).\n"
                f"- **Rule 2 (>=25% in >=24 Counties):** **{a138['counties_over_25_pct']} / 47** counties currently >=25% "
                f"({counties_status}).\n"
                f"- **Reporting Progress:** {st['transmitted']:,} / {st['total']:,} polling stations transmitted ({st['transmitted_pct']:.2f}%).\n"
                f"- **Verdict:** {status_str}."
            )
        return (
            f"**Article 138(4) Readiness — {scope}**\n"
            f"Under Kenya's Constitution (Art. 138(4)), a Presidential winner needs **>50% + 1** of valid votes cast AND "
            f"**>=25% in at least 24 of 47 counties**. Currently **{st['transmitted']:,}** of **{st['total']:,}** stations "
            f"have transmitted verified Form 34A tallies. Trigger a counting batch or transmit station tallies to see live projections."
        )

    # Biometric vs Manual / KIEMS / Anomaly query
    if any(k in q for k in ("biometric", "manual", "kiems", "anomal", "fraud", "audit", "identif")):
        anomalies = vt["high_manual_anomalies"]
        anom_note = (
            "Elevated manual identification (>12%) flagged in: "
            + ", ".join(f"{a['county']} ({a['manual_pct']}%)" for a in anomalies)
            if anomalies
            else "No counties currently exceed the 12% manual-identification alert threshold."
        )
        return (
            f"**KIEMS Biometric vs Manual Identification Audit — {scope}**\n"
            f"- **Total Ballots Recorded (Voting Mode):** {vt['total_ballots_cast']:,} "
            f"({vt['turnout_pct']:.2f}% of {vt['registered_voters']:,} registered; {vt['pct_of_27m']:.2f}% of 27M cap).\n"
            f"- **Biometric (KIEMS):** {vt['biometric_identified']:,} (**{vt['biometric_pct']:.2f}%**)\n"
            f"- **Manual Register:** {vt['manual_identified']:,} (**{vt['manual_pct']:.2f}%**)\n"
            f"- **Anomaly Watch:** {anom_note}\n"
            f"- **Hard Cap Compliance:** Every station strictly enforced at <=700 voters and national register capped at 27,000,000."
        )

    # Hourly turnout / velocity query
    if any(k in q for k in ("hour", "velocity", "turnout", "open", "closed", "station", "peak")):
        hourly = vt["hourly_series"]
        peak_line = "No hourly polling increments recorded yet."
        if hourly:
            peak = max(hourly, key=lambda x: x["total"])
            latest = hourly[-1]
            peak_line = (
                f"Peak velocity at **{peak['hour']} EAT** ({peak['total']:,} voters); "
                f"latest reporting slot **{latest['hour']} EAT** ({latest['total']:,} voters)."
            )
        return (
            f"**Voting Operations & Hourly Turnout Telemetry — {scope}**\n"
            f"- **Polling Stations:** {st['opened']:,} Open | {st['closed']:,} Closed | "
            f"{max(0, st['total'] - st['opened'] - st['closed']):,} Pending (Total: {st['total']:,}).\n"
            f"- **Cumulative Ballots Cast:** {vt['total_ballots_cast']:,} ({vt['turnout_pct']:.2f}% turnout; "
            f"{vt['pct_of_27m']:.2f}% of 27,000,000 national register).\n"
            f"- **KIEMS Split:** {vt['biometric_pct']:.2f}% Biometric / {vt['manual_pct']:.2f}% Manual.\n"
            f"- **Hourly Curve:** {peak_line}"
        )

    # Mode-aware default executive briefing
    if mode == "voting":
        return (
            f"**Decision 2027 — Voting Mode Intelligence Brief ({scope})**\n"
            f"- **Election Date:** August 10, 2027 | **Register Cap:** 27,000,000 (<=700/station)\n"
            f"- **Stations Active:** {st['opened']:,} Opened, {st['closed']:,} Closed out of {st['total']:,} polling streams.\n"
            f"- **Live Turnout:** {vt['total_ballots_cast']:,} ballots cast ({vt['turnout_pct']:.2f}% of {vt['registered_voters']:,} registered; {vt['pct_of_27m']:.2f}% of 27M).\n"
            f"- **Identification Integrity:** {vt['biometric_identified']:,} Biometric ({vt['biometric_pct']:.2f}%) vs "
            f"{vt['manual_identified']:,} Manual ({vt['manual_pct']:.2f}%).\n"
            f"Ask about *hourly velocity*, *KIEMS biometric anomalies*, or switch to *Counting Mode* for live race projections."
        )

    standings = ct["standings"]
    if ct["valid_votes"] > 0 and standings:
        top_lines = "\n".join(
            f"  {i + 1}. **{c['name']}** ({c['party']}): {c['votes']:,} votes (**{c['pct']:.2f}%**)"
            for i, c in enumerate(standings)
        )
        margin = (
            standings[0]["votes"] - standings[1]["votes"] if len(standings) >= 2 else standings[0]["votes"]
        )
        extra = ""
        if a138:
            extra = (
                f"\n- **Article 138(4) Check:** {a138['counties_over_25_pct']}/47 counties >=25% "
                f"(needs 24) & leader at {a138['leader_pct']:.2f}% (needs >50%)."
            )
        return (
            f"**Decision 2027 — {seat} Counting Intelligence ({scope})**\n"
            f"- **Transmitted Tallies:** {st['transmitted']:,} / {st['total']:,} stations ({st['transmitted_pct']:.2f}%)\n"
            f"- **Votes Counted:** {ct['total_votes_cast']:,} cast ({ct['valid_votes']:,} valid | "
            f"{ct['rejected_votes']:,} rejected [{ct['rejected_pct']:.2f}%])\n"
            f"- **Live Standings (Lead Margin: {margin:,}):**\n{top_lines}{extra}"
        )

    return (
        f"**Decision 2027 — {seat} Counting Command Ready ({scope})**\n"
        f"- **Stations Monitored:** {st['total']:,} polling streams ({vt['registered_voters']:,} registered voters, max 700/station).\n"
        f"- **Transmitted Tallies:** 0 verified statutory forms received for {seat} yet.\n"
        f"Use the Counting Portal to record & transmit statutory forms (or trigger a live simulation batch) to analyze real-time standings and Article 138 math."
    )


def analyze_election_query(
    db: Session,
    *,
    message: str,
    mode: str = "counting",
    seat: SeatType = SeatType.PRESIDENTIAL,
    county_id: Optional[int] = None,
    constituency_id: Optional[int] = None,
) -> dict[str, Any]:
    """Run Gemini AI Electoral Analyst (or live-DB-grounded fallback) and return structured reply."""
    resolved_mode = "voting" if str(mode).lower() == "voting" else "counting"
    ctx = _build_live_context(
        db,
        mode=resolved_mode,
        seat=seat,
        county_id=county_id,
        constituency_id=constituency_id,
    )

    model_used = "decision2027-grounded-analyst"
    reply_text: Optional[str] = None

    if settings.GEMINI_API_KEY:
        try:
            from google import genai

            client = genai.Client(api_key=settings.GEMINI_API_KEY)
            system_instruction = (
                "You are the Decision 2027 — Elections Control HQ AI Electoral Analyst for Kenya's "
                "August 10, 2027 General Election. Ground EVERY figure strictly in the provided LIVE_TELEMETRY JSON. "
                "Never invent vote totals or station counts. Highlight Article 138(4) (50%+1 and >=25% in >=24 counties) "
                "when discussing Presidential tallies, KIEMS biometric vs manual ratios in Voting Mode, and IEBC hard caps "
                "(<=700 voters/station, <=27,000,000 national register). Keep responses concise, structured, and executive."
            )
            prompt = (
                f"{system_instruction}\n\n"
                f"LIVE_TELEMETRY:\n{json.dumps(ctx, ensure_ascii=True)}\n\n"
                f"USER QUESTION: {message.strip()}"
            )
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
            )
            text = getattr(response, "text", None)
            if text and text.strip():
                reply_text = text.strip()
                model_used = "gemini-2.5-flash"
        except Exception as exc:
            logger.warning("Gemini API call failed, falling back to live-DB analyst: %s", exc)

    if not reply_text:
        reply_text = _generate_local_analysis(message, ctx)

    return {
        "reply": reply_text,
        "model": model_used,
        "mode": resolved_mode,
        "seat": seat.value,
        "timestamp": utcnow().isoformat(),
    }
