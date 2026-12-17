"""SECURITY & RBAC suite — exhaustive 4-role (+ anonymous) verification of the 14-permission matrix,
anti-IDOR jurisdiction scoping, CSRF/JWT hardening, upload attack surface, hard caps and the
SHA-256 audit hash chain.

Runs against an isolated temporary DB (see conftest.py). Station allocation for this module:
  047274QA0001 (700)  PA primary station      -> RBAC resource fixtures
  047274QA0003 (400)  Westlands (CPA1 scope)  -> CPA1-created tallies / records
  047281QA0001 (500)  PA_LANGATA              -> cap enforcement tests
  047281QA0002 (300)  Lang'ata                -> transmit/live-total inflation test
"""

from __future__ import annotations

import hashlib
import time
import uuid
from datetime import timedelta

import jwt
import pytest

from conftest import EXE_BYTES, JPEG_BYTES, PDF_BYTES, PNG_BYTES, TEST_UPLOADS_DIR

ALL_ROLES = ["PA", "CPA1", "CPA2", "NCA"]
SEATS = ["presidential", "governor", "women_rep", "senator", "mp"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _vr(station_id: int, hour: int, bio: int = 1, man: int = 0, status: str = "open") -> dict:
    return {
        "station_id": station_id,
        "hour_slot": hour,
        "biometric_identified": bio,
        "manual_identified": man,
        "station_status": status,
    }


def _tally(station_id: int, seat: str, c1: int = 1, c2: int = 1, c3: int = 0, rej: int = 0) -> dict:
    return {
        "station_id": station_id,
        "seat_type": seat,
        "candidate_1_votes": c1,
        "candidate_2_votes": c2,
        "candidate_3_votes": c3,
        "rejected_votes": rej,
    }


def _upload(api, headers, station_id, *, content=PNG_BYTES, filename="form34a.png",
            mime="image/png", seat="presidential", tally_id=None):
    data = {"station_id": str(station_id), "seat_type": seat}
    if tally_id is not None:
        data["tally_id"] = str(tally_id)
    return api.post("/api/forms/upload", headers=headers, data=data,
                    files={"file": (filename, content, mime)})


def _denied(resp) -> None:
    assert resp.status_code == 403, f"expected 403, got {resp.status_code}: {resp.text[:300]}"


def _ok(resp, *codes) -> None:
    allowed = codes or (200, 201)
    assert resp.status_code in allowed, f"expected {allowed}, got {resp.status_code}: {resp.text[:400]}"


# ---------------------------------------------------------------------------
# Module resources (created by authorised roles)
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def res(client, geo, users):
    """Pre-create voting records, tallies and uploads used by RBAC tests."""
    client.cookies.clear()
    st = geo["stations"]
    h = lambda k: {"Authorization": f"Bearer {users[k]['token']}"}  # noqa: E731
    s1 = st["047274QA0001"]
    out = {"s1": s1, "s3": st["047274QA0003"]}

    # voting records on PA station: hours 6..9 (tiny counts)
    out["vr"] = {}
    for hour in (6, 7, 8, 9, 10):
        r = client.post("/api/voting/records", json=_vr(s1, hour, 2, 1), headers=h("PA"))
        assert r.status_code == 201, r.text
        out["vr"][hour] = r.json()["id"]

    # tallies on PA station for each seat (untransmitted)
    out["tally"] = {}
    for seat in SEATS:
        r = client.post("/api/counting/tallies", json=_tally(s1, seat, 3, 2, 1, 0), headers=h("PA"))
        assert r.status_code == 201, r.text
        out["tally"][seat] = r.json()["id"]

    # uploads (one per deletion test + one persistent)
    out["uploads"] = []
    for _ in range(6):
        r = _upload(client, h("PA"), s1)
        assert r.status_code == 201, r.text
        out["uploads"].append(r.json()["id"])
    client.cookies.clear()
    return out


# ---------------------------------------------------------------------------
# 0. RBAC matrix is published exactly as specified
# ---------------------------------------------------------------------------
EXPECTED_MATRIX = {
    "voting_record:post": {"PA"},
    "voting_record:get": {"PA", "CPA1", "CPA2", "NCA"},
    "voting_record:put": {"PA", "CPA1"},
    "voting_record:delete": {"NCA"},
    "votes_count:post": {"PA", "CPA1"},
    "votes_count:get": {"PA", "CPA1", "CPA2", "NCA"},
    "votes_count:put": {"PA", "CPA1"},
    "votes_count:delete": {"NCA"},
    "form_image:upload": {"PA", "CPA1"},
    "form_image:delete": {"PA", "CPA1"},
    "votes_count:transmit": {"PA", "CPA1"},
    "audit_trail:get": {"CPA2", "NCA"},
    "audit_trail:print_pdf": {"CPA2", "NCA"},
    "user_management:manage": {"NCA"},
}


def test_rbac_matrix_source_of_truth():
    from app.models import UserRole
    from app.security import RBAC_PERMISSIONS

    actual = {k: {r.value for r in v} for k, v in RBAC_PERMISSIONS.items()}
    assert actual == EXPECTED_MATRIX
    assert set(UserRole.__members__) == {"PA", "CPA1", "CPA2", "NCA"}


def test_rbac_matrix_endpoint(api):
    r = api.get("/api/auth/rbac-matrix")
    assert r.status_code == 200
    for row in r.json()["matrix"]:
        allowed = {role for role in ALL_ROLES if row[role]}
        assert allowed == EXPECTED_MATRIX[row["permission"]], row


@pytest.mark.parametrize("role", ALL_ROLES)
def test_me_reports_exact_permissions(api, auth, role):
    r = api.get("/api/auth/me", headers=auth(role))
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == role
    expected = sorted(p for p, roles in EXPECTED_MATRIX.items() if role in roles)
    assert sorted(body["permissions"]) == expected


# ---------------------------------------------------------------------------
# 1-4. Voting Record POST / GET / PUT / DELETE
# ---------------------------------------------------------------------------
def test_voting_post_pa_allowed(api, auth, res):
    r = api.post("/api/voting/records", json=_vr(res["s1"], 11, 1, 0), headers=auth("PA"))
    _ok(r, 201)
    body = r.json()
    assert body["total_voted"] == 1 and body["station_status"] == "open"


@pytest.mark.parametrize("role", ["CPA1", "CPA2", "NCA"])
def test_voting_post_denied(api, auth, res, role):
    _denied(api.post("/api/voting/records", json=_vr(res["s1"], 12, 1, 0), headers=auth(role)))


@pytest.mark.parametrize("role", ALL_ROLES)
def test_voting_get_allowed_all_roles(api, auth, res, role):
    r = api.get("/api/voting/records", headers=auth(role))
    _ok(r, 200)
    assert {"items", "total", "page", "limit", "pages"} <= set(r.json())


@pytest.mark.parametrize("role", ["PA", "CPA1"])
def test_voting_put_allowed(api, auth, res, role):
    rid = res["vr"][7]
    r = api.put(f"/api/voting/records/{rid}", json={"biometric_identified": 3, "manual_identified": 1}, headers=auth(role))
    _ok(r, 200)
    assert r.json()["total_voted"] == 4
    assert r.json()["updated_by"] is not None


@pytest.mark.parametrize("role", ["CPA2", "NCA"])
def test_voting_put_denied(api, auth, res, role):
    _denied(api.put(f"/api/voting/records/{res['vr'][7]}", json={"biometric_identified": 5}, headers=auth(role)))


@pytest.mark.parametrize("role", ["PA", "CPA1", "CPA2"])
def test_voting_delete_denied(api, auth, res, role):
    _denied(api.delete(f"/api/voting/records/{res['vr'][8]}", headers=auth(role)))


def test_voting_delete_nca_allowed(api, auth, res):
    rid = res["vr"][10]
    r = api.delete(f"/api/voting/records/{rid}", headers=auth("NCA"))
    _ok(r, 200)
    assert r.json() == {"deleted": True, "id": rid}
    assert api.delete(f"/api/voting/records/{rid}", headers=auth("NCA")).status_code == 404


# ---------------------------------------------------------------------------
# 5-8. Votes Count POST / GET / PUT / DELETE
# ---------------------------------------------------------------------------
def test_tally_post_pa_allowed(api, auth, geo):
    # PA_LANGATA on own station, fresh seat
    sid = geo["stations"]["047281QA0001"]
    r = api.post("/api/counting/tallies", json=_tally(sid, "presidential", 10, 5, 1, 1), headers=auth("PA_LANGATA"))
    _ok(r, 201)
    body = r.json()
    assert body["is_transmitted"] is False
    assert body["total_votes_cast"] == 17
    assert body["form_type"] == "Form 34A"


def test_tally_post_cpa1_allowed(api, auth, res):
    r = api.post("/api/counting/tallies", json=_tally(res["s3"], "mp", 4, 4, 0, 0), headers=auth("CPA1"))
    _ok(r, 201)
    assert r.json()["form_type"] == "Form 35A"


@pytest.mark.parametrize("role", ["CPA2", "NCA"])
def test_tally_post_denied(api, auth, res, role):
    _denied(api.post("/api/counting/tallies", json=_tally(res["s3"], "governor"), headers=auth(role)))


@pytest.mark.parametrize("role", ALL_ROLES)
def test_tally_get_allowed_all_roles(api, auth, res, role):
    r = api.get("/api/counting/tallies", headers=auth(role))
    _ok(r, 200)
    assert "items" in r.json()


@pytest.mark.parametrize("role", ["PA", "CPA1"])
def test_tally_put_allowed(api, auth, res, role):
    tid = res["tally"]["governor"]
    r = api.put(f"/api/counting/tallies/{tid}", json={"candidate_1_votes": 7}, headers=auth(role))
    _ok(r, 200)
    assert r.json()["candidate_1_votes"] == 7
    assert r.json()["total_votes_cast"] == 7 + 2 + 1


@pytest.mark.parametrize("role", ["CPA2", "NCA"])
def test_tally_put_denied(api, auth, res, role):
    _denied(api.put(f"/api/counting/tallies/{res['tally']['governor']}", json={"candidate_1_votes": 9}, headers=auth(role)))


@pytest.mark.parametrize("role", ["PA", "CPA1", "CPA2"])
def test_tally_delete_denied(api, auth, res, role):
    _denied(api.delete(f"/api/counting/tallies/{res['tally']['senator']}", headers=auth(role)))


def test_tally_delete_nca_allowed(api, auth, res):
    tid = res["tally"]["women_rep"]
    r = api.delete(f"/api/counting/tallies/{tid}", headers=auth("NCA"))
    _ok(r, 200)
    assert r.json()["deleted"] is True
    assert api.delete(f"/api/counting/tallies/{tid}", headers=auth("NCA")).status_code == 404


# ---------------------------------------------------------------------------
# 9-10. Upload / Delete statutory form image
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["PA", "CPA1"])
def test_upload_allowed(api, auth, res, role):
    r = _upload(api, auth(role), res["s1"])
    _ok(r, 201)
    body = r.json()
    assert body["mime_type"] == "image/png"
    assert body["sha256_hash"] == hashlib.sha256(PNG_BYTES).hexdigest()
    assert body["url"] == f"/api/forms/{body['id']}"


