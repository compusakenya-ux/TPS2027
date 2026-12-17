# Decision 2027 — Elections Control HQ

> **Kenya 2027 General Election Command Center** — Official IEBC Election Date: **Tuesday, August 10, 2027**  
> Full-stack FastAPI + SQLAlchemy 2.0 + Three.js 3D Command View + Google Maps/Leaflet + Gemini AI Electoral Analyst

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688.svg)](https://fastapi.tiangolo.com/)
[![DockerHub](https://img.shields.io/badge/docker-pkmombasa%2Fdecision--2027-2496ED.svg)](https://hub.docker.com/r/pkmombasa/decision-2027)
[![GCP Cloud Run](https://img.shields.io/badge/GCP-pkmombasa%20Cloud%20Run-4285F4.svg)](https://cloud.google.com/run)

---

## Table of Contents

1. [Overview & System Architecture](#overview--system-architecture)
2. [Verified IEBC 2027 Dataset & Hard Caps](#verified-iebc-2027-dataset--hard-caps)
3. [Dual Operational Modes (Voting & Counting)](#dual-operational-modes-voting--counting)
4. [Security Architecture & RBAC Permission Matrix](#security-architecture--rbac-permission-matrix)
5. [Local Quickstart (`uv` + Python 3.12+)](#local-quickstart-uv--python-312)
6. [Docker & DockerHub (`pkmombasa/decision-2027`)](#docker--dockerhub-pkmombasadecision-2027)
7. [GCP Cloud Run Staging & Production (`pkmombasa`)](#gcp-cloud-run-staging--production-pkmombasa)
8. [Testing & Security Audit Suite](#testing--security-audit-suite)

---

## Overview & System Architecture

**Decision 2027 — Elections Control HQ** is an end-to-end electoral operations, real-time turnout monitoring, statutory tally transmission, and AI-assisted telemetry platform engineered for Kenya's August 10, 2027 General Election.

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│                 Decision 2027 — Elections Control HQ (UI)                    │
│  ┌─────────────────────┐  ┌─────────────────────────┐  ┌──────────────────┐  │
│  │  Voting Mode (EAT)  │  │ Counting / Tally Mode   │  │ Three.js 3D HQ & │  │
│  │  • Hourly 06-17:00  │  │ • 5 Elective Seats      │  │ Live Kenya Map   │  │
│  │  • KIEMS vs Manual  │  │ • Forms 34A–38A Upload  │  │ • 47 County Bars │  │
│  │  • Stations Open    │  │ • Article 138 Tracker   │  │ • Bomas Arcs     │  │
│  └──────────┬──────────┘  └────────────┬────────────┘  └────────┬─────────┘  │
└─────────────┼──────────────────────────┼────────────────────────┼────────────┘
              │  HttpOnly JWT Cookie + X-CSRF-Token + Security Headers
┌─────────────▼──────────────────────────▼────────────────────────▼────────────┐
│                   FastAPI Application (`app/main.py`)                        │
│  • `auth_router.py`      — Login, RBAC Matrix, NCA User Admin, Audit & PDF   │
│  • `voting_router.py`    — Hourly Voting Records & Turnout Telemetry         │
│  • `counting_router.py`  — 5-Seat Tallies, Digital Transmit, Form Uploads    │
│  • `dashboard_router.py` — Geo Aggregation, 50k+ Stations, Sim, Gemini AI    │
└──────────────────────────┬───────────────────────────────┬───────────────────┘
                           │                               │
           ┌───────────────▼───────────────┐   ┌───────────▼──────────────┐
           │  SQLAlchemy 2.0 (SQLite WAL   │   │  Local/Volume Storage    │
           │  or PostgreSQL Production)    │   │  • `uploads/` (UUID)     │
           │  • 47 Counties / 290 Const.   │   │  • `data/seed/*.json.gz` │
           │  • 1,450 Wards / 52,751 Stns  │   │  • SHA-256 Hash Chain    │
           │  • 1,296 Real Kenyan Cand.    │   │  • ReportLab Audit PDF   │
           └───────────────────────────────┘   └──────────────────────────┘
```

### Key Project Structure

| Path | Responsibility |
| :--- | :--- |
| `app/config.py` | Central configuration, env vars, statutory form map, hard caps (`700` / `27,000,000`) |
| `app/database.py` | SQLAlchemy 2.0 engine (`SQLite WAL + foreign_keys=ON` & PostgreSQL pool support) |
| `app/models.py` | Core ORM models with DB-level `CHECK` constraints (`<= 700` voters/station) |
| `app/security.py` | Argon2id hashing, HttpOnly JWT, double-submit CSRF, 14-permission RBAC, magic-byte upload validator, SHA-256 hash-chained audit logger |
| `app/pdf_export.py` | ReportLab official Decision 2027 Audit Trail PDF generator |
| `app/routers/` | Modular REST routers (`auth_router`, `voting_router`, `counting_router`, `dashboard_router`) |
| `app/services/` | Live electoral simulation engine (`simulation.py`) & Gemini AI Electoral Analyst (`ai_analyst.py`) |
| `scripts/import_iebc_data.py` | Idempotent offline/online IEBC ETL & DB seeder (`~1.6s` from compact seed) |
| `scripts/kenya_leaders_data.py` | Structured dataset of real Kenyan incumbents, challengers & `Others` across all 5 seats |
| `data/seed/iebc_2027_seed.json.gz` | Compact **0.88 MB** pre-validated IEBC GIS & station seed committed for instant bootstrap |
| `templates/` & `static/` | Dark-glass Kenya tricolor Command HQ UI, Three.js 3D WebGL view, Google Maps/Leaflet, Chart.js |
| `tests/` | Comprehensive pytest suites (`test_security_rbac.py`, `test_data_integrity.py`, `test_api_e2e.py`) |

---

## Verified IEBC 2027 Dataset & Hard Caps

The repository ships with a verified, compact compressed seed (`data/seed/iebc_2027_seed.json.gz`, **0.88 MB**) derived from public IEBC GIS & polling station archives (`pitsolu/iebc-data`), rebuilding the full SQLite database offline in **~1.6 seconds**:

| Metric | Verified Value | Statutory / System Enforcement |
| :--- | ---: | :--- |
| **Counties** | **47** (`001`–`047`) | 47/47 IEBC GeoJSON centroids |
| **Constituencies** | **290** (`001`–`290`) | 290/290 IEBC GeoJSON centroids |
| **County Assembly Wards** | **1,450** (`0001`–`1450`) | Full ward coverage across Kenya |
| **Actual Named Polling Stations** | **52,751** | Real IEBC center/stream names; 100% GPS coords inside Kenya bbox `[-4.9, 5.2] × [33.9, 41.95]` |
| **Max Registered Voters / Station** | **≤ 700** (`MIN=1, MAX=700`) | Enforced at DB `CHECK` constraint + Pydantic schema + service layer |
| **National Registered Voters Cap** | **27,000,000** (exact) | Hard cap `<= 27,000,000` enforced nationally |
| **Pre-Loaded Real Candidates** | **1,296** | **Presidential** (3), **Governor** (141 = 47×3), **Senator** (141 = 47×3), **Women Rep** (141 = 47×3), **MP** (870 = 290×3) |

### Running the IEBC Data Importer

```bash
# Default: fast idempotent offline bootstrap from data/seed/iebc_2027_seed.json.gz (~1.6s)
uv run python scripts/import_iebc_data.py

# Force clean re-seed of geo & candidate tables
uv run python scripts/import_iebc_data.py --reset

# Rebuild the compressed seed from raw upstream IEBC archives in data/raw/
uv run python scripts/import_iebc_data.py --rebuild-seed
```

---

## Dual Operational Modes (Voting & Counting)

### 1. Voting Mode (06:00 – 17:00 EAT)
- **Race Leader & Turnout Telemetry**: Stations Opened/Closed/Pending out of 52,751, Total Ballots Cast (% of 27M Registered), and **Biometric Identified (KIEMS) vs. Manually Identified** breakdown.
- **Hourly Increments Explorer**: Interactive Chart.js hourly turnout curve (06:00–17:00 EAT) with cascading filters (`47 Counties → 290 Constituencies → 52,751 Stations`).
- **Dual Map & Three.js 3D Command View**: Live Google Maps Platform view (with automatic Leaflet dark-mode fallback when no API key is configured) plus an interactive WebGL **Three.js 3D Kenya Electoral Telemetry** view featuring 47 extruded county pillars and animated Bomas of Kenya transmission arcs.
- **Live Stream AI Analytic**: Gemini AI Electoral Analyst (`/api/chat`) aware of live hourly turnout velocity, KIEMS vs. manual identification ratios, and county anomalies (includes rich DB-grounded fallback when `GEMINI_API_KEY` is unset).

### 2. Transmission / Counting Mode (5 Elective Seats)
Single-select race switcher supporting all 5 constitutional elective seats with dedicated statutory forms:
1. **Presidential (`Form 34A`)**: `William Samoei Ruto (UDA)`, `Edwin Watenya Sifuna (LLM)`, `Others` — with live **Article 138(4)** tracker (`50% + 1` national votes AND `≥ 25%` in at least `24` counties).
2. **Governor (`Form 37A`)**: 47 counties × 3 pre-loaded real candidates.
3. **County Women Representative (`Form 36A`)**: 47 counties × 3 pre-loaded real candidates.
4. **Senator (`Form 38A`)**: 47 counties × 3 pre-loaded real candidates.
5. **Member of Parliament (`Form 35A`)**: 290 constituencies × 3 pre-loaded real candidates.

- **Two-Stage Tally Verification**: Tallies saved via `POST /api/counting/tallies` remain `is_transmitted=False` (excluded from public live totals) until authorized agents execute `POST /api/counting/tallies/{id}/transmit`, stamping a SHA-256 `digital_signature` and `transmitted_at`.
- **Statutory Form Uploads**: Hardened image/PDF upload (`PNG`, `JPEG`, `WEBP`, `PDF`; magic-byte verified; max `5 MB`; UUID filename stored outside `/static`).

---

## Security Architecture & RBAC Permission Matrix

All permissions are enforced **server-side** via FastAPI dependencies (`app/security.py`), paired with jurisdiction anti-IDOR scoping (`PA` → assigned station, `CPA1` → constituency, `CPA2` → county, `NCA` → national), Argon2id password hashing, `HttpOnly` `SameSite=Lax` JWT cookies, double-submit `X-CSRF-Token` validation, login rate limiting, security headers (`CSP`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`), and an immutable **SHA-256 hash-chained Audit Trail**.

### Exact 4-Role RBAC Matrix

| Capability / Action | `PA` (Party Agent) | `CPA1` (Constituency Agent) | `CPA2` (County Agent) | `NCA` (National Admin) |
| :--- | :---: | :---: | :---: | :---: |
| **Voting Record — POST** | ✅ | ❌ | ❌ | ❌ |
| **Voting Record — GET** | ✅ (Station) | ✅ (Constituency) | ✅ (County) | ✅ (National) |
| **Voting Record — PUT** | ✅ | ✅ | ❌ | ❌ |
| **Voting Record — DELETE** | ❌ | ❌ | ❌ | ✅ |
| **Votes Count — POST** | ✅ | ✅ | ❌ | ❌ |
| **Votes Count — GET** | ✅ (Station) | ✅ (Constituency) | ✅ (County) | ✅ (National) |
| **Votes Count — PUT** | ✅ | ✅ | ❌ | ❌ |
| **Votes Count — DELETE** | ❌ | ❌ | ❌ | ✅ |
| **Uploading Form Image** | ✅ | ✅ | ❌ | ❌ |
| **Deleting Uploaded Image** | ✅ | ✅ | ❌ | ❌ |
| **Transmit to Live Total Tally** | ✅ | ✅ | ❌ | ❌ |
| **Audit Trail — GET** | ❌ | ❌ | ✅ | ✅ |
| **Audit Trail — Print PDF** | ❌ | ❌ | ✅ | ✅ |
| **User & Role Allocation (RBAC Admin)** | ❌ | ❌ | ❌ | ✅ |
| **Live Simulation Controls (`POST /api/simulation/control`)** | ❌ | ❌ | ❌ | ✅ |

### Default Development Demo Accounts

Seeded automatically on first bootstrap (override via `.env` before staging/production):

| Username | Role | Scope | Dev Default Password |
| :--- | :--- | :--- | :--- |
| `pa_agent` | `PA` | Station `48359` (Westlands, Nairobi) | `PA2027!Secure` |
| `cpa1_agent` | `CPA1` | Constituency `274` (Westlands) | `CPA12027!Secure` |
| `cpa2_agent` | `CPA2` | County `047` (Nairobi City) | `CPA22027!Secure` |
| `nca_admin` | `NCA` | National Control Centre (All 47 Counties) | `NCA2027!Secure` |

---

## Local Quickstart (`uv` + Python 3.12+)

### Prerequisites
- [Python 3.12+](https://www.python.org/)
- [`uv`](https://docs.astral.sh/uv/) package manager

### 1. Clone & Configure Environment

```bash
git clone https://github.com/compusakenya-ux/tps2027.git
cd tps2027
cp .env.example .env
# Optional: edit .env to add GOOGLE_MAPS_API_KEY and GEMINI_API_KEY
```

### 2. Install Dependencies & Seed IEBC Database

```bash
uv sync
uv run python scripts/import_iebc_data.py
```

### 3. Launch Command Center

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
```

Open **`http://localhost:8080/login`** and sign in with any of the 4 demo roles (`nca_admin`, `cpa2_agent`, `cpa1_agent`, or `pa_agent`).

---

## Docker & DockerHub (`pkmombasa/decision-2027`)

The multi-stage `Dockerfile` builds a minimal non-root Python 3.12-slim image with `uv`, runs a built-in `/api/config` healthcheck on port `8080`, and idempotently seeds the 52,751-station database from `data/seed/iebc_2027_seed.json.gz` on container start.

### Run Locally with Docker Compose

```bash
cp .env.example .env
docker compose up --build -d
# Health check:
curl http://localhost:8080/api/config
```

Persistent named volumes (`decision2027_data` and `decision2027_uploads`) retain the SQLite database and uploaded statutory forms across restarts.

### Build & Push to DockerHub (`pkmombasa/decision-2027`)

```bash
docker login -u pkmombasa
docker build -t pkmombasa/decision-2027:latest .
docker push pkmombasa/decision-2027:latest
```

Or via the helper script:

```bash
./deploy-gcp.sh dockerhub
```

---

## GCP Cloud Run Staging & Production (`pkmombasa`)

Deployment is automated for GCP project **`pkmombasa`** via [`cloudbuild.yaml`](cloudbuild.yaml) and [`deploy-gcp.sh`](deploy-gcp.sh) with Google Secret Manager bindings for `SECRET_KEY`, `GOOGLE_MAPS_API_KEY`, and `GEMINI_API_KEY`.

### 1. Provision Secrets in GCP Secret Manager (One-Time)

```bash
gcloud config set project pkmombasa

# Generate and store production SECRET_KEY
python -c "import secrets; print(secrets.token_urlsafe(48))" \
  | gcloud secrets versions add decision2027-secret-key --data-file=-

# Store Google Maps Platform & Gemini API keys
printf '%s' "YOUR_GOOGLE_MAPS_KEY" \
  | gcloud secrets versions add decision2027-google-maps-key --data-file=-
printf '%s' "YOUR_GEMINI_API_KEY" \
  | gcloud secrets versions add decision2027-gemini-api-key --data-file=-
```

### 2. Deploy to Cloud Run

```bash
chmod +x deploy-gcp.sh

# Staging (service: decision-2027-staging, ENVIRONMENT=staging)
./deploy-gcp.sh staging

# Production (service: decision-2027, ENVIRONMENT=production, COOKIE_SECURE=true)
./deploy-gcp.sh production
```

> **Scaling Note:** For multi-instance horizontal Cloud Run production deployments, point `DATABASE_URL` to a managed **Cloud SQL (PostgreSQL)** instance and mount a **Cloud Storage FUSE** volume at `/app/uploads`.

---

## Testing & Security Audit Suite

Run the full automated pytest verification suite (**223/223 tests passing** — RBAC 14-permission matrix, security & upload hardening, SHA-256 audit chain integrity, IEBC 52,751-station DB invariants, and full E2E API/UI smoke tests):

```bash
uv run pytest -v
```

Run individual verification suites:

```bash
uv run pytest tests/test_security_rbac.py -v    # Priority #1 (165 tests): RBAC, CSRF, XFF-hardened rate limits, uploads, caps, PDF, hash chain
uv run pytest tests/test_data_integrity.py -v   # Priority #2 (42 tests): 47 counties, 290 constituencies, 52,751 stations, 27M/700 caps, 1,296 candidates
uv run pytest tests/test_api_e2e.py -v          # Priority #3 (16 tests): Voting Mode, 5-seat Counting Mode, Simulation, Gemini AI, Live UI assets
```

---

## License & Governance

Built for **Decision 2027 — Elections Control HQ** (`compusakenya-ux/tps2027`). Strictly enforces IEBC statutory polling station thresholds (`≤ 700` voters per stream) and the `27,000,000` national voter register ceiling.
