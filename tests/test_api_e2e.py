"""Full E2E Functional, Simulation, AI Analyst & Live Uvicorn Smoke Test Suite.

Covers:
  - Voting Mode (hourly increments 06:00-17:00, Biometric vs Manual ID, open/closed stations)
  - Counting Mode across ALL 5 elective seats (presidential, governor, women_rep, senator, mp)
  - Geo & Explorer endpoints (/api/counties, /api/constituencies, /api/stations, /api/stations/{id})
  - Simulation engine (start/pause/resume/speed/trigger_voting_hour/trigger_counting_batch/reset)
    verifying <=700/station & <=27M national invariants
  - Gemini AI Electoral Analyst (/api/chat) in Voting Mode and Counting Mode
  - Live uvicorn server boot + HTTP 200 verification of /login, /, /api/config, and every
    static CSS/JS/SVG asset referenced in the templates + JS syntax check (`node --check`).
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import PNG_BYTES, PROJECT_ROOT, TEST_DB_PATH, TEST_UPLOADS_DIR

ALL_SEATS = ["presidential", "governor", "women_rep", "senator", "mp"]


# ---------------------------------------------------------------------------
# 1. Voting Mode E2E
# ---------------------------------------------------------------------------
def test_voting_mode_e2e_hourly_biometric_manual_open_close(api, auth, geo):
    sid = geo["stations"]["047274QA0002"]  # 650 registered, owned by PA_B

    # Hour 6: open station, biometric + manual
    r6 = api.post(
        "/api/voting/records",
        json={"station_id": sid, "hour_slot": 6, "biometric_identified": 90, "manual_identified": 10, "station_status": "open"},
        headers=auth("PA_B"),
    )
    assert r6.status_code == 201, r6.text
    assert r6.json()["total_voted"] == 100
    assert r6.json()["station_cumulative_voted"] == 100

    # Station detail reflects open state
    detail = api.get(f"/api/stations/{sid}", headers=auth("NCA"))
    assert detail.status_code == 200
    st = detail.json()["station"]
    assert st["is_open"] is True
    assert st["biometric_total"] >= 90 and st["manual_total"] >= 10
    assert st["cumulative_voted"] == 100
    assert st["remaining_voter_headroom"] == 550

    # Hour 17: close station with second increment
    r17 = api.post(
        "/api/voting/records",
        json={"station_id": sid, "hour_slot": 17, "biometric_identified": 180, "manual_identified": 20, "station_status": "closed"},
        headers=auth("PA_B"),
    )
    assert r17.status_code == 201, r17.text
    assert r17.json()["station_cumulative_voted"] == 300
    assert r17.json()["station_status"] == "closed"

    detail2 = api.get(f"/api/stations/{sid}", headers=auth("NCA")).json()
    assert detail2["station"]["is_open"] is False
    assert detail2["station"]["closed_at"] is not None
    assert len(detail2["voting_records"]) == 2

    # Summary & /api/stats?mode=voting reflect hourly curve & biometric/manual split
    summary = api.get("/api/voting/summary", params={"constituency_id": geo["constituencies"]["westlands"]}, headers=auth("NCA"))
    assert summary.status_code == 200, summary.text
    sb = summary.json()
    assert sb["max_national_registered"] == 27_000_000
    assert len(sb["hourly_series"]) == 12
    assert [h["hour_slot"] for h in sb["hourly_series"]] == list(range(6, 18))
    assert sb["biometric_total"] + sb["manual_total"] == sb["total_ballots_cast"]
    assert sb["total_ballots_cast"] >= 300
    assert sb["stations_closed"] >= 1

    stats = api.get(
        "/api/stats",
        params={"mode": "voting", "constituency_id": geo["constituencies"]["westlands"]},
        headers=auth("NCA"),
    )
    assert stats.status_code == 200, stats.text
    st_body = stats.json()
    assert st_body["mode"] == "voting"
    assert st_body["turnout"]["total_ballots_cast"] == sb["total_ballots_cast"]
    assert st_body["turnout"]["biometric_identified"] == sb["biometric_total"]
    assert st_body["turnout"]["manual_identified"] == sb["manual_total"]


# ---------------------------------------------------------------------------
# 2. Counting Mode E2E across ALL 5 elective seats
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("seat", ALL_SEATS)
def test_candidates_endpoint_all_five_seats(api, auth, geo, seat):
    params = {"seat": seat}
    if seat in ("governor", "women_rep", "senator"):
        params["county_id"] = geo["counties"]["nairobi"]
    elif seat == "mp":
        params["constituency_id"] = geo["constituencies"]["westlands"]
    r = api.get("/api/candidates", params=params, headers=auth("NCA"))
    assert r.status_code == 200, r.text
    cands = r.json()["candidates"]
    assert len(cands) == 3, f"{seat}: {cands}"
    assert sum(1 for c in cands if c["is_others"]) == 1


def test_counting_mode_e2e_all_five_seats(api, auth, geo):
    """Submit, upload statutory form, and transmit tallies across all 5 elective seats on PA_C's station."""
    sid = geo["stations"]["047274QA0004"]  # 600 registered, owned by PA_C
    county_id = geo["counties"]["nairobi"]
    const_id = geo["constituencies"]["westlands"]

    for idx, seat in enumerate(ALL_SEATS):
        # 1. Create untransmitted tally
        c1, c2, c3, rej = 210 + idx * 5, 140 + idx * 3, 20, 5
        r = api.post(
            "/api/counting/tallies",
            json={
                "station_id": sid,
                "seat_type": seat,
                "candidate_1_votes": c1,
                "candidate_2_votes": c2,
                "candidate_3_votes": c3,
                "rejected_votes": rej,
            },
            headers=auth("PA_C"),
        )
        assert r.status_code == 201, f"{seat}: {r.text}"
        tid = r.json()["id"]
        assert r.json()["is_transmitted"] is False
        assert r.json()["total_votes_cast"] == c1 + c2 + c3 + rej

        # 2. Upload statutory form linked to tally
        up = api.post(
            "/api/forms/upload",
            headers=auth("PA_C"),
            data={"station_id": str(sid), "seat_type": seat, "tally_id": str(tid)},
            files={"file": (f"form_{seat}.png", PNG_BYTES, "image/png")},
        )
        assert up.status_code == 201, f"{seat}: {up.text}"

        # 3. Transmit tally
        tx = api.post(f"/api/counting/tallies/{tid}/transmit", headers=auth("PA_C"))
        assert tx.status_code == 200, f"{seat}: {tx.text}"
        assert tx.json()["is_transmitted"] is True
        assert len(tx.json()["digital_signature"]) == 64

        # 4. Verify stats for this seat
        params = {"mode": "counting", "seat": seat}
        if seat in ("governor", "women_rep", "senator"):
            params["county_id"] = county_id
        elif seat == "mp":
            params["constituency_id"] = const_id
        sr = api.get("/api/stats", params=params, headers=auth("NCA"))
        assert sr.status_code == 200, f"{seat}: {sr.text}"
        sb = sr.json()
        assert sb["seat"] == seat
        assert sb["leader"] is not None
        assert sb["leader"]["votes"] >= c1
        assert len(sb["candidates"]) == 3
        assert sb["turnout"]["valid_votes"] >= c1 + c2 + c3
        assert sb["turnout"]["rejected_votes"] >= rej
        if seat == "presidential":
            assert sb["article_138"] is not None
            assert "leader_pct" in sb["article_138"] or "counties_25pct" in str(sb["article_138"]).lower() or isinstance(sb["article_138"], dict)

        # 5. Verify recent results stream includes our transmitted tally
        rec = api.get("/api/results/recent", params={"seat": seat, "limit": 10}, headers=auth("NCA"))
        assert rec.status_code == 200
        assert any(item["id"] == tid for item in rec.json()["items"]), f"{seat} tally missing from recent stream"

    # 6. Station inspection modal returns all 5 tallies, all 5 forms, and candidates_by_seat
    insp = api.get(f"/api/stations/{sid}", headers=auth("NCA"))
    assert insp.status_code == 200
    ib = insp.json()
    assert ib["station"]["status"] == "verified"
    assert len(ib["tallies"]) == 5
    assert len(ib["forms"]) == 5
    assert set(ib["candidates_by_seat"].keys()) == set(ALL_SEATS)