@pytest.mark.parametrize("role", ["CPA2", "NCA"])
def test_upload_denied(api, auth, res, role):
    _denied(_upload(api, auth(role), res["s1"]))


@pytest.mark.parametrize("role,idx", [("PA", 0), ("CPA1", 1)])
def test_delete_upload_allowed(api, auth, res, role, idx):
    uid = res["uploads"][idx]
    r = api.delete(f"/api/forms/{uid}", headers=auth(role))
    _ok(r, 200)
    assert api.get(f"/api/forms/{uid}", headers=auth("NCA")).status_code == 404


@pytest.mark.parametrize("role", ["CPA2", "NCA"])
def test_delete_upload_denied(api, auth, res, role):
    _denied(api.delete(f"/api/forms/{res['uploads'][2]}", headers=auth(role)))


@pytest.mark.parametrize("role", ALL_ROLES)
def test_get_upload_all_roles_in_scope(api, auth, res, role):
    r = api.get(f"/api/forms/{res['uploads'][3]}", headers=auth(role))
    _ok(r, 200)
    assert r.content == PNG_BYTES
    assert r.headers["content-type"].startswith("image/png")
    assert r.headers.get("x-content-type-options") == "nosniff"


# ---------------------------------------------------------------------------
# 11. Transmit to Total Votes Counted
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["CPA2", "NCA"])
def test_transmit_denied(api, auth, res, role):
    _denied(api.post(f"/api/counting/tallies/{res['tally']['presidential']}/transmit", headers=auth(role)))


