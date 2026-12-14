# Production Deployment Guide

This guide describes how to deploy the NVR Management System backend using Docker Compose, PostgreSQL 17, Redis 7, and Python 3.13.

---

## 1. Prerequisites

- **Docker:** Engine 24.0+ / Compose v2.20+
- **Host Resources:**
  - 2+ CPU Cores
  - 4 GB RAM minimum
  - 20 GB Storage for application logs and database records
- **Network Requirements:**
  - Ingress port 8000 accessible to authorized clients / web frontend
  - Outbound access from `worker` container to NVR IP addresses (Port 80/443)
  - Outbound internet access to `api.telegram.org:443` (for Telegram alerting)

---

## 2. Quickstart Deployment

### Step 1: Clone & Configure Environment
```bash
# Copy template configuration
cp .env.example .env

# Edit .env with production credentials
nano .env
```
Ensure you change:
- `POSTGRES_PASSWORD`: Use a strong random password.
- `JWT_SECRET_KEY`: Generate via `openssl rand -hex 32`.
- `FIRST_SUPER_ADMIN_PASSWORD`: Strong master password.
- `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID`: Your alert channel.

### Step 2: Build & Start Containers
```bash
# Build multi-stage Python 3.13 image and run in detached mode
docker compose up -d --build
```

### Step 3: Verify Container Health
```bash
docker compose ps
```
All four services (`nvr_web`, `nvr_worker`, `nvr_postgres`, `nvr_redis`) should report `Up (healthy)`.

### Step 4: Run Alembic Database Migrations
The web application automatically bootstraps tables and the default Super Admin user on startup. To apply or upgrade Alembic migrations explicitly:
```bash
docker compose exec web alembic upgrade head
```

---

## 3. Production Service Architecture

```
Internet / Intranet
       │
       ▼
 [ Reverse Proxy (Nginx / Caddy / Traefik) ]
       │
       ├─► [ nvr_web (FastAPI - Port 8000) ] ──► [ nvr_postgres (PostgreSQL 17) ]
       │                                                     ▲
       │                                                     │
       └─► [ nvr_worker (arq background tasks) ] ────────────┤
                     │                                       │
                     ├─► [ nvr_redis (Redis 7) ] ────────────┘
                     │
                     ├─► [ Surveillance Subnet: Dahua NVRs ]
                     │
                     └─► [ Telegram Bot API ]
```

---

## 4. Operational Monitoring & Logs

### Viewing Logs:
```bash
# View live web server logs
docker compose logs -f web

# View live background polling worker logs
docker compose logs -f worker

# View database query logs
docker compose logs -f db
```

### Database Backup:
```bash
# Perform compressed backup of PostgreSQL database
docker compose exec -t db pg_dump -U nvr_admin -d nvr_management | gzip > backup_$(date +%Y%m%d_%H%M%S).sql.gz
```

### Database Restore:
```bash
gunzip -c backup_YYYYMMDD_HHMMSS.sql.gz | docker compose exec -i db psql -U nvr_admin -d nvr_management
```

