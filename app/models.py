"""SQLAlchemy 2.0 ORM models and DB-level integrity constraints for Decision 2027."""

from __future__ import annotations

import enum
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.config import MAX_VOTERS_PER_STATION
from app.database import Base


def utcnow() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(timezone.utc)


class UserRole(str, enum.Enum):
    """Electoral RBAC Designations."""

    PA = "PA"        # Party Agent (Polling Station)
    CPA1 = "CPA1"    # Constituency Party Agent
    CPA2 = "CPA2"    # County Party Agent
    NCA = "NCA"      # National Centre Agent / Control Centre Administrator


class SeatType(str, enum.Enum):
    """Five elective seats contested in Kenya's General Election."""

    PRESIDENTIAL = "presidential"
    GOVERNOR = "governor"
    WOMEN_REP = "women_rep"
    SENATOR = "senator"
    MP = "mp"


class StationStatus(str, enum.Enum):
    """Polling station transmission/verification lifecycle status."""

    PENDING = "pending"
    UPLOADED = "uploaded"
    VERIFIED = "verified"


class VotingStationStatus(str, enum.Enum):
    """Operational voting status recorded during polling hours (06:00-17:00)."""

    OPEN = "open"
    CLOSED = "closed"


def _str_enum(enum_cls: type[enum.Enum], name: str) -> SAEnum:
    """Create a portable Enum column compatible with SQLite and PostgreSQL."""
    return SAEnum(
        enum_cls,
        values_callable=lambda obj: [e.value for e in obj],
        native_enum=False,
        validate_strings=True,
        name=name,
        length=24,
    )


