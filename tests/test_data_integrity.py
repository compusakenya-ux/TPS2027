"""/goal Data-Integrity suite — verifies the seeded PRODUCTION SQLite database directly.

Reads ``data/decision2027.db`` (built by ``uv run python scripts/import_iebc_data.py``)
using the stdlib ``sqlite3`` driver in read-only mode, independent of the app ORM.
"""

from __future__ import annotations

import re
import sqlite3

import pytest

from conftest import PROD_DB_PATH

KENYA_LAT = (-4.9, 5.2)
KENYA_LNG = (33.9, 41.95)
MAX_PER_STATION = 700
NATIONAL_CAP = 27_000_000

PLACEHOLDER_PATTERNS = [
    r"^\s*(polling\s+)?station\s*#?\s*\d+\s*$",
    r"^\s*ps\s*\d+\s*$",
    r"^\s*(test|dummy|sample|fake|placeholder|unknown|unnamed|tbd|n/?a|null|none)(\s+(station|centre|center|school))?\s*\d*\s*$",
    r"^\s*station\s+[a-z]\s*$",
    r"^\s*\d+\s*$",
]


@pytest.fixture(scope="module")
def prod() -> sqlite3.Connection:
    if not PROD_DB_PATH.exists():
        pytest.fail(f"Production DB missing at {PROD_DB_PATH}. Run: uv run python scripts/import_iebc_data.py")
    conn = sqlite3.connect(f"file:{PROD_DB_PATH.as_posix()}?mode=ro", uri=True)
    yield conn
    conn.close()


def one(conn: sqlite3.Connection, sql: str, params: tuple = ()):
    return conn.execute(sql, params).fetchone()


def scalar(conn: sqlite3.Connection, sql: str, params: tuple = ()):
    return one(conn, sql, params)[0]


# ---------------------------------------------------------------------------
# Geography counts
# ---------------------------------------------------------------------------
def test_exactly_47_counties_with_codes_001_to_047(prod):
    codes = [r[0] for r in prod.execute("SELECT code FROM counties ORDER BY code")]
    assert len(codes) == 47
    assert codes == [f"{i:03d}" for i in range(1, 48)]


def test_county_names_unique_and_nonempty(prod):
    assert scalar(prod, "SELECT COUNT(DISTINCT name) FROM counties WHERE TRIM(name) != ''") == 47
    names = {r[0].lower() for r in prod.execute("SELECT name FROM counties")}
    for expected in ("mombasa", "kisumu", "nakuru", "turkana", "wajir"):
        assert any(expected in n for n in names), f"missing county {expected}"
    assert any("nairobi" in n for n in names)


def test_exactly_290_constituencies(prod):
    assert scalar(prod, "SELECT COUNT(*) FROM constituencies") == 290
    assert scalar(prod, "SELECT COUNT(DISTINCT code) FROM constituencies") == 290
    codes = [r[0] for r in prod.execute("SELECT code FROM constituencies ORDER BY code")]
    assert codes == [f"{i:03d}" for i in range(1, 291)]


def test_every_county_has_constituencies(prod):
    assert scalar(
        prod,
        "SELECT COUNT(*) FROM counties k WHERE NOT EXISTS (SELECT 1 FROM constituencies c WHERE c.county_id = k.id)",
    ) == 0


def test_1450_wards(prod):
    assert scalar(prod, "SELECT COUNT(*) FROM wards") == 1450


# ---------------------------------------------------------------------------
# Polling stations
# ---------------------------------------------------------------------------
def test_at_least_50000_polling_stations(prod):
    n = scalar(prod, "SELECT COUNT(*) FROM polling_stations")
    assert n >= 50_000, n


def test_station_codes_unique(prod):
    assert scalar(prod, "SELECT COUNT(*) FROM polling_stations") == scalar(
        prod, "SELECT COUNT(DISTINCT station_code) FROM polling_stations"
    )