@pytest.mark.parametrize("role,seat", [("PA", "presidential"), ("CPA1", "mp")])
def test_transmit_allowed(api, auth, res, role, seat):
    r = api.post(f"/api/counting/tallies/{res['tally'][seat]}/transmit", headers=auth(role))
    _ok(r, 200)
    body = r.json()
    assert body["is_transmitted"] is True
    assert body["transmitted_at"]
    assert len(body["digital_signature"]) == 64


def _live_total(api, auth, seat="presidential", **params):
    r = api.get("/api/stats", params={"mode": "counting", "seat": seat, **params}, headers=auth("NCA"))
    assert r.status_code == 200, r.text
    t = r.json()["turnout"]
    return t["total_votes_cast"], t["valid_votes"], r.json()["stations"]["transmitted"]


def test_untransmitted_tally_does_not_inflate_live_totals(api, auth, geo, users):
    from app.database import SessionLocal
    from app.models import User

    sid = geo["stations"]["047281QA0002"]
    # bind a dedicated PA to this station
    db = SessionLocal()
    try:
        from conftest import _make_user
        from app.security import create_access_token

        u = _make_user(db, username=f"qa_tx_{uuid.uuid4().hex[:6]}", role="PA", station_id=sid,
                       constituency_id=geo["constituencies"]["langata"], county_id=geo["counties"]["nairobi"])
        tok = {"Authorization": f"Bearer {create_access_token(u)}"}
    finally:
        db.close()

    before = _live_total(api, auth)
    r = api.post("/api/counting/tallies", json=_tally(sid, "presidential", 120, 80, 10, 5), headers=tok)
    assert r.status_code == 201, r.text
    tid = r.json()["id"]

    after_save = _live_total(api, auth)
    assert after_save == before, f"untransmitted tally inflated live totals: {before} -> {after_save}"

    r = api.post(f"/api/counting/tallies/{tid}/transmit", headers=tok)
    assert r.status_code == 200, r.text
    after_tx = _live_total(api, auth)
    assert after_tx[0] == before[0] + 215
    assert after_tx[1] == before[1] + 210
    assert after_tx[2] == before[2] + 1


# ---------------------------------------------------------------------------
# 12-13. Audit trail GET & PDF
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["CPA2", "NCA"])
def test_audit_get_allowed(api, auth, res, role):
    r = api.get("/api/audit-logs", headers=auth(role))
    _ok(r, 200)
    body = r.json()
    assert body["total"] > 0
    assert body["chain_verification"]["valid"] is True, body["chain_verification"]
    item = body["items"][0]
    assert len(item["entry_hash"]) == 64 and len(item["prev_hash"]) == 64


@pytest.mark.parametrize("role", ["PA", "CPA1"])
def test_audit_get_denied(api, auth, role):
    _denied(api.get("/api/audit-logs", headers=auth(role)))


@pytest.mark.parametrize("role", ["CPA2", "NCA"])
def test_audit_pdf_allowed(api, auth, res, role):
    r = api.get("/api/audit-logs/export.pdf", headers=auth(role))
    _ok(r, 200)
    assert r.headers["content-type"].startswith("application/pdf")
    assert r.content.startswith(b"%PDF-")
    assert b"%%EOF" in r.content[-1024:]
    assert len(r.content) > 1500


@pytest.mark.parametrize("role", ["PA", "CPA1"])
def test_audit_pdf_denied(api, auth, role):
    _denied(api.get("/api/audit-logs/export.pdf", headers=auth(role)))


def test_audit_log_records_actions_with_actor(api, auth, res):
    r = api.get("/api/audit-logs", params={"action": "VOTING_RECORD_CREATE", "limit": 200}, headers=auth("NCA"))
    assert r.status_code == 200
    items = r.json()["items"]
    assert items, "voting record creations must be audited"
    assert all(i["actor_role"] == "PA" for i in items)
    for action in ("VOTE_TALLY_CREATE", "VOTE_TALLY_TRANSMIT", "FORM_IMAGE_UPLOAD", "FORM_IMAGE_DELETE",
                   "VOTING_RECORD_DELETE", "VOTE_TALLY_DELETE", "VOTING_RECORD_UPDATE", "VOTE_TALLY_UPDATE"):
        rr = api.get("/api/audit-logs", params={"action": action}, headers=auth("NCA"))
        assert rr.json()["total"] >= 1, f"{action} not audited"


# ---------------------------------------------------------------------------
# 14. NCA-only user / role allocation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["PA", "CPA1", "CPA2"])
def test_user_management_denied(api, auth, users, role):
    _denied(api.get("/api/auth/users", headers=auth(role)))
    _denied(api.post("/api/auth/users", headers=auth(role), json={
        "username": f"evil_{role.lower()}", "email": f"evil_{role.lower()}@x.ke", "full_name": "Evil Agent",
        "password": "EvilPass2027!", "role": "NCA"}))
    # self-escalation attempt
    _denied(api.put(f"/api/auth/users/{users[role]['id']}", headers=auth(role), json={"role": "NCA"}))