class County(Base):
    __tablename__ = "counties"
    __table_args__ = (
        CheckConstraint("registered_voters >= 0", name="ck_counties_reg_nonneg"),
        CheckConstraint("total_stations >= 0", name="ck_counties_stations_nonneg"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    registered_voters: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_stations: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    constituencies: Mapped[list[Constituency]] = relationship(back_populates="county")
    wards: Mapped[list[Ward]] = relationship(back_populates="county")
    polling_stations: Mapped[list[PollingStation]] = relationship(back_populates="county")
    candidates: Mapped[list[Candidate]] = relationship(back_populates="county")


class Constituency(Base):
    __tablename__ = "constituencies"
    __table_args__ = (
        CheckConstraint("registered_voters >= 0", name="ck_constituencies_reg_nonneg"),
        CheckConstraint("total_stations >= 0", name="ck_constituencies_stations_nonneg"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    county_id: Mapped[int] = mapped_column(ForeignKey("counties.id"), nullable=False, index=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    registered_voters: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_stations: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    county: Mapped[County] = relationship(back_populates="constituencies")
    wards: Mapped[list[Ward]] = relationship(back_populates="constituency")
    polling_stations: Mapped[list[PollingStation]] = relationship(back_populates="constituency")
    candidates: Mapped[list[Candidate]] = relationship(back_populates="constituency")


class Ward(Base):
    __tablename__ = "wards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(24), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    constituency_id: Mapped[int] = mapped_column(ForeignKey("constituencies.id"), nullable=False, index=True)
    county_id: Mapped[int] = mapped_column(ForeignKey("counties.id"), nullable=False, index=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)

    constituency: Mapped[Constituency] = relationship(back_populates="wards")
    county: Mapped[County] = relationship(back_populates="wards")
    polling_stations: Mapped[list[PollingStation]] = relationship(back_populates="ward")


class PollingStation(Base):
    __tablename__ = "polling_stations"
    __table_args__ = (
        CheckConstraint(
            f"registered_voters >= 1 AND registered_voters <= {MAX_VOTERS_PER_STATION}",
            name="ck_polling_stations_registered_voters_cap",
        ),
        Index("ix_stations_county_const_status", "county_id", "constituency_id", "status"),
        Index("ix_stations_lat_lng", "lat", "lng"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    station_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    ward_id: Mapped[Optional[int]] = mapped_column(ForeignKey("wards.id"), nullable=True, index=True)
    constituency_id: Mapped[int] = mapped_column(ForeignKey("constituencies.id"), nullable=False, index=True)
    county_id: Mapped[int] = mapped_column(ForeignKey("counties.id"), nullable=False, index=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    registered_voters: Mapped[int] = mapped_column(Integer, nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    opened_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    po_name: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    po_id_number: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    status: Mapped[StationStatus] = mapped_column(
        _str_enum(StationStatus, "station_status_enum"),
        nullable=False,
        default=StationStatus.PENDING,
        index=True,
    )

    ward: Mapped[Optional[Ward]] = relationship(back_populates="polling_stations")
    constituency: Mapped[Constituency] = relationship(back_populates="polling_stations")
    county: Mapped[County] = relationship(back_populates="polling_stations")
    voting_records: Mapped[list[VotingRecord]] = relationship(back_populates="station")
    vote_tallies: Mapped[list[VoteTally]] = relationship(back_populates="station")
    form_uploads: Mapped[list[FormUpload]] = relationship(back_populates="station")


class Candidate(Base):
    __tablename__ = "candidates"
    __table_args__ = (
        Index("ix_candidates_seat_county_const", "seat_type", "county_id", "constituency_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    seat_type: Mapped[SeatType] = mapped_column(
        _str_enum(SeatType, "seat_type_enum"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(180), nullable=False)
    party: Mapped[str] = mapped_column(String(120), nullable=False)
    party_color: Mapped[str] = mapped_column(String(24), nullable=False, default="#64748b")
    avatar_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    county_id: Mapped[Optional[int]] = mapped_column(ForeignKey("counties.id"), nullable=True, index=True)
    constituency_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("constituencies.id"), nullable=True, index=True
    )
    is_others: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    running_mate: Mapped[Optional[str]] = mapped_column(String(180), nullable=True)
    bio: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    incumbent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    county: Mapped[Optional[County]] = relationship(back_populates="candidates")
    constituency: Mapped[Optional[Constituency]] = relationship(back_populates="candidates")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(180), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        _str_enum(UserRole, "user_role_enum"),
        nullable=False,
        index=True,
    )
    county_id: Mapped[Optional[int]] = mapped_column(ForeignKey("counties.id"), nullable=True, index=True)
    constituency_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("constituencies.id"), nullable=True, index=True
    )
    station_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("polling_stations.id"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    county: Mapped[Optional[County]] = relationship()
    constituency: Mapped[Optional[Constituency]] = relationship()
    station: Mapped[Optional[PollingStation]] = relationship()


class VotingRecord(Base):
    __tablename__ = "voting_records"
    __table_args__ = (
        CheckConstraint("hour_slot >= 6 AND hour_slot <= 17", name="ck_voting_records_hour_slot"),
        CheckConstraint("biometric_identified >= 0", name="ck_voting_records_biometric_nonneg"),
        CheckConstraint("manual_identified >= 0", name="ck_voting_records_manual_nonneg"),
        CheckConstraint(
            f"total_voted >= 0 AND total_voted <= {MAX_VOTERS_PER_STATION} "
            "AND total_voted = biometric_identified + manual_identified",
            name="ck_voting_records_total_cap_and_sum",
        ),
        Index("ix_voting_records_station_hour", "station_id", "hour_slot"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("polling_stations.id"), nullable=False, index=True)
    hour_slot: Mapped[int] = mapped_column(Integer, nullable=False)
    biometric_identified: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    manual_identified: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_voted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    station_status: Mapped[VotingStationStatus] = mapped_column(
        _str_enum(VotingStationStatus, "voting_station_status_enum"),
        nullable=False,
        default=VotingStationStatus.OPEN,
    )
    submitted_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    station: Mapped[PollingStation] = relationship(back_populates="voting_records")
    submitter: Mapped[User] = relationship(foreign_keys=[submitted_by])
    updater: Mapped[Optional[User]] = relationship(foreign_keys=[updated_by])


class VoteTally(Base):
    __tablename__ = "vote_tallies"
    __table_args__ = (
        CheckConstraint("candidate_1_votes >= 0", name="ck_vote_tallies_c1_nonneg"),
        CheckConstraint("candidate_2_votes >= 0", name="ck_vote_tallies_c2_nonneg"),
        CheckConstraint("candidate_3_votes >= 0", name="ck_vote_tallies_c3_nonneg"),
        CheckConstraint("rejected_votes >= 0", name="ck_vote_tallies_rejected_nonneg"),
        CheckConstraint(
            f"total_votes_cast >= 0 AND total_votes_cast <= {MAX_VOTERS_PER_STATION} "
            "AND total_votes_cast = candidate_1_votes + candidate_2_votes + candidate_3_votes + rejected_votes",
            name="ck_vote_tallies_total_cap_and_sum",
        ),
        Index("ix_vote_tallies_station_seat_tx", "station_id", "seat_type", "is_transmitted"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("polling_stations.id"), nullable=False, index=True)
    seat_type: Mapped[SeatType] = mapped_column(
        _str_enum(SeatType, "tally_seat_type_enum"),
        nullable=False,
        index=True,
    )
    candidate_1_id: Mapped[Optional[int]] = mapped_column(ForeignKey("candidates.id"), nullable=True)
    candidate_1_votes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    candidate_2_id: Mapped[Optional[int]] = mapped_column(ForeignKey("candidates.id"), nullable=True)
    candidate_2_votes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    candidate_3_id: Mapped[Optional[int]] = mapped_column(ForeignKey("candidates.id"), nullable=True)
    candidate_3_votes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_votes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_votes_cast: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_transmitted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    transmitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    transmitted_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    digital_signature: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    form_type: Mapped[str] = mapped_column(String(32), nullable=False, default="Form 34A")
    submitted_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    station: Mapped[PollingStation] = relationship(back_populates="vote_tallies")
    candidate_1: Mapped[Optional[Candidate]] = relationship(foreign_keys=[candidate_1_id])
    candidate_2: Mapped[Optional[Candidate]] = relationship(foreign_keys=[candidate_2_id])
    candidate_3: Mapped[Optional[Candidate]] = relationship(foreign_keys=[candidate_3_id])
    submitter: Mapped[User] = relationship(foreign_keys=[submitted_by])
    transmitter: Mapped[Optional[User]] = relationship(foreign_keys=[transmitted_by])
    form_uploads: Mapped[list[FormUpload]] = relationship(back_populates="tally")


class FormUpload(Base):
    __tablename__ = "form_uploads"
    __table_args__ = (
        CheckConstraint("file_size > 0 AND file_size <= 5242880", name="ck_form_uploads_size_cap"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("polling_stations.id"), nullable=False, index=True)
    seat_type: Mapped[SeatType] = mapped_column(
        _str_enum(SeatType, "upload_seat_type_enum"),
        nullable=False,
        default=SeatType.PRESIDENTIAL,
        index=True,
    )
    tally_id: Mapped[Optional[int]] = mapped_column(ForeignKey("vote_tallies.id"), nullable=True, index=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    station: Mapped[PollingStation] = relationship(back_populates="form_uploads")
    tally: Mapped[Optional[VoteTally]] = relationship(back_populates="form_uploads")
    uploader: Mapped[User] = relationship(foreign_keys=[uploaded_by])


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    actor_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    actor_username: Mapped[str] = mapped_column(String(80), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resource_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    station_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    actor: Mapped[Optional[User]] = relationship()