def test_station_names_real_and_nonempty(prod):
    assert scalar(prod, "SELECT COUNT(*) FROM polling_stations WHERE name IS NULL OR LENGTH(TRIM(name)) < 4") == 0
    # every name must contain an alphabetic word (no pure codes/numbers)
    assert scalar(prod, "SELECT COUNT(*) FROM polling_stations WHERE name NOT GLOB '*[A-Za-z][A-Za-z][A-Za-z]*'") == 0
    compiled = [re.compile(p, re.IGNORECASE) for p in PLACEHOLDER_PATTERNS]
    offenders = []
    for (name,) in prod.execute("SELECT name FROM polling_stations"):
        base = re.sub(r"\s*-\s*Stream\s+\d+\s*$", "", name, flags=re.IGNORECASE)
        if any(p.match(base) for p in compiled):
            offenders.append(name)
    assert not offenders, f"placeholder station names found: {offenders[:10]}"


def test_station_names_are_diverse(prod):
    # Real IEBC centres -> tens of thousands of distinct base names, not a synthetic handful
    distinct_centres = scalar(
        prod,
        "SELECT COUNT(DISTINCT CASE WHEN INSTR(name, ' - Stream ') > 0 "
        "THEN SUBSTR(name, 1, INSTR(name, ' - Stream ') - 1) ELSE name END) FROM polling_stations",
    )
    assert distinct_centres >= 15_000, distinct_centres


def test_stream_naming_convention(prod):
    bad = prod.execute(
        "SELECT name FROM polling_stations WHERE name LIKE '%Stream%' AND name NOT GLOB '* - Stream [0-9][0-9]*' LIMIT 5"
    ).fetchall()
    assert not bad, bad


def test_all_station_coordinates_inside_kenya(prod):
    bad = scalar(
        prod,
        "SELECT COUNT(*) FROM polling_stations WHERE lat IS NULL OR lng IS NULL "
        "OR lat < ? OR lat > ? OR lng < ? OR lng > ?",
        (*KENYA_LAT, *KENYA_LNG),
    )
    assert bad == 0


def test_no_null_island_or_zero_coords(prod):
    assert scalar(prod, "SELECT COUNT(*) FROM polling_stations WHERE lat = 0 AND lng = 0") == 0


def test_county_and_constituency_coords_inside_kenya(prod):
    for table in ("counties", "constituencies", "wards"):
        bad = scalar(
            prod,
            f"SELECT COUNT(*) FROM {table} WHERE lat IS NULL OR lng IS NULL "
            "OR lat < ? OR lat > ? OR lng < ? OR lng > ?",
            (*KENYA_LAT, *KENYA_LNG),
        )
        assert bad == 0, table


def test_station_coordinates_not_stacked(prod):
    # deterministic jitter means no coordinate should host an absurd number of streams
    worst = scalar(prod, "SELECT MAX(c) FROM (SELECT COUNT(*) c FROM polling_stations GROUP BY lat, lng)")
    assert worst <= 50, worst


def test_registered_voters_per_station_bounds(prod):
    mn, mx = one(prod, "SELECT MIN(registered_voters), MAX(registered_voters) FROM polling_stations")
    assert mn >= 1
    assert mx <= MAX_PER_STATION


def test_national_registered_voters_cap(prod):
    total = scalar(prod, "SELECT SUM(registered_voters) FROM polling_stations")
    assert total <= NATIONAL_CAP, total
    assert total >= 26_000_000, f"register suspiciously small: {total}"


def test_aggregates_consistent_with_stations(prod):
    assert scalar(prod, "SELECT SUM(registered_voters) FROM counties") == scalar(
        prod, "SELECT SUM(registered_voters) FROM polling_stations"
    )
    assert scalar(
        prod,
        "SELECT COUNT(*) FROM counties k WHERE k.total_stations != (SELECT COUNT(*) FROM polling_stations p WHERE p.county_id = k.id) "
        "OR k.registered_voters != (SELECT COALESCE(SUM(registered_voters),0) FROM polling_stations p WHERE p.county_id = k.id)",
    ) == 0
    assert scalar(
        prod,
        "SELECT COUNT(*) FROM constituencies k WHERE k.total_stations != (SELECT COUNT(*) FROM polling_stations p WHERE p.constituency_id = k.id) "
        "OR k.registered_voters != (SELECT COALESCE(SUM(registered_voters),0) FROM polling_stations p WHERE p.constituency_id = k.id)",
    ) == 0