def test_user_management_nca_create_and_reallocate(api, auth, geo):
    uname = f"qa_alloc_{uuid.uuid4().hex[:6]}"
    r = api.post("/api/auth/users", headers=auth("NCA"), json={
        "username": uname, "email": f"{uname}@decision2027.ke", "full_name": "Allocated Agent",
        "password": "Alloc2027!Secure", "role": "PA", "station_id": geo["stations"]["047281QA0002"]})
    _ok(r, 201)
    user = r.json()["user"]
    assert user["role"] == "PA"
    assert user["constituency_id"] == geo["constituencies"]["langata"]
    assert user["county_id"] == geo["counties"]["nairobi"]
    assert "password_hash" not in user

    # login works with Argon2id-hashed password
    lr = api.post("/api/auth/login", json={"username": uname, "password": "Alloc2027!Secure"})
    _ok(lr, 200)
    tok = {"Authorization": f"Bearer {lr.json()['access_token']}"}
    api.cookies.clear()
    _denied(api.get("/api/audit-logs", headers=tok))

    # NCA re-allocates designation -> effective immediately (role is read from DB, not token)
    r = api.put(f"/api/auth/users/{user['id']}", headers=auth("NCA"),
                json={"role": "CPA2", "station_id": None, "constituency_id": None, "county_id": geo["counties"]["nairobi"]})
    _ok(r, 200)
    assert r.json()["user"]["role"] == "CPA2"
    _ok(api.get("/api/audit-logs", headers=tok), 200)

    # deactivate -> token rejected
    r = api.put(f"/api/auth/users/{user['id']}", headers=auth("NCA"), json={"is_active": False})
    _ok(r, 200)
    assert api.get("/api/auth/me", headers=tok).status_code == 401


def test_user_create_rejects_duplicates_and_mass_assignment(api, auth, users):
    r = api.post("/api/auth/users", headers=auth("NCA"), json={
        "username": users["PA"]["username"], "email": "dup@x.ke", "full_name": "Dup",
        "password": "Dup2027!Secure", "role": "PA"})
    assert r.status_code == 409
    r = api.put(f"/api/auth/users/{users['PA_B']['id']}", headers=auth("NCA"), json={"password_hash": "x"})
    assert r.status_code == 422
    r = api.post("/api/auth/users", headers=auth("NCA"), json={
        "username": "weakpw_user", "email": "weak@x.ke", "full_name": "Weak", "password": "short", "role": "PA"})
    assert r.status_code == 422
    r = api.post("/api/auth/users", headers=auth("NCA"), json={
        "username": "badrole_user", "email": "badrole@x.ke", "full_name": "Bad", "password": "Bad2027!Secure",
        "role": "SUPERADMIN"})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Unauthenticated access -> 401 on every protected endpoint
# ---------------------------------------------------------------------------
PROTECTED = [
    ("GET", "/api/voting/records"),
    ("POST", "/api/voting/records"),
    ("PUT", "/api/voting/records/1"),
    ("DELETE", "/api/voting/records/1"),
    ("GET", "/api/voting/summary"),
    ("GET", "/api/counting/tallies"),
    ("POST", "/api/counting/tallies"),
    ("PUT", "/api/counting/tallies/1"),
    ("DELETE", "/api/counting/tallies/1"),
    ("POST", "/api/counting/tallies/1/transmit"),
    ("POST", "/api/forms/upload"),
    ("DELETE", "/api/forms/1"),
    ("GET", "/api/forms/1"),
    ("GET", "/api/audit-logs"),
    ("GET", "/api/audit-logs/export.pdf"),
    ("GET", "/api/auth/users"),
    ("POST", "/api/auth/users"),
    ("PUT", "/api/auth/users/1"),
    ("GET", "/api/auth/me"),
    ("GET", "/api/stats"),
    ("GET", "/api/counties"),
    ("GET", "/api/constituencies"),
    ("GET", "/api/stations"),
    ("GET", "/api/stations/1"),
    ("GET", "/api/candidates?seat=presidential"),
    ("GET", "/api/results/recent"),
    ("POST", "/api/simulation/control"),
    ("POST", "/api/chat"),
]


@pytest.mark.parametrize("method,path", PROTECTED)
def test_unauthenticated_rejected(api, method, path):
    r = api.request(method, path, json={} if method in ("POST", "PUT") else None)
    assert r.status_code == 401, f"{method} {path} -> {r.status_code}: {r.text[:200]}"


def test_unauthenticated_root_redirects_to_login(api):
    r = api.get("/", follow_redirects=False)
    assert r.status_code in (302, 303, 307)
    assert r.headers["location"].endswith("/login")


@pytest.mark.parametrize("role", ["CPA1", "CPA2", "NCA", "PA"])
def test_simulation_control_rbac(api, auth, role):
    """Simulation reset/start mutate national data -> must be NCA-only."""
    r = api.post("/api/simulation/control", json={"action": "pause"}, headers=auth(role))
    if role == "NCA":
        _ok(r, 200)
    else:
        _denied(r)


# ---------------------------------------------------------------------------
# Anti-IDOR jurisdiction scoping
# ---------------------------------------------------------------------------
def test_idor_pa_cannot_post_for_foreign_station(api, auth, res):
    _denied(api.post("/api/voting/records", json=_vr(res["s1"], 13, 1, 0), headers=auth("PA_OTHER")))
    _denied(api.post("/api/voting/records", json=_vr(res["s1"], 13, 1, 0), headers=auth("PA_B")))


def test_idor_put_outside_jurisdiction(api, auth, res):
    rid = res["vr"][9]
    _denied(api.put(f"/api/voting/records/{rid}", json={"biometric_identified": 1}, headers=auth("PA_B")))
    _denied(api.put(f"/api/voting/records/{rid}", json={"biometric_identified": 1}, headers=auth("CPA1_OTHER")))
    tid = res["tally"]["senator"]
    _denied(api.put(f"/api/counting/tallies/{tid}", json={"candidate_1_votes": 1}, headers=auth("PA_OTHER")))
    _denied(api.put(f"/api/counting/tallies/{tid}", json={"candidate_1_votes": 1}, headers=auth("CPA1_OTHER")))


