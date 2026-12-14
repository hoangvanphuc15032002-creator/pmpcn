# NVR Management System Backend

[![Python Version](https://img.shields.io/badge/python-3.13-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-336791.svg)](https://www.postgresql.org/)
[![Redis](https://img.shields.io/badge/Redis-7-DC382D.svg)](https://redis.io/)
[![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0-red.svg)](https://www.sqlalchemy.org/)

Production-ready, highly modular Dahua Network Video Recorder (NVR) Management System backend built with **Python 3.13**, **FastAPI**, **PostgreSQL 17**, **Redis 7**, **SQLAlchemy 2 (async)**, and **`arq`** background task queues.

---

## Key Features

- **Role-Based Access Control (RBAC):** JWT-based authentication featuring 4 roles:
  - `SUPER_ADMIN`: Full user administration, NVR configuration, and system monitoring.
  - `ADMIN`: NVR device CRUD, manual health poll triggers, and incident resolution.
  - `MANAGER`: Operational metrics, dashboard analytics, and alert triage.
  - `USER`: Read-only access to surveillance device health and status.
- **NVR Management (CRUD):** Complete API for adding, updating, removing, and testing Dahua NVR devices (target IP, port, credentials, location).
- **Asynchronous Health Polling (`arq`):** Periodic background worker polling Dahua HTTP CGI endpoints (`/cgi-bin/`) using HTTP Digest Authentication (RFC 2617) to track:
  - Online/Offline connectivity
  - Storage drive status (HDD errors, capacities, degradation)
  - Camera video loss detection across physical and remote IPC channels
- **Executive Dashboard & Real-Time Stats:** Aggregates total devices, camera counts, degraded drives, uptime percentages, and recent alerts.
- **Telegram Incident Alerting:** Sends formatted alerts with severity badges to Telegram groups when state transitions occur (device offline, drive failure, video loss).
- **Strict Configuration Security:** Zero hardcoded secrets; configuration validated through `pydantic-settings` from `.env`.

---

## Directory Structure

```
.
├── src/
│   ├── __init__.py
│   ├── main.py                     # FastAPI application entrypoint & lifespan
│   ├── worker.py                   # arq worker entrypoint for cron jobs
│   ├── core/
│   │   ├── config.py               # Pydantic BaseSettings (.env loader)
│   │   ├── security.py             # Password hashing (bcrypt) & JWT validation
│   │   ├── database.py             # AsyncEngine & async_sessionmaker (SQLAlchemy 2)
│   │   └── exceptions.py           # Unified application exceptions & error handlers
│   ├── models/                     # SQLAlchemy 2 Declarative Models
│   │   ├── __init__.py
│   │   ├── user.py                 # User entity & UserRole enum
│   │   ├── nvr.py                  # NVR entity, status, HDD & channel tracking
│   │   └── event_log.py            # Historical audit log for state transitions & alerts
│   ├── schemas/                    # Pydantic validation schemas
│   │   ├── user_schema.py
│   │   ├── nvr_schema.py
│   │   └── stat_schema.py
│   ├── api/
│   │   ├── dependencies.py         # DB session, JWT decoding, RoleChecker class
│   │   └── v1/
│   │       ├── auth.py             # Login & current user profile
│   │       ├── users.py            # User management (SUPER_ADMIN)
│   │       ├── nvrs.py             # NVR management & manual polling
│   │       └── dashboard.py        # Aggregated stats & incident log query
│   ├── integrations/
│   │   ├── dahua_client.py         # Async HTTP Digest Auth client for Dahua CGI
│   │   └── telegram_client.py      # Async Telegram Bot API alerting client
│   └── services/
│       └── nvr_poller.py           # Core business logic for polling NVRs & logging
├── docs/
│   ├── actions/
│   │   ├── api_flows.md            # Sequence diagrams & RBAC matrix
│   │   └── dahua_cgi_parsing.md    # Dahua CGI endpoints & response parser rules
│   └── playbooks/
│       ├── it_helpdesk_sop.md      # IT Helpdesk operational runbooks
│       └── deployment_guide.md     # Production deployment instructions
├── alembic/                        # Database migration scripts
│   ├── env.py
│   ├── script.py.mako
│   └── versions/
│       └── 001_initial_schema.py
├── alembic.ini
├── pyproject.toml                  # Project dependencies managed with uv
├── .env.example                    # Environment variables template
├── .gitignore
├── Dockerfile                      # Multi-stage python:3.13-slim build
└── docker-compose.yml              # PostgreSQL 17, Redis 7, web & worker stack
```

---

## Quickstart with Docker Compose

1. **Configure Environment:**
   ```bash
   cp .env.example .env
   # Edit .env with your credentials
   ```

2. **Start the Stack:**
   ```bash
   docker compose up -d --build
   ```

3. **Verify Services:**
   - FastAPI Docs (Swagger UI): `http://localhost:8000/api/v1/docs`
   - ReDoc: `http://localhost:8000/api/v1/redoc`
   - Healthcheck: `http://localhost:8000/health`

4. **Default Initial Super Admin:**
   - **Username:** `superadmin`
   - **Password:** `SuperAdmin@Secure2026!`
   *(Configurable in `.env` via `FIRST_SUPER_ADMIN_USERNAME` and `FIRST_SUPER_ADMIN_PASSWORD`)*