def test_station_hierarchy_consistent(prod):
    assert scalar(
        prod,
        "SELECT COUNT(*) FROM polling_stations p JOIN constituencies c ON c.id = p.constituency_id WHERE c.county_id != p.county_id",
    ) == 0
    assert scalar(
        prod,
        "SELECT COUNT(*) FROM polling_stations p JOIN wards w ON w.id = p.ward_id WHERE w.constituency_id != p.constituency_id",
    ) == 0
    assert scalar(prod, "SELECT COUNT(*) FROM constituencies k WHERE k.total_stations = 0") == 0


def test_db_check_constraint_enforces_700_cap():
    """Defense-in-depth: the schema itself must reject registered_voters > 700 / < 1."""
    conn = sqlite3.connect(":memory:")
    ddl = sqlite3.connect(f"file:{PROD_DB_PATH.as_posix()}?mode=ro", uri=True).execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='polling_stations'"
    ).fetchone()[0]
    assert "registered_voters <= 700" in ddl.replace("  ", " ")
    assert "registered_voters >= 1" in ddl
    conn.close()


# ---------------------------------------------------------------------------
# Candidates — all 5 elective seats
# ---------------------------------------------------------------------------
def test_presidential_exactly_three(prod):
    rows = prod.execute(
        "SELECT name, party, party_color, is_others FROM candidates WHERE seat_type='presidential' ORDER BY id"
    ).fetchall()
    assert len(rows) == 3
    by_name = {r[0]: r for r in rows}
    assert by_name["William Samoei Ruto"][1] == "UDA"
    assert by_name["William Samoei Ruto"][2].upper() == "#FFD700"
    assert by_name["Edwin Watenya Sifuna"][1] == "LLM"
    assert by_name["Edwin Watenya Sifuna"][2].upper() == "#4169E1"
    assert by_name["Others"][3] == 1


@pytest.mark.parametrize("seat", ["governor", "senator", "women_rep"])
def test_county_seat_three_candidates_per_county(prod, seat):
    rows = prod.execute(
        "SELECT k.code, COUNT(c.id), SUM(c.is_others), SUM(c.incumbent) FROM counties k "
        "LEFT JOIN candidates c ON c.county_id = k.id AND c.seat_type = ? GROUP BY k.id",
        (seat,),
    ).fetchall()
    assert len(rows) == 47
    for code, n, others, incumbents in rows:
        assert n == 3, f"{seat} county {code}: {n} candidates"
        assert others == 1, f"{seat} county {code}: {others} 'Others'"
        assert incumbents == 1, f"{seat} county {code}: {incumbents} incumbents"
    assert scalar(prod, "SELECT COUNT(*) FROM candidates WHERE seat_type = ?", (seat,)) == 141


def test_mp_three_candidates_per_constituency(prod):
    rows = prod.execute(
        "SELECT k.code, COUNT(c.id), SUM(c.is_others), SUM(c.incumbent) FROM constituencies k "
        "LEFT JOIN candidates c ON c.constituency_id = k.id AND c.seat_type = 'mp' GROUP BY k.id"
    ).fetchall()
    assert len(rows) == 290
    for code, n, others, incumbents in rows:
        assert n == 3, f"MP constituency {code}: {n}"
        assert others == 1, f"MP constituency {code}: others={others}"
        assert incumbents == 1, f"MP constituency {code}: incumbents={incumbents}"
    assert scalar(prod, "SELECT COUNT(*) FROM candidates WHERE seat_type='mp'") == 870


def test_mp_candidates_county_matches_constituency(prod):
    assert scalar(
        prod,
        "SELECT COUNT(*) FROM candidates c JOIN constituencies k ON k.id = c.constituency_id "
        "WHERE c.seat_type='mp' AND c.county_id IS NOT NULL AND c.county_id != k.county_id",
    ) == 0