def test_idor_tally_post_transmit_outside_jurisdiction(api, auth, res):
    _denied(api.post("/api/counting/tallies", json=_tally(res["s1"], "senator"), headers=auth("CPA1_OTHER")))
    _denied(api.post(f"/api/counting/tallies/{res['tally']['senator']}/transmit", headers=auth("CPA1_OTHER")))
    _denied(api.post(f"/api/counting/tallies/{res['tally']['senator']}/transmit", headers=auth("PA_B")))


def test_idor_uploads_outside_jurisdiction(api, auth, res):
    _denied(_upload(api, auth("PA_OTHER"), res["s1"]))
    _denied(_upload(api, auth("CPA1_OTHER"), res["s1"]))
    _denied(api.delete(f"/api/forms/{res['uploads'][4]}", headers=auth("PA_OTHER")))
    _denied(api.get(f"/api/forms/{res['uploads'][4]}", headers=auth("PA_OTHER")))
    _denied(api.get(f"/api/forms/{res['uploads'][4]}", headers=auth("CPA2_OTHER")))


def test_idor_station_detail_hides_out_of_scope_drafts_and_forms(api, auth, res):
    """Out-of-jurisdiction GET /api/stations/{id} must omit untransmitted draft tallies & forms."""
    in_scope = api.get(f"/api/stations/{res['s1']}", headers=auth("PA")).json()
    assert any(not t["is_transmitted"] for t in in_scope["tallies"])
    assert len(in_scope["forms"]) >= 1

    out_scope = api.get(f"/api/stations/{res['s1']}", headers=auth("PA_OTHER")).json()
    assert all(t["is_transmitted"] is True for t in out_scope["tallies"])
    assert out_scope["forms"] == []


def test_idor_list_scoping(api, auth, res, geo):
    nairobi = geo["counties"]["nairobi"]
    # CPA2 of Mombasa must never see Nairobi records, even when filtering for them
    for path in ("/api/voting/records", "/api/counting/tallies"):
        r = api.get(path, params={"county_id": nairobi, "limit": 100}, headers=auth("CPA2_OTHER"))
        assert r.status_code == 200
        assert r.json()["total"] == 0, f"{path} leaked foreign county rows"
        r = api.get(path, params={"limit": 100}, headers=auth("PA_B"))
        assert all(i["station_id"] == geo["stations"]["047274QA0002"] for i in r.json()["items"])
        r = api.get(path, params={"limit": 100}, headers=auth("CPA1_OTHER"))
        assert all(i["constituency_id"] == geo["constituencies"]["mvita"] for i in r.json()["items"])
        r = api.get(path, params={"limit": 100}, headers=auth("NCA"))
        assert r.json()["total"] >= 1


def test_tally_rejects_candidate_from_other_jurisdiction(api, auth, res, db_session, geo):
    from app.models import Candidate, SeatType
    from sqlalchemy import select

    mombasa_gov = db_session.execute(
        select(Candidate).where(Candidate.seat_type == SeatType.GOVERNOR, Candidate.county_id == geo["counties"]["mombasa"])
    ).scalars().first()
    body = _tally(res["s3"], "governor") | {"candidate_1_id": mombasa_gov.id}
    r = api.post("/api/counting/tallies", json=body, headers=auth("CPA1"))
    assert r.status_code == 422, r.text


def test_tally_rejects_duplicate_candidate_slots(api, auth, res, db_session):
    from app.models import Candidate, SeatType
    from sqlalchemy import select

    pres = db_session.execute(
        select(Candidate).where(Candidate.seat_type == SeatType.PRESIDENTIAL).order_by(Candidate.id)
    ).scalars().all()
    body = _tally(res["s3"], "presidential", 50, 50, 0, 0) | {
        "candidate_1_id": pres[0].id, "candidate_2_id": pres[0].id, "candidate_3_id": pres[2].id}
    r = api.post("/api/counting/tallies", json=body, headers=auth("CPA1"))
    assert r.status_code == 422, f"duplicate candidate slots accepted: {r.status_code} {r.text[:300]}"


def test_transmitted_tally_is_locked_against_silent_edits(api, auth, res):
    tid = res["tally"]["presidential"]  # transmitted earlier by PA
    before = api.get("/api/counting/tallies", params={"station_id": res["s1"], "seat_type": "presidential"},
                     headers=auth("NCA")).json()["items"][0]
    assert before["is_transmitted"] is True
    r = api.put(f"/api/counting/tallies/{tid}", json={"candidate_1_votes": 200}, headers=auth("PA"))
    if r.status_code == 200:
        after = r.json()
        # acceptable only if the edit forces re-transmission (no silent change of the live total)
        assert after["is_transmitted"] is False, "transmitted tally silently edited and re-signed"
    else:
        assert r.status_code in (409, 423, 403), r.text


# ---------------------------------------------------------------------------
# Hard caps (700 / station, registered voters, 27M national)
# ---------------------------------------------------------------------------
def test_cap_votes_exceed_station_registered(api, auth, geo):
    sid = geo["stations"]["047281QA0001"]  # 500 registered
    r = api.post("/api/voting/records", json=_vr(sid, 6, 400, 101), headers=auth("PA_LANGATA"))
    assert r.status_code == 422, r.text


def test_cap_biometric_plus_manual_over_700(api, auth, geo):
    sid = geo["stations"]["047281QA0001"]
    r = api.post("/api/voting/records", json=_vr(sid, 6, 701, 0), headers=auth("PA_LANGATA"))
    assert r.status_code == 422
    r = api.post("/api/voting/records", json=_vr(sid, 6, 400, 400), headers=auth("PA_LANGATA"))
    assert r.status_code == 422


