"""Live Electoral Simulation Engine for Decision 2027 — Voting Mode & Counting Mode."""

from __future__ import annotations

import hashlib
import logging
import random
import threading
import time
from typing import Any, Optional

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.config import FORM_TYPE_BY_SEAT, MAX_NATIONAL_REGISTERED_VOTERS, MAX_VOTERS_PER_STATION
from app.database import SessionLocal
from app.models import (
    Candidate,
    County,
    PollingStation,
    SeatType,
    StationStatus,
    User,
    UserRole,
    VoteTally,
    VotingRecord,
    VotingStationStatus,
    utcnow,
)
from app.security import compute_tally_signature

logger = logging.getLogger(__name__)

# Authentic Kenyan Election Day hourly turnout weights (06:00 -> 17:00 EAT)
HOURLY_TURNOUT_WEIGHTS: dict[int, float] = {
    6: 0.045,
    7: 0.095,
    8: 0.125,
    9: 0.125,
    10: 0.110,
    11: 0.095,
    12: 0.080,
    13: 0.075,
    14: 0.080,
    15: 0.075,
    16: 0.055,
    17: 0.040,
}

# County-level deterministic competitiveness baselines (candidate_1_share, candidate_2_share)
# Used purely for realistic regional variation in simulation mode while remaining non-biased overall.
def _county_baseline_shares(county_code: str, seat_value: str) -> tuple[float, float, float]:
    """Return realistic regional candidate shares (c1, c2, c3) summing to 1.0."""
    digest = hashlib.sha256(f"d2027:{county_code}:{seat_value}".encode("utf-8")).digest()
    u1 = digest[0] / 255.0
    u2 = digest[1] / 255.0
    if seat_value == "presidential":
        # Create authentic regional strongholds + battlegrounds across 47 counties
        c1 = 0.24 + (u1 * 0.50)  # 24%..74%
        others = 0.015 + (u2 * 0.045)  # 1.5%..6.0%
        c2 = max(0.05, 1.0 - c1 - others)
    else:
        c1 = 0.30 + (u1 * 0.36)
        others = 0.03 + (u2 * 0.08)
        c2 = max(0.08, 1.0 - c1 - others)
    total = c1 + c2 + others
    return c1 / total, c2 / total, others / total