def test_no_placeholder_candidate_names(prod):
    bad = prod.execute(
        "SELECT seat_type, name FROM candidates WHERE is_others = 0 AND ("
        "TRIM(name) = '' OR LOWER(name) LIKE '%challenger%' OR LOWER(name) LIKE '%candidate %' "
        "OR LOWER(name) LIKE '%tbd%' OR LOWER(name) LIKE '%placeholder%' OR LOWER(name) LIKE 'mp %' "
        "OR LOWER(name) LIKE '%incumbent%' OR name GLOB '*[0-9]*') LIMIT 10"
    ).fetchall()
    assert not bad, bad


def test_non_others_candidates_have_party(prod):
    assert scalar(
        prod, "SELECT COUNT(*) FROM candidates WHERE is_others = 0 AND (party IS NULL OR TRIM(party) = '' OR party = 'Others')"
    ) == 0


def test_mp_incumbent_names_unique(prod):
    dups = prod.execute(
        "SELECT name, COUNT(*) FROM candidates WHERE seat_type='mp' AND incumbent=1 GROUP BY name HAVING COUNT(*) > 1"
    ).fetchall()
    assert not dups, dups


KNOWN_INCUMBENTS = [
    # (county code, seat, distinctive surname fragment)
    ("047", "governor", "sakaja"),
    ("001", "governor", "nassir"),
    ("032", "governor", "kihika"),
    ("043", "governor", "wanga"),
    ("042", "governor", "nyong"),
    ("047", "senator", "sifuna"),
    ("001", "senator", "faki"),
    ("035", "senator", "cheruiyot"),
    ("029", "senator", "cher"),  # Samson Cherargei / Cherarkey
    ("032", "senator", "karanja"),
    ("047", "women_rep", "passaris"),
    ("001", "women_rep", "zamzam"),
]


@pytest.mark.parametrize("code,seat,fragment", KNOWN_INCUMBENTS)
def test_known_real_incumbents(prod, code, seat, fragment):
    names = [
        r[0].lower()
        for r in prod.execute(
            "SELECT c.name FROM candidates c JOIN counties k ON k.id = c.county_id "
            "WHERE k.code = ? AND c.seat_type = ? AND c.incumbent = 1",
            (code, seat),
        )
    ]
    assert names and any(fragment in n for n in names), f"{seat}@{code}: {names}"


def test_known_real_mps(prod):
    # Lang'ata MP "Jalang'o" is officially Phelix Odiwuor Khodhe
    expected = {"westlands": "wanyonyi", "langata": "odiwuor", "kibra": "peter", "mvita": "machele"}
    rows = prod.execute(
        "SELECT LOWER(k.name), LOWER(c.name) FROM candidates c JOIN constituencies k ON k.id = c.constituency_id "
        "WHERE c.seat_type='mp' AND c.incumbent = 1"
    ).fetchall()
    by_const = {}
    for const, name in rows:
        by_const.setdefault(const, []).append(name)
    misses = []
    for const, frag in expected.items():
        match = [k for k in by_const if k.replace("’", "").replace("'", "") == const]
        if not match or not any(frag in n for k in match for n in by_const[k]):
            misses.append((const, frag, [by_const.get(k) for k in match]))
    assert not misses, misses


# ---------------------------------------------------------------------------
# Default RBAC accounts
# ---------------------------------------------------------------------------
def test_default_rbac_accounts_seeded_and_bound(prod):
    rows = {
        r[0]: r[1:]
        for r in prod.execute("SELECT username, role, county_id, constituency_id, station_id, password_hash FROM users")
    }
    for uname, role in (("pa_agent", "PA"), ("cpa1_agent", "CPA1"), ("cpa2_agent", "CPA2"), ("nca_admin", "NCA")):
        assert uname in rows, uname
        assert rows[uname][0] == role
        assert rows[uname][4].startswith("$argon2id$"), "passwords must be Argon2id hashed"
    assert rows["pa_agent"][3] is not None
    assert rows["cpa1_agent"][2] is not None
    assert rows["cpa2_agent"][1] is not None