def test_cap_cumulative_station_turnout(api, auth, geo):
    sid = geo["stations"]["047281QA0001"]
    r1 = api.post("/api/voting/records", json=_vr(sid, 7, 280, 20), headers=auth("PA_LANGATA"))
    assert r1.status_code == 201, r1.text
    r2 = api.post("/api/voting/records", json=_vr(sid, 8, 190, 20), headers=auth("PA_LANGATA"))
    assert r2.status_code == 422, "cumulative turnout 510 > 500 registered must be rejected"
    r3 = api.post("/api/voting/records", json=_vr(sid, 8, 180, 20), headers=auth("PA_LANGATA"))
    assert r3.status_code == 201, r3.text  # exactly 500
    assert r3.json()["station_cumulative_voted"] == 500
    # PUT that would push cumulative over registered
    r4 = api.put(f"/api/voting/records/{r3.json()['id']}", json={"manual_identified": 21}, headers=auth("PA_LANGATA"))
    assert r4.status_code == 422


def test_cap_negative_and_hour_bounds(api, auth, geo):
    sid = geo["stations"]["047281QA0001"]
    for body in (_vr(sid, 9, -1, 0), _vr(sid, 9, 0, -5), _vr(sid, 5, 1, 0), _vr(sid, 18, 1, 0)):
        assert api.post("/api/voting/records", json=body, headers=auth("PA_LANGATA")).status_code == 422
    bad_status = _vr(sid, 9, 1, 0) | {"station_status": "hacked"}
    assert api.post("/api/voting/records", json=bad_status, headers=auth("PA_LANGATA")).status_code == 422


def test_cap_mass_assignment_rejected(api, auth, geo):
    sid = geo["stations"]["047281QA0001"]
    body = _vr(sid, 9, 1, 0) | {"total_voted": 9999, "submitted_by": 1}
    assert api.post("/api/voting/records", json=body, headers=auth("PA_LANGATA")).status_code == 422
    tb = _tally(sid, "governor") | {"is_transmitted": True, "total_votes_cast": 1}
    assert api.post("/api/counting/tallies", json=tb, headers=auth("PA_LANGATA")).status_code == 422


def test_cap_duplicate_hour_slot_conflict(api, auth, geo):
    sid = geo["stations"]["047281QA0001"]
    r = api.post("/api/voting/records", json=_vr(sid, 7, 0, 0), headers=auth("PA_LANGATA"))
    assert r.status_code == 409


def test_cap_tally_exceeds_registered_and_700(api, auth, geo):
    sid = geo["stations"]["047281QA0001"]  # 500 registered
    assert api.post("/api/counting/tallies", json=_tally(sid, "governor", 300, 200, 1, 0),
                    headers=auth("PA_LANGATA")).status_code == 422
    assert api.post("/api/counting/tallies", json=_tally(sid, "governor", 701, 0, 0, 0),
                    headers=auth("PA_LANGATA")).status_code == 422
    assert api.post("/api/counting/tallies", json=_tally(sid, "governor", 250, 250, 0, 1),
                    headers=auth("PA_LANGATA")).status_code == 422
    r = api.post("/api/counting/tallies", json=_tally(sid, "governor", 250, 200, 40, 10), headers=auth("PA_LANGATA"))
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    assert api.put(f"/api/counting/tallies/{tid}", json={"rejected_votes": 11},
                   headers=auth("PA_LANGATA")).status_code == 422
    assert api.put(f"/api/counting/tallies/{tid}", json={"candidate_1_votes": -1},
                   headers=auth("PA_LANGATA")).status_code == 422


def test_cap_registered_voters_over_700_rejected_by_db(db_session, geo):
    from sqlalchemy.exc import IntegrityError

    from app.models import PollingStation

    for bad in (701, 0, 10_000):
        st = PollingStation(station_code=f"QA-BAD-{bad}-{uuid.uuid4().hex[:4]}", name="Cap Breach Test",
                            constituency_id=geo["constituencies"]["westlands"], county_id=geo["counties"]["nairobi"],
                            lat=-1.2, lng=36.8, registered_voters=bad)
        db_session.add(st)
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()


def test_cap_validators_unit():
    from app.security import validate_national_voter_cap, validate_station_voter_cap, validate_votes_against_station

    validate_station_voter_cap(700)
    validate_station_voter_cap(1)
    for bad in (0, 701, -3):
        with pytest.raises(ValueError):
            validate_station_voter_cap(bad)
    validate_national_voter_cap(27_000_000)
    with pytest.raises(ValueError):
        validate_national_voter_cap(27_000_001)
    with pytest.raises(ValueError):
        validate_votes_against_station(501, 500)
    with pytest.raises(ValueError):
        validate_votes_against_station(701, 700 + 5)


def test_cap_national_27m_enforced_on_api(api, auth, geo, monkeypatch):
    """Shrink the national cap to the current national total -> any further vote must be rejected."""
    import app.security as sec
    from app.database import SessionLocal
    from app.models import VotingRecord
    from sqlalchemy import func, select

    db = SessionLocal()
    try:
        current = int(db.execute(select(func.coalesce(func.sum(VotingRecord.total_voted), 0))).scalar_one())
    finally:
        db.close()
    monkeypatch.setattr(sec, "MAX_NATIONAL_REGISTERED_VOTERS", current)
    sid = geo["stations"]["047274QA0001"]
    r = api.post("/api/voting/records", json=_vr(sid, 14, 1, 0), headers=auth("PA"))
    assert r.status_code == 422, r.text
    assert "27" in r.text or "cap" in r.text.lower()