class ElectionSimulationEngine:
    """Thread-safe controller for realistic Voting Mode & Counting Mode live telemetry."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._running: bool = False
        self._mode: str = "voting"
        self._speed: float = 1.0
        self._current_hour: int = 6
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "mode": self._mode,
                "speed": self._speed,
                "current_hour": self._current_hour,
            }

    def stop_background(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def _ensure_worker_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._background_loop,
            name="decision2027-sim-worker",
            daemon=True,
        )
        self._thread.start()

    def _background_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                running = self._running
                mode = self._mode
                speed = self._speed
                hour = self._current_hour
            if not running:
                break

            try:
                db = SessionLocal()
                try:
                    if mode == "voting":
                        affected = self.trigger_voting_hour(db, hour_slot=hour, batch_size=120)
                        if affected == 0 and hour < 17:
                            with self._lock:
                                self._current_hour = min(17, self._current_hour + 1)
                        elif affected == 0 and hour >= 17:
                            with self._lock:
                                self._mode = "counting"
                    else:
                        affected = self.trigger_counting_batch(db, batch_size=100, seat=None)
                        if affected == 0:
                            with self._lock:
                                self._running = False
                            break
                finally:
                    db.close()
            except Exception as exc:  # pragma: no cover - defensive background guard
                logger.warning("Simulation worker tick failed: %s", exc)
                time.sleep(2.0)

            interval = max(0.6, 2.5 / max(0.25, speed))
            if self._stop_event.wait(timeout=interval):
                break

    def _resolve_actor_id(self, db: Session, actor: Optional[User]) -> int:
        if actor is not None:
            return actor.id
        nca = db.execute(
            select(User.id).where(User.role == UserRole.NCA).order_by(User.id.asc()).limit(1)
        ).scalar_one_or_none()
        if nca is not None:
            return int(nca)
        any_user = db.execute(select(User.id).order_by(User.id.asc()).limit(1)).scalar_one_or_none()
        if any_user is None:
            raise RuntimeError("No users found in database to attribute simulation records.")
        return int(any_user)

    def _select_diverse_stations(
        self,
        db: Session,
        *,
        exclude_station_ids_subq: Any,
        batch_size: int,
    ) -> list[PollingStation]:
        """Select a geographically balanced sample across counties so all 47 counties update."""
        counties = db.execute(select(County.id).order_by(County.code.asc())).scalars().all()
        if not counties:
            return []

        per_county = max(1, (batch_size + len(counties) - 1) // len(counties))
        picked: list[PollingStation] = []
        # Shuffle county order for natural streaming diversity
        county_ids = list(counties)
        random.shuffle(county_ids)

        for cid in county_ids:
            if len(picked) >= batch_size:
                break
            rows = (
                db.execute(
                    select(PollingStation)
                    .where(
                        PollingStation.county_id == cid,
                        PollingStation.id.not_in(exclude_station_ids_subq),
                    )
                    .order_by(PollingStation.id.asc())
                    .limit(min(per_county, batch_size - len(picked)))
                )
                .scalars()
                .all()
            )
            picked.extend(rows)

        if len(picked) < batch_size:
            already_ids = {s.id for s in picked}
            extra = (
                db.execute(
                    select(PollingStation)
                    .where(PollingStation.id.not_in(exclude_station_ids_subq))
                    .order_by(PollingStation.id.asc())
                    .limit((batch_size - len(picked)) + len(already_ids))
                )
                .scalars()
                .all()
            )
            for st in extra:
                if st.id not in already_ids and len(picked) < batch_size:
                    picked.append(st)
                    already_ids.add(st.id)

        return picked

    def trigger_voting_hour(
        self,
        db: Session,
        *,
        hour_slot: Optional[int] = None,
        batch_size: int = 200,
        actor: Optional[User] = None,
    ) -> int:
        """Generate realistic hourly voting increments (92% biometric / 8% manual) honoring <=700 & <=27M."""
        with self._lock:
            target_hour = int(hour_slot) if hour_slot is not None else self._current_hour
            target_hour = max(6, min(17, target_hour))
            self._current_hour = target_hour

        batch_size = max(1, min(2000, int(batch_size)))
        actor_id = self._resolve_actor_id(db, actor)

        already_subq = select(VotingRecord.station_id).where(VotingRecord.hour_slot == target_hour)
        stations = self._select_diverse_stations(
            db, exclude_station_ids_subq=already_subq, batch_size=batch_size
        )
        if not stations:
            return 0

        station_ids = [s.id for s in stations]
        cum_rows = db.execute(
            select(VotingRecord.station_id, func.coalesce(func.sum(VotingRecord.total_voted), 0))
            .where(VotingRecord.station_id.in_(station_ids))
            .group_by(VotingRecord.station_id)
        ).all()
        cum_map = {int(sid): int(tot) for sid, tot in cum_rows}

        national_total = int(
            db.execute(select(func.coalesce(func.sum(VotingRecord.total_voted), 0))).scalar_one()
        )
        national_headroom = max(0, MAX_NATIONAL_REGISTERED_VOTERS - national_total)

        weight = HOURLY_TURNOUT_WEIGHTS.get(target_hour, 0.08)
        now = utcnow()
        status_enum = (
            VotingStationStatus.CLOSED if target_hour >= 17 else VotingStationStatus.OPEN
        )

        created = 0
        for st in stations:
            if national_headroom <= 0:
                break
            cap = min(int(st.registered_voters), MAX_VOTERS_PER_STATION)
            existing = cum_map.get(st.id, 0)
            remaining = max(0, cap - existing)

            if remaining == 0:
                total_voted = 0
            else:
                target_final_turnout = random.uniform(0.62, 0.78)
                expected_inc = max(1, int(round(cap * target_final_turnout * weight * random.uniform(0.85, 1.15))))
                total_voted = min(expected_inc, remaining, national_headroom)

            if total_voted > 0:
                bio_ratio = random.uniform(0.895, 0.945)
                biometric = min(total_voted, max(0, int(round(total_voted * bio_ratio))))
                manual = total_voted - biometric
            else:
                biometric = 0
                manual = 0

            record = VotingRecord(
                station_id=st.id,
                hour_slot=target_hour,
                biometric_identified=biometric,
                manual_identified=manual,
                total_voted=total_voted,
                station_status=status_enum,
                submitted_by=actor_id,
                created_at=now,
                updated_at=now,
            )
            db.add(record)

            if status_enum == VotingStationStatus.OPEN:
                st.is_open = True
                if st.opened_at is None:
                    st.opened_at = now
                st.closed_at = None
            else:
                st.is_open = False
                if st.opened_at is None:
                    st.opened_at = now
                st.closed_at = now

            national_headroom -= total_voted
            created += 1

        if created > 0:
            db.commit()
        return created

    def trigger_counting_batch(
        self,
        db: Session,
        *,
        batch_size: int = 150,
        seat: Optional[str] = None,
        actor: Optional[User] = None,
    ) -> int:
        """Generate & transmit realistic vote tallies across seats honoring <=700/station & <=27M/seat."""
        batch_size = max(1, min(1000, int(batch_size)))
        actor_id = self._resolve_actor_id(db, actor)

        if seat and seat != "all":
            target_seats = [SeatType(seat)]
        else:
            target_seats = [
                SeatType.PRESIDENTIAL,
                SeatType.GOVERNOR,
                SeatType.WOMEN_REP,
                SeatType.SENATOR,
                SeatType.MP,
            ]

        primary_seat = target_seats[0]
        already_subq = select(VoteTally.station_id).where(VoteTally.seat_type == primary_seat)
        stations = self._select_diverse_stations(
            db, exclude_station_ids_subq=already_subq, batch_size=batch_size
        )
        if not stations:
            return 0

        # Preload county codes + candidate lookup caches for speed
        county_ids = {s.county_id for s in stations}
        const_ids = {s.constituency_id for s in stations}

        county_codes = {
            c.id: c.code
            for c in db.execute(select(County).where(County.id.in_(county_ids))).scalars().all()
        }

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
        county_cands: dict[tuple[SeatType, int], list[Candidate]] = {}
        for stype in (SeatType.GOVERNOR, SeatType.WOMEN_REP, SeatType.SENATOR):
            if stype not in target_seats:
                continue
            rows = (
                db.execute(
                    select(Candidate)
                    .where(Candidate.seat_type == stype, Candidate.county_id.in_(county_ids))
                    .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
                )
                .scalars()
                .all()
            )
            for c in rows:
                if c.county_id is not None:
                    bucket = county_cands.setdefault((stype, c.county_id), [])
                    if len(bucket) < 3:
                        bucket.append(c)

        mp_cands: dict[int, list[Candidate]] = {}
        if SeatType.MP in target_seats:
            rows = (
                db.execute(
                    select(Candidate)
                    .where(Candidate.seat_type == SeatType.MP, Candidate.constituency_id.in_(const_ids))
                    .order_by(Candidate.is_others.asc(), Candidate.incumbent.desc(), Candidate.id.asc())
                )
                .scalars()
                .all()
            )
            for c in rows:
                if c.constituency_id is not None:
                    bucket = mp_cands.setdefault(c.constituency_id, [])
                    if len(bucket) < 3:
                        bucket.append(c)

        # Preload existing tallies for these stations so we never violate uniqueness
        st_ids = [s.id for s in stations]
        existing_pairs = set(
            db.execute(
                select(VoteTally.station_id, VoteTally.seat_type).where(
                    VoteTally.station_id.in_(st_ids)
                )
            ).all()
        )

        # National headroom per seat
        seat_headroom: dict[SeatType, int] = {}
        for stype in target_seats:
            curr_total = int(
                db.execute(
                    select(func.coalesce(func.sum(VoteTally.total_votes_cast), 0)).where(
                        VoteTally.seat_type == stype
                    )
                ).scalar_one()
            )
            seat_headroom[stype] = max(0, MAX_NATIONAL_REGISTERED_VOTERS - curr_total)

        now = utcnow()
        stations_affected = 0

        for st in stations:
            cap = min(int(st.registered_voters), MAX_VOTERS_PER_STATION)
            base_turnout = random.uniform(0.58, 0.78)
            ccode = county_codes.get(st.county_id, "001")
            any_added = False

            for stype in target_seats:
                if (st.id, stype) in existing_pairs:
                    continue
                headroom = seat_headroom.get(stype, 0)
                if headroom <= 0:
                    continue

                if stype == SeatType.PRESIDENTIAL:
                    cands = pres_cands
                elif stype == SeatType.MP:
                    cands = mp_cands.get(st.constituency_id, [])
                else:
                    cands = county_cands.get((stype, st.county_id), [])

                if not cands:
                    continue

                total_cast = min(cap, headroom, max(1, int(round(cap * base_turnout * random.uniform(0.96, 1.04)))))
                rejected = min(total_cast, max(0, int(round(total_cast * random.uniform(0.008, 0.022)))))
                valid = total_cast - rejected

                b1, b2, b3 = _county_baseline_shares(ccode, stype.value)
                # Station-level organic jitter
                s1 = max(0.05, b1 + random.uniform(-0.08, 0.08))
                s2 = max(0.05, b2 + random.uniform(-0.08, 0.08))
                s3 = max(0.01, b3 + random.uniform(-0.015, 0.02))
                s_sum = s1 + s2 + s3
                c1_v = int(round(valid * (s1 / s_sum)))
                c2_v = int(round(valid * (s2 / s_sum)))
                c1_v = min(valid, max(0, c1_v))
                c2_v = min(valid - c1_v, max(0, c2_v))
                c3_v = max(0, valid - c1_v - c2_v)

                # Safety guard
                assert c1_v + c2_v + c3_v + rejected == total_cast
                assert total_cast <= cap <= MAX_VOTERS_PER_STATION

                sig = compute_tally_signature(
                    station_code=st.station_code,
                    seat_type=stype.value,
                    c1_votes=c1_v,
                    c2_votes=c2_v,
                    c3_votes=c3_v,
                    rejected_votes=rejected,
                    total_votes_cast=total_cast,
                    transmitted_by=actor_id,
                    transmitted_at=now,
                )

                tally = VoteTally(
                    station_id=st.id,
                    seat_type=stype,
                    candidate_1_id=cands[0].id if len(cands) > 0 else None,
                    candidate_1_votes=c1_v,
                    candidate_2_id=cands[1].id if len(cands) > 1 else None,
                    candidate_2_votes=c2_v,
                    candidate_3_id=cands[2].id if len(cands) > 2 else None,
                    candidate_3_votes=c3_v,
                    rejected_votes=rejected,
                    total_votes_cast=total_cast,
                    is_transmitted=True,
                    transmitted_at=now,
                    transmitted_by=actor_id,
                    digital_signature=sig,
                    form_type=FORM_TYPE_BY_SEAT[stype.value],
                    submitted_by=actor_id,
                    created_at=now,
                    updated_at=now,
                )
                db.add(tally)
                seat_headroom[stype] -= total_cast
                any_added = True

            if any_added:
                st.status = StationStatus.VERIFIED
                if st.opened_at is None:
                    st.opened_at = now
                if st.closed_at is None:
                    st.closed_at = now
                st.is_open = False
                stations_affected += 1

        if stations_affected > 0:
            db.commit()
        return stations_affected

    def reset_simulation(self, db: Session) -> dict[str, Any]:
        """Pause background thread and clear voting records & tallies cleanly."""
        self.stop_background()
        with self._lock:
            self._current_hour = 6
            self._running = False

        # Unlink form uploads before deleting tallies
        from app.models import FormUpload

        db.execute(update(FormUpload).values(tally_id=None))
        del_tallies = db.execute(delete(VoteTally)).rowcount or 0
        del_voting = db.execute(delete(VotingRecord)).rowcount or 0
        db.execute(
            update(PollingStation).values(
                is_open=False,
                opened_at=None,
                closed_at=None,
                status=StationStatus.PENDING,
            )
        )
        db.commit()
        return {
            "deleted_voting_records": int(del_voting),
            "deleted_vote_tallies": int(del_tallies),
        }

    def control(
        self,
        db: Session,
        *,
        action: str,
        mode: Optional[str] = None,
        speed: Optional[float] = None,
        hour_slot: Optional[int] = None,
        batch_size: Optional[int] = None,
        seat: Optional[str] = None,
        actor: Optional[User] = None,
    ) -> dict[str, Any]:
        """Handle simulation control commands cleanly."""
        act = action.strip().lower()
        affected = 0
        message = ""

        if mode in ("voting", "counting"):
            with self._lock:
                self._mode = mode

        if speed is not None:
            with self._lock:
                self._speed = max(0.25, min(10.0, float(speed)))

        if act == "start":
            with self._lock:
                self._running = True
                self._ensure_worker_thread()
            message = f"Live simulation started in {self._mode.upper()} mode at {self._speed}x speed."
        elif act == "pause":
            self.stop_background()
            message = "Live simulation paused."
        elif act == "resume":
            with self._lock:
                self._running = True
                self._ensure_worker_thread()
            message = f"Live simulation resumed in {self._mode.upper()} mode."
        elif act == "speed":
            message = f"Simulation speed updated to {self._speed}x."
        elif act == "trigger_voting_hour":
            hr = hour_slot if hour_slot is not None else self._current_hour
            affected = self.trigger_voting_hour(
                db,
                hour_slot=hr,
                batch_size=batch_size or 250,
                actor=actor,
            )
            with self._lock:
                if hour_slot is None and self._current_hour < 17:
                    self._current_hour += 1
            message = f"Simulated {affected:,} station voting updates for {hr:02d}:00 EAT."
        elif act == "trigger_counting_batch":
            affected = self.trigger_counting_batch(
                db,
                batch_size=batch_size or 200,
                seat=seat,
                actor=actor,
            )
            message = f"Simulated & transmitted tallies for {affected:,} polling stations."
        elif act == "reset":
            res = self.reset_simulation(db)
            affected = res["deleted_voting_records"] + res["deleted_vote_tallies"]
            message = (
                f"Simulation reset: cleared {res['deleted_voting_records']:,} voting records "
                f"and {res['deleted_vote_tallies']:,} vote tallies."
            )
        else:
            raise ValueError(f"Unsupported simulation action: {action}")

        state = self.get_state()
        return {
            "status": "ok",
            "action": act,
            "affected_stations": affected,
            "message": message,
            **state,
        }


simulation_engine = ElectionSimulationEngine()