# ---------------------------------------------------------------------------
# 3. Geo & Explorer endpoints
# ---------------------------------------------------------------------------
def test_counties_constituencies_and_stations_explorer(api, auth, geo):
    rc = api.get("/api/counties", params={"mode": "counting", "seat": "presidential"}, headers=auth("NCA"))
    assert rc.status_code == 200
    counties = rc.json()["counties"]
    assert len(counties) == 2
    assert all("lat" in c and "lng" in c and "registered_voters" in c for c in counties)

    rcon = api.get("/api/constituencies", params={"county_id": geo["counties"]["nairobi"], "seat": "mp"}, headers=auth("NCA"))
    assert rcon.status_code == 200
    assert len(rcon.json()["constituencies"]) == 2

    rst = api.get("/api/stations", params={"search": "Parklands", "page": 1, "limit": 10}, headers=auth("NCA"))
    assert rst.status_code == 200
    sb = rst.json()
    assert sb["total"] == 2
    assert all("Parklands" in s["name"] and s["registered_voters"] <= 700 for s in sb["items"])

    # bbox filter (minLng,minLat,maxLng,maxLat) covering only Mombasa (~ -4.05, 39.66)
    rbbox = api.get("/api/stations", params={"bbox": "39.0,-4.5,40.0,-3.5"}, headers=auth("NCA"))
    assert rbbox.status_code == 200
    assert rbbox.json()["total"] == 2
    assert all(s["county_id"] == geo["counties"]["mombasa"] for s in rbbox.json()["items"])


