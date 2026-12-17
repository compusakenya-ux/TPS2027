"""Shared pytest fixtures for Decision 2027 QA suites.

API tests (security/RBAC + E2E) run against an ISOLATED temporary SQLite database
and an isolated uploads directory, so they never touch the seeded production DB.
The data-integrity suite reads the production DB directly via sqlite3 (see
``PROD_DB_PATH``) and does not depend on these fixtures.

IMPORTANT: environment variables MUST be set before any ``app.*`` import because
``app.config.settings`` is a frozen dataclass evaluated at import time.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Iterator

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROD_DB_PATH = PROJECT_ROOT / "data" / "decision2027.db"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# ---------------------------------------------------------------------------
# Isolated test environment (set BEFORE importing app.*)
# ---------------------------------------------------------------------------
_TEST_TMP = Path(tempfile.mkdtemp(prefix="d2027_qa_"))
_TEST_DB = _TEST_TMP / "test_decision2027.db"
_TEST_UPLOADS = _TEST_TMP / "uploads"
_TEST_UPLOADS.mkdir(parents=True, exist_ok=True)

os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB.as_posix()}"
os.environ["UPLOAD_DIR"] = str(_TEST_UPLOADS)
os.environ["ENVIRONMENT"] = "test"
os.environ["SECRET_KEY"] = "qa-test-secret-key-" + "x" * 48
os.environ["GEMINI_API_KEY"] = ""  # force deterministic offline AI fallback
os.environ["COOKIE_SECURE"] = "false"
os.environ.setdefault("DECISION2027_SKIP_SEED_IMPORT", "1")

TEST_DB_PATH = _TEST_DB
TEST_UPLOADS_DIR = _TEST_UPLOADS

ROLES = ("PA", "CPA1", "CPA2", "NCA")

# Minimal valid file payloads (magic bytes + padding to >= 12 bytes)
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 64
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"\x00" * 64
PDF_BYTES = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
EXE_BYTES = b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff" + b"\x00" * 64


def _build_geography(db) -> dict[str, Any]:
    """Insert a deterministic mini-geography: 2 counties, 3 constituencies, 8 stations + candidates."""
    from app.models import (
        Candidate,
        Constituency,
        County,
        PollingStation,
        SeatType,
        Ward,
    )

    nairobi = County(code="047", name="Nairobi City", lat=-1.2864, lng=36.8172, registered_voters=0, total_stations=0)
    mombasa = County(code="001", name="Mombasa", lat=-4.0435, lng=39.6682, registered_voters=0, total_stations=0)
    db.add_all([nairobi, mombasa])
    db.flush()

    westlands = Constituency(code="274", name="Westlands", county_id=nairobi.id, lat=-1.2676, lng=36.8108)
    langata = Constituency(code="281", name="Lang'ata", county_id=nairobi.id, lat=-1.3621, lng=36.7489)
    mvita = Constituency(code="006", name="Mvita", county_id=mombasa.id, lat=-4.0547, lng=39.6636)
    db.add_all([westlands, langata, mvita])
    db.flush()

    w1 = Ward(code="QA-W1", name="Parklands/Highridge", constituency_id=westlands.id, county_id=nairobi.id, lat=-1.26, lng=36.81)
    w2 = Ward(code="QA-W2", name="Karen", constituency_id=langata.id, county_id=nairobi.id, lat=-1.32, lng=36.71)
    w3 = Ward(code="QA-W3", name="Majengo", constituency_id=mvita.id, county_id=mombasa.id, lat=-4.05, lng=39.66)
    db.add_all([w1, w2, w3])
    db.flush()

    station_specs = [
        # (code, name, ward, constituency, county, registered)
        ("047274QA0001", "Parklands Primary School - Stream 01", w1, westlands, nairobi, 700),
        ("047274QA0002", "Parklands Primary School - Stream 02", w1, westlands, nairobi, 650),
        ("047274QA0003", "Highridge Primary School", w1, westlands, nairobi, 400),
        ("047274QA0004", "Westlands Primary School", w1, westlands, nairobi, 600),
        ("047281QA0001", "Karen C Primary School", w2, langata, nairobi, 500),
        ("047281QA0002", "Langata West Primary School", w2, langata, nairobi, 300),
        ("001006QA0001", "Majengo Primary School", w3, mvita, mombasa, 550),
        ("001006QA0002", "Mvita Primary School", w3, mvita, mombasa, 120),
    ]
    stations = []
    for code, name, ward, const, county, reg in station_specs:
        st = PollingStation(
            station_code=code,
            name=name,
            ward_id=ward.id,
            constituency_id=const.id,
            county_id=county.id,
            lat=ward.lat,
            lng=ward.lng,
            registered_voters=reg,
        )
        stations.append(st)
    db.add_all(stations)
    db.flush()

    for county in (nairobi, mombasa):
        regs = [s.registered_voters for s in stations if s.county_id == county.id]
        county.registered_voters = sum(regs)
        county.total_stations = len(regs)
    for const in (westlands, langata, mvita):
        regs = [s.registered_voters for s in stations if s.constituency_id == const.id]
        const.registered_voters = sum(regs)
        const.total_stations = len(regs)

    cands: list[Candidate] = [
        Candidate(seat_type=SeatType.PRESIDENTIAL, name="William Samoei Ruto", party="UDA", party_color="#FFD700", incumbent=True),
        Candidate(seat_type=SeatType.PRESIDENTIAL, name="Edwin Watenya Sifuna", party="LLM", party_color="#4169E1"),
        Candidate(seat_type=SeatType.PRESIDENTIAL, name="Others", party="Others", party_color="#64748b", is_others=True),
    ]
    county_seats = {
        SeatType.GOVERNOR: {"047": "Sakaja Johnson Arthur", "001": "Abdulswamad Shariff Nassir"},
        SeatType.SENATOR: {"047": "Edwin Sifuna", "001": "Mohamed Faki"},
        SeatType.WOMEN_REP: {"047": "Esther Passaris", "001": "Zamzam Mohammed"},
    }
    for seat, by_code in county_seats.items():
        for county in (nairobi, mombasa):
            cands += [
                Candidate(seat_type=seat, name=by_code[county.code], party="ODM", county_id=county.id, incumbent=True),
                Candidate(seat_type=seat, name=f"Challenger {seat.value} {county.code}", party="UDA", county_id=county.id),
                Candidate(seat_type=seat, name="Others", party="Others", county_id=county.id, is_others=True),
            ]
    mps = {westlands.id: "Tim Wanyonyi", langata.id: "Jalang'o Felix Odiwuor", mvita.id: "Machele Mohamed Soud"}
    for const in (westlands, langata, mvita):
        cands += [
            Candidate(seat_type=SeatType.MP, name=mps[const.id], party="ODM", county_id=const.county_id, constituency_id=const.id, incumbent=True),
            Candidate(seat_type=SeatType.MP, name=f"Challenger MP {const.code}", party="UDA", county_id=const.county_id, constituency_id=const.id),
            Candidate(seat_type=SeatType.MP, name="Others", party="Others", county_id=const.county_id, constituency_id=const.id, is_others=True),
        ]
    db.add_all(cands)
    db.commit()

    return {
        "counties": {"nairobi": nairobi.id, "mombasa": mombasa.id},
        "constituencies": {"westlands": westlands.id, "langata": langata.id, "mvita": mvita.id},
        "stations": {s.station_code: s.id for s in stations},
        "station_objs": {s.station_code: {"id": s.id, "registered_voters": s.registered_voters,
                                          "county_id": s.county_id, "constituency_id": s.constituency_id}
                         for s in stations},
    }


def _make_user(db, *, username: str, role: str, county_id=None, constituency_id=None, station_id=None):
    from app.models import User, UserRole
    from app.security import hash_password

    user = User(
        username=username,
        email=f"{username}@qa.decision2027.ke",
        full_name=f"QA {username}",
        password_hash=hash_password("QaTest2027!Secure"),
        role=UserRole(role),
        county_id=county_id,
        constituency_id=constituency_id,
        station_id=station_id,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture(scope="session")
def geo() -> dict[str, Any]:
    """Create schema + deterministic geography once per test session."""
    from app.database import SessionLocal, init_db

    init_db()
    db = SessionLocal()
    try:
        data = _build_geography(db)
    finally:
        db.close()
    return data


@pytest.fixture(scope="session")
def app_instance(geo):
    from app.main import app

    return app


@pytest.fixture(scope="session")
def client(app_instance) -> Iterator[Any]:
    """Session TestClient (lifespan/startup executed once)."""
    from fastapi.testclient import TestClient

    with TestClient(app_instance, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture(scope="session")
def users(client, geo) -> dict[str, Any]:
    """QA users bound to known jurisdictions + default demo accounts.

    Keys: PA, CPA1, CPA2, NCA (primary, all in Nairobi/Westlands/station 047274QA0001)
          PA_B (station 047274QA0002), PA_OTHER (Mombasa station),
          CPA1_OTHER (Mvita constituency), CPA2_OTHER (Mombasa county)
    """
    from app.database import SessionLocal
    from app.security import create_access_token, seed_default_users

    st = geo["stations"]
    cons = geo["constituencies"]
    cty = geo["counties"]
    db = SessionLocal()
    try:
        seed_default_users(db)
        specs = {
            "PA": dict(role="PA", station_id=st["047274QA0001"]),
            "PA_B": dict(role="PA", station_id=st["047274QA0002"]),
            "PA_C": dict(role="PA", station_id=st["047274QA0004"]),
            "PA_LANGATA": dict(role="PA", station_id=st["047281QA0001"]),
            "PA_OTHER": dict(role="PA", station_id=st["001006QA0001"]),
            "CPA1": dict(role="CPA1", constituency_id=cons["westlands"], county_id=cty["nairobi"]),
            "CPA1_OTHER": dict(role="CPA1", constituency_id=cons["mvita"], county_id=cty["mombasa"]),
            "CPA2": dict(role="CPA2", county_id=cty["nairobi"]),
            "CPA2_OTHER": dict(role="CPA2", county_id=cty["mombasa"]),
            "NCA": dict(role="NCA"),
        }
        out: dict[str, Any] = {}
        for key, spec in specs.items():
            u = _make_user(db, username=f"qa_{key.lower()}_{uuid.uuid4().hex[:6]}", **spec)
            if spec.get("station_id"):
                from app.models import PollingStation

                s = db.get(PollingStation, spec["station_id"])
                u.constituency_id = s.constituency_id
                u.county_id = s.county_id
                db.commit()
            out[key] = {
                "id": u.id,
                "username": u.username,
                "role": spec["role"],
                "token": create_access_token(u),
            }
        return out
    finally:
        db.close()


def bearer(users: dict[str, Any], key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {users[key]['token']}"}


@pytest.fixture(scope="session")
def auth(users):
    """Return a function mapping role key -> Authorization header dict (Bearer, no cookies)."""

    def _auth(key: str) -> dict[str, str]:
        return bearer(users, key)

    return _auth


@pytest.fixture()
def api(client):
    """Ensure the shared client carries NO cookies so tests are Bearer-only & role-isolated."""
    client.cookies.clear()
    yield client
    client.cookies.clear()


@pytest.fixture()
def db_session():
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    try:
        from app.database import engine

        engine.dispose()
    except Exception:
        pass
    shutil.rmtree(_TEST_TMP, ignore_errors=True)