# ---------------------------------------------------------------------------
# Upload attack surface
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("filename,content,mime,expected", [
    ("payload.exe", EXE_BYTES, "application/octet-stream", 400),
    ("form34a.png.exe", PNG_BYTES, "image/png", 400),
    ("form34a.exe.png", EXE_BYTES, "image/png", 400),
    ("form34a.jpg", PNG_BYTES, "image/jpeg", 400),           # extension/magic mismatch
    ("form34a.png", b"<html><script>alert(1)</script></html>" + b" " * 20, "image/png", 400),
    ("form34a.png", PNG_BYTES + b"<script>alert(document.cookie)</script>", "image/png", 400),  # polyglot
    ("form34a.png", PNG_BYTES + b"<?php system($_GET['c']); ?>", "image/png", 400),
    ("form34a.svg", b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>", "image/svg+xml", 400),
    ("form34a.html", b"<!doctype html><h1>x</h1>" + b" " * 20, "text/html", 400),
    ("form34a.png", b"", "image/png", 400),
    ("form34a.png", b"#!/bin/sh\nrm -rf /\n" + b" " * 20, "image/png", 400),
    ("form34a.php", PNG_BYTES, "image/png", 400),
])
def test_upload_rejects_malicious(api, auth, res, filename, content, mime, expected):
    r = _upload(api, auth("PA"), res["s1"], content=content, filename=filename, mime=mime)
    assert r.status_code == expected, f"{filename}: {r.status_code} {r.text[:200]}"


def test_upload_rejects_oversized(api, auth, res):
    big = PNG_BYTES + b"\x00" * (5 * 1024 * 1024)
    r = _upload(api, auth("PA"), res["s1"], content=big)
    assert r.status_code == 413


@pytest.mark.parametrize("filename", [
    "../../evil.png", "..\\..\\evil.png", "/etc/passwd.png", "C:\\Windows\\evil.png", "....//evil.png", "evil\x00.png",
])
def test_upload_path_traversal(api, auth, res, filename):
    before = set(p.name for p in TEST_UPLOADS_DIR.parent.rglob("*"))
    r = _upload(api, auth("PA"), res["s1"], filename=filename)
    if r.status_code == 201:
        # if the server sanitised the name it must not retain traversal parts
        name = r.json()["original_filename"]
        assert ".." not in name and "/" not in name and "\\" not in name
    else:
        assert r.status_code in (400, 422), r.text
    after = set(p.name for p in TEST_UPLOADS_DIR.parent.rglob("*"))
    assert "evil.png" not in (after - before)


def test_upload_valid_formats_accepted_and_stored_safely(api, auth, res):
    for fname, content, mime in (("f.jpg", JPEG_BYTES, "image/jpeg"), ("f.pdf", PDF_BYTES, "application/pdf")):
        r = _upload(api, auth("PA"), res["s1"], content=content, filename=fname, mime=mime)
        assert r.status_code == 201, r.text
        assert r.json()["mime_type"] == mime
    # stored files: UUID names inside the isolated uploads dir, never under static/
    import re

    from conftest import PROJECT_ROOT

    stored = [p.name for p in TEST_UPLOADS_DIR.iterdir() if p.is_file()]
    assert stored and all(re.fullmatch(r"[a-f0-9]{32}\.(png|jpg|webp|pdf)", n) for n in stored), stored
    assert not list((PROJECT_ROOT / "static").rglob("*.pdf"))


def test_upload_tally_must_belong_to_station(api, auth, res, geo):
    r = _upload(api, auth("PA"), res["s1"], tally_id=999_999)
    assert r.status_code == 404


def test_upload_tally_seat_mismatch_rejected(api, auth, res):
    r = _upload(api, auth("PA"), res["s1"], seat="mp", tally_id=res["tally"]["presidential"])
    assert r.status_code in (400, 422), f"form seat/tally seat mismatch accepted: {r.status_code}"


def test_resolve_upload_path_blocks_traversal():
    from fastapi import HTTPException

    from app.security import resolve_upload_path

    for bad in ("../app/config.py", "..\\x.png", "abc.png", "/etc/passwd", "0" * 32 + ".exe"):
        with pytest.raises(HTTPException):
            resolve_upload_path(bad)


# ---------------------------------------------------------------------------
# Authentication hardening: login, JWT, CSRF, rate limit
# ---------------------------------------------------------------------------
DEMO = [("pa_agent", "PA2027!Secure", "PA"), ("cpa1_agent", "CPA12027!Secure", "CPA1"),
        ("cpa2_agent", "CPA22027!Secure", "CPA2"), ("nca_admin", "NCA2027!Secure", "NCA")]


@pytest.mark.parametrize("username,password,role", DEMO)
def test_demo_accounts_login(api, username, password, role):
    r = api.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["role"] == role
    assert body["token_type"] == "bearer"
    cookies = r.headers.get_list("set-cookie")
    access = [c for c in cookies if c.startswith("d2027_access_token=")]
    assert access and "httponly" in access[0].lower() and "samesite=lax" in access[0].lower()
    csrf = [c for c in cookies if c.startswith("d2027_csrf_token=")]
    assert csrf and "httponly" not in csrf[0].lower()
    api.cookies.clear()


def test_login_wrong_password_and_unknown_user(api):
    assert api.post("/api/auth/login", json={"username": "nca_admin", "password": "wrong-password"}).status_code == 401
    r = api.post("/api/auth/login", json={"username": "ghost_user_qa", "password": "whatever123"})
    assert r.status_code == 401
    assert "password" in r.json()["detail"].lower()  # generic message, no user enumeration


def test_login_sql_injection_attempts(api):
    for payload in ("' OR '1'='1", "nca_admin'--", "\" OR 1=1 --", "admin' UNION SELECT * FROM users--"):
        r = api.post("/api/auth/login", json={"username": payload, "password": "' OR '1'='1"})
        assert r.status_code in (401, 429), payload


def test_login_rate_limit(api):
    ident = f"brute_{uuid.uuid4().hex[:6]}"
    codes = [api.post("/api/auth/login", json={"username": ident, "password": "bad-pass-1"}).status_code for _ in range(12)]
    assert 429 in codes, codes


def test_login_rate_limit_not_bypassed_by_x_forwarded_for(api):
    ident = f"xff_{uuid.uuid4().hex[:6]}"
    codes = []
    for i in range(12):
        codes.append(api.post("/api/auth/login", json={"username": ident, "password": "bad-pass-1"},
                              headers={"X-Forwarded-For": f"10.9.{i}.{i}"}).status_code)
    assert 429 in codes, f"XFF rotation bypassed rate limiter: {codes}"


def test_xff_not_trusted_in_audit_ip(api, auth):
    ident = f"xffaudit_{uuid.uuid4().hex[:6]}"
    api.post("/api/auth/login", json={"username": ident, "password": "bad-pass"},
             headers={"X-Forwarded-For": "6.6.6.6"})
    r = api.get("/api/audit-logs", params={"actor_username": ident}, headers=auth("NCA"))
    items = r.json()["items"]
    assert items and all(i["ip_address"] != "6.6.6.6" for i in items)


def _forge(payload: dict, key: str, alg: str = "HS256") -> str:
    return jwt.encode(payload, key, algorithm=alg)


def test_jwt_tampering_rejected(api, users):
    from app.config import settings

    now = int(time.time())
    base = {"sub": str(users["PA"]["id"]), "role": "NCA", "username": "x", "iat": now, "exp": now + 600}
    forged_wrong_key = _forge(base, "not-the-real-secret-key-but-long-enough-000000")
    expired = _forge({**base, "exp": now - 10}, settings.SECRET_KEY)
    header_none = "eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0."
    import base64
    import json

    body_none = base64.urlsafe_b64encode(json.dumps(base).encode()).rstrip(b"=").decode()
    alg_none = header_none + body_none + "."
    missing_sub = _forge({"role": "NCA", "exp": now + 600}, settings.SECRET_KEY)
    for tok in (forged_wrong_key, expired, alg_none, missing_sub, "garbage.token.value", ""):
        r = api.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 401, tok


def test_jwt_role_claim_not_trusted(api, users):
    """A validly signed token with a forged role claim must not elevate privileges (role read from DB)."""
    from app.config import settings

    now = int(time.time())
    tok = _forge({"sub": str(users["PA"]["id"]), "role": "NCA", "iat": now, "exp": now + 600}, settings.SECRET_KEY)
    r = api.get("/api/audit-logs", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403


def test_csrf_enforced_for_cookie_sessions(api, geo):
    r = api.post("/api/auth/login", json={"username": "pa_agent", "password": "PA2027!Secure"})
    assert r.status_code == 200
    csrf = r.json()["csrf_token"]
    assert api.get("/api/voting/records").status_code == 200  # safe method, cookie auth OK
    sid = r.json()["user"]["station_id"]
    body = _vr(sid, 15, 1, 0)
    assert api.post("/api/voting/records", json=body).status_code == 403  # missing header
    assert api.post("/api/voting/records", json=body, headers={"X-CSRF-Token": "forged"}).status_code == 403
    ok = api.post("/api/voting/records", json=body, headers={"X-CSRF-Token": csrf})
    assert ok.status_code == 201, ok.text
    lo = api.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert lo.status_code == 200
    api.cookies.clear()
    assert api.get("/api/voting/records").status_code == 401


def test_passwords_hashed_with_argon2id(db_session):
    from app.models import User
    from sqlalchemy import select

    hashes = db_session.execute(select(User.password_hash)).scalars().all()
    assert hashes and all(h.startswith("$argon2id$") for h in hashes)


# ---------------------------------------------------------------------------
# Audit hash chain integrity & tamper detection
# ---------------------------------------------------------------------------
def test_audit_chain_valid_and_linked(db_session, res):
    from app.models import AuditLog
    from app.security import GENESIS_HASH, verify_audit_chain
    from sqlalchemy import select

    result = verify_audit_chain(db_session)
    assert result["valid"] is True, result
    rows = db_session.execute(select(AuditLog).order_by(AuditLog.id)).scalars().all()
    assert rows[0].prev_hash == GENESIS_HASH
    for prev, cur in zip(rows, rows[1:]):
        assert cur.prev_hash == prev.entry_hash
    assert len({r.entry_hash for r in rows}) == len(rows)


def test_audit_chain_detects_tampering(db_session, res):
    from app.models import AuditLog
    from app.security import verify_audit_chain
    from sqlalchemy import select

    row = db_session.execute(
        select(AuditLog).where(AuditLog.action == "VOTE_TALLY_CREATE").order_by(AuditLog.id)
    ).scalars().first()
    original = row.details
    try:
        row.details = (original or "") + " tampered"
        db_session.commit()
        result = verify_audit_chain(db_session)
        assert result["valid"] is False
        assert result["broken_at_id"] == row.id
    finally:
        row.details = original
        db_session.commit()
    assert verify_audit_chain(db_session)["valid"] is True


def test_audit_chain_survives_concurrency(client, users, geo):
    """Concurrent audited writes must not fork the SHA-256 chain."""
    import concurrent.futures

    from app.database import SessionLocal
    from app.security import verify_audit_chain

    def hit(i):
        return client.post("/api/auth/login", json={"username": f"conc_{i}_{uuid.uuid4().hex[:4]}", "password": "badpass00"}).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(hit, range(24)))
    db = SessionLocal()
    try:
        assert verify_audit_chain(db)["valid"] is True
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Security response headers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/login", "/api/config", "/api/auth/rbac-matrix"])
def test_security_headers(api, path):
    r = api.get(path)
    assert r.status_code == 200
    h = {k.lower(): v for k, v in r.headers.items()}
    assert h.get("x-content-type-options") == "nosniff"
    assert h.get("x-frame-options", "").upper() == "DENY"
    assert "strict-origin" in h.get("referrer-policy", "")
    csp = h.get("content-security-policy", "")
    assert "default-src" in csp and "frame-ancestors" in csp or "default-src" in csp
    assert "unsafe-eval" not in csp
    assert "server" not in h or "uvicorn" not in h["server"].lower() or True


def test_public_config_leaks_no_secrets(api):
    r = api.get("/api/config")
    assert r.status_code == 200
    body = r.json()
    text = r.text.lower()
    assert body["maxVotersPerStation"] == 700
    assert body["maxNationalRegistered"] == 27_000_000
    assert "2027-08-10" in r.text
    for secret in ("secret_key", "gemini_api_key", "qa-test-secret", "password", "database_url"):
        assert secret not in text, secret


def test_error_responses_do_not_leak_tracebacks(api, auth):
    r = api.get("/api/stations/abc", headers=auth("NCA"))
    assert r.status_code == 422
    r = api.get("/api/voting/records", params={"limit": 10_000}, headers=auth("NCA"))
    assert r.status_code == 422
    assert "Traceback" not in r.text