# ---------------------------------------------------------------------------
# 4. Gemini AI Analyst (/api/chat) in Voting & Counting Modes
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mode,seat,msg", [
    ("voting", "presidential", "Summarize current turnout velocity and biometric vs manual ID ratio."),
    ("counting", "presidential", "Who is leading the presidential race and what is the Article 138(4) status?"),
    ("counting", "governor", "Give me an analysis of the Nairobi Governor race."),
    ("counting", "mp", "How is Westlands MP counting progressing?"),
])
def test_ai_analyst_chat_both_modes(api, auth, geo, mode, seat, msg):
    payload = {"message": msg, "mode": mode, "seat": seat}
    if seat == "governor":
        payload["county_id"] = geo["counties"]["nairobi"]
    elif seat == "mp":
        payload["constituency_id"] = geo["constituencies"]["westlands"]
    r = api.post("/api/chat", json=payload, headers=auth("NCA"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == mode
    assert body["seat"] == seat
    assert isinstance(body["reply"], str) and len(body["reply"].strip()) >= 30
    assert body["timestamp"]


# ---------------------------------------------------------------------------
# 5. Simulation Engine E2E (start / trigger / speed / pause / reset + caps)
# ---------------------------------------------------------------------------
def test_simulation_engine_lifecycle_and_caps(api, auth, db_session):
    from sqlalchemy import func, select

    from app.models import PollingStation, VoteTally, VotingRecord
    from app.security import verify_audit_chain

    # Clean start
    r_reset = api.post("/api/simulation/control", json={"action": "reset"}, headers=auth("NCA"))
    assert r_reset.status_code == 200, r_reset.text

    # Trigger 3 voting hours
    for hr in (6, 9, 17):
        rv = api.post(
            "/api/simulation/control",
            json={"action": "trigger_voting_hour", "hour_slot": hr, "batch_size": 50},
            headers=auth("NCA"),
        )
        assert rv.status_code == 200, rv.text
        assert rv.json()["affected_stations"] > 0

    # Trigger counting batch across all seats
    rc = api.post(
        "/api/simulation/control",
        json={"action": "trigger_counting_batch", "batch_size": 50, "seat": "all"},
        headers=auth("NCA"),
    )
    assert rc.status_code == 200, rc.text
    assert rc.json()["affected_stations"] > 0

    # Verify strict caps in DB after simulation
    db_session.expire_all()
    station_regs = dict(db_session.execute(select(PollingStation.id, PollingStation.registered_voters)).all())

    # Voting cumulative per station <= registered <= 700
    vr_totals = db_session.execute(
        select(VotingRecord.station_id, func.sum(VotingRecord.total_voted)).group_by(VotingRecord.station_id)
    ).all()
    assert vr_totals
    for sid, tot in vr_totals:
        assert tot <= station_regs[sid] <= 700, f"station {sid} breached voting cap: {tot} > {station_regs[sid]}"
    assert sum(t for _, t in vr_totals) <= 27_000_000

    # Counting tallies per station/seat <= registered <= 700 and signed
    tallies = db_session.execute(select(VoteTally)).scalars().all()
    assert tallies
    seats_seen = set()
    for t in tallies:
        seats_seen.add(t.seat_type.value)
        assert t.total_votes_cast == (t.candidate_1_votes + t.candidate_2_votes + t.candidate_3_votes + t.rejected_votes)
        assert t.total_votes_cast <= station_regs[t.station_id] <= 700
        assert t.is_transmitted is True
        assert t.digital_signature and len(t.digital_signature) == 64
    assert seats_seen == set(ALL_SEATS), f"simulation missed seats: {set(ALL_SEATS) - seats_seen}"

    # Start / speed / pause lifecycle
    assert api.post("/api/simulation/control", json={"action": "speed", "speed": 3.0}, headers=auth("NCA")).status_code == 200
    assert api.post("/api/simulation/control", json={"action": "start", "mode": "counting"}, headers=auth("NCA")).status_code == 200
    assert api.post("/api/simulation/control", json={"action": "pause"}, headers=auth("NCA")).status_code == 200

    # Reset clears records & tallies cleanly while preserving stations, users & audit chain
    r_reset2 = api.post("/api/simulation/control", json={"action": "reset"}, headers=auth("NCA"))
    assert r_reset2.status_code == 200
    db_session.expire_all()
    assert db_session.execute(select(func.count(VotingRecord.id))).scalar_one() == 0
    assert db_session.execute(select(func.count(VoteTally.id))).scalar_one() == 0
    assert db_session.execute(select(func.count(PollingStation.id))).scalar_one() == len(station_regs)
    assert verify_audit_chain(db_session)["valid"] is True


# ---------------------------------------------------------------------------
# 6. Live Uvicorn Server Smoke Test + Assets + JS Syntax Check
# ---------------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http_get(url: str, headers: dict[str, str] | None = None, follow_redirects: bool = True) -> tuple[int, dict[str, str], bytes]:
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            return None

    opener = urllib.request.build_opener() if follow_redirects else urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def test_live_uvicorn_boot_pages_and_static_assets(users):
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{TEST_DB_PATH.as_posix()}"
    env["UPLOAD_DIR"] = str(TEST_UPLOADS_DIR)
    env["ENVIRONMENT"] = "test"

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # Wait up to 15s for server readiness
        deadline = time.monotonic() + 15.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=2)
                pytest.fail(f"uvicorn exited early ({proc.returncode}):\n{out.decode(errors='replace')}\n{err.decode(errors='replace')}")
            try:
                code, _, _ = _http_get(f"{base}/api/config")
                if code == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.25)
        assert ready, "uvicorn did not become ready within 15s"

        # /login loads 200
        code, hdrs, login_bytes = _http_get(f"{base}/login")
        assert code == 200
        login_html = login_bytes.decode("utf-8")
        assert "Decision 2027" in login_html
        assert "Elections Control HQ" in login_html
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert hdrs.get("x-frame-options", "").upper() == "DENY"

        # / unauth redirects 302 -> /login
        code, hdrs, _ = _http_get(f"{base}/", follow_redirects=False)
        assert code == 302 and hdrs.get("location", "").endswith("/login")

        # / authenticated loads 200 with full dual-mode UI & Three.js
        auth_hdr = {"Authorization": f"Bearer {users['NCA']['token']}"}
        code, _, index_bytes = _http_get(f"{base}/", headers=auth_hdr)
        assert code == 200
        index_html = index_bytes.decode("utf-8")
        for expected_fragment in (
            "Decision 2027",
            "Elections Control HQ",
            "2027",
            "three",
            "map_and_3d.js",
            "auth.js",
            "app.js",
            "hq.css",
            "presidential",
            "governor",
            "women_rep",
            "senator",
            "mp",
        ):
            assert expected_fragment.lower() in index_html.lower(), f"missing {expected_fragment!r} in index.html"

        # Every local /static/... asset referenced in templates returns HTTP 200
        static_refs = set(re.findall(r'(?:src|href)=["\'](/static/[^"\'?#]+)', login_html + "\n" + index_html))
        # Also verify every SVG in static/img/
        for svg in (PROJECT_ROOT / "static" / "img").glob("*.svg"):
            static_refs.add(f"/static/img/{svg.name}")
        assert len(static_refs) >= 10, f"too few static refs discovered: {static_refs}"
        for path in sorted(static_refs):
            c, _, body = _http_get(f"{base}{path}")
            assert c == 200 and len(body) > 0, f"broken static asset {path}: HTTP {c}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_javascript_bundles_syntax_valid():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed in environment")
    js_files = sorted((PROJECT_ROOT / "static" / "js").glob("*.js"))
    assert len(js_files) >= 3
    for js in js_files:
        res = subprocess.run([node, "--check", str(js)], capture_output=True, text=True, timeout=10)
        assert res.returncode == 0, f"JS syntax error in {js.name}:\n{res.stderr}"


def test_no_inline_event_handlers_or_unsafe_scripts_in_templates():
    for tpl in ("login.html", "index.html"):
        html = (PROJECT_ROOT / "templates" / tpl).read_text(encoding="utf-8")
        # No inline onclick/onerror/onload handlers (CSP & XSS hygiene)
        inline_handlers = re.findall(r"\bon(?:click|change|submit|load|error|input|keyup)\s*=", html, re.IGNORECASE)
        assert not inline_handlers, f"inline event handlers in {tpl}: {inline_handlers}"
        # Every <script> tag must have a src attribute (no inline script blocks)
        inline_scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
        assert not inline_scripts, f"inline <script> block in {tpl}: {inline_scripts}"
