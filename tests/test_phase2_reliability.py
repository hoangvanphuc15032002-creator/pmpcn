from datetime import datetime, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pytest_asyncio
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.api.dependencies import get_db
from src.api.v1 import auth as auth_api
from src.core.config import (
    DEFAULT_JWT_SECRET_KEY,
    DEFAULT_SUPER_ADMIN_PASSWORD,
    Settings,
)
from src.core.database import Base
from src.core.security import create_access_token, get_password_hash
from src.main import app
from src.models.camera import Camera
from src.models.nvr import NVR, NVRStatus
from src.models.shift_inspection import ShiftType
from src.models.user import User, UserRole
from src.services.event_stream import DahuaEventStreamManager
from src.services.report_export_service import _resolve_utc_bounds, resolve_report_period
from src.services.shift_service import ShiftService
from src.services.system_settings_service import (
    SETTING_TELEGRAM_CHAT_ID,
    SystemSettingsService,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest_asyncio.fixture
async def phase2_db():
    auth_api._login_attempts.clear()
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as db:
        db.add_all([
            User(
                username="p2_super",
                email="p2_super@example.com",
                hashed_password=get_password_hash("SuperPass123!"),
                role=UserRole.SUPER_ADMIN,
                is_active=True,
            ),
            User(
                username="p2_admin",
                email="p2_admin@example.com",
                hashed_password=get_password_hash("AdminPass123!"),
                role=UserRole.ADMIN,
                is_active=True,
            ),
            User(
                username="p2_manager",
                email="p2_manager@example.com",
                hashed_password=get_password_hash("ManagerPass123!"),
                role=UserRole.MANAGER,
                is_active=True,
            ),
        ])
        await db.commit()

    async def _override_get_db():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    prev_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield factory, engine
    finally:
        auth_api._login_attempts.clear()
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


def test_production_security_guard_and_worker_profile():
    # Development permits default values
    dev_cfg = Settings(
        _env_file=None,
        ENVIRONMENT="development",
        JWT_SECRET_KEY=DEFAULT_JWT_SECRET_KEY,
        FIRST_SUPER_ADMIN_PASSWORD=DEFAULT_SUPER_ADMIN_PASSWORD,
    )
    dev_cfg.validate_production_security()

    # Production rejects default JWT_SECRET_KEY
    bad_jwt = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        JWT_SECRET_KEY=DEFAULT_JWT_SECRET_KEY,
        FIRST_SUPER_ADMIN_PASSWORD="StrongProdPassword#2026",
    )
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        bad_jwt.validate_production_security()

    # Production rejects default FIRST_SUPER_ADMIN_PASSWORD
    bad_pw = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        JWT_SECRET_KEY="a_very_strong_random_secret_key_for_prod_testing_only",
        FIRST_SUPER_ADMIN_PASSWORD=DEFAULT_SUPER_ADMIN_PASSWORD,
    )
    with pytest.raises(RuntimeError, match="FIRST_SUPER_ADMIN_PASSWORD"):
        bad_pw.validate_production_security()

    # Production accepts hardened secrets
    ok_prod = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        JWT_SECRET_KEY="a_very_strong_random_secret_key_for_prod_testing_only",
        FIRST_SUPER_ADMIN_PASSWORD="StrongProdPassword#2026",
    )
    ok_prod.validate_production_security()

    compose_text = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert 'profiles: ["worker"]' in compose_text
    assert "ENABLE_EMBEDDED_POLLERS" in compose_text


@pytest.mark.asyncio
async def test_system_settings_single_select_and_atomic_flush(phase2_db):
    factory, engine = phase2_db

    # Verify set_value flushes without committing caller's session
    async with factory() as db:
        await SystemSettingsService.set_value(SETTING_TELEGRAM_CHAT_ID, "-100999888", db=db)
        await db.rollback()

    async with factory() as db:
        val_after_rollback = await SystemSettingsService.get_value(SETTING_TELEGRAM_CHAT_ID, db=db)
        assert val_after_rollback is None

    # Persist real settings and count SELECT statements on get_telegram_config()
    async with factory() as db:
        await SystemSettingsService.update_telegram_config(
            chat_id="-100123456",
            enabled=True,
            morning_start="08:00",
            afternoon_start="16:00",
            db=db,
        )
        await db.commit()

    executed_sql = []

    def _track_sql(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            executed_sql.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _track_sql)
    try:
        async with factory() as db:
            cfg = await SystemSettingsService.get_telegram_config(db=db)
            assert cfg["chat_id"] == "-100123456"
            assert cfg["morning_start"] == "08:00"
            assert cfg["afternoon_start"] == "16:00"
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _track_sql)

    assert len(executed_sql) == 1, f"Expected 1 batch SELECT, got {len(executed_sql)}: {executed_sql}"


@pytest.mark.asyncio
async def test_login_rate_limiting_and_xff_spoof_protection(phase2_db):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 5 failed logins with spoofed rotating X-Forwarded-For headers must still count against real client IP
        for i in range(auth_api.LOGIN_MAX_ATTEMPTS):
            r = await ac.post(
                "/api/v1/auth/login",
                json={"username": "p2_admin", "password": "WrongPassword!"},
                headers={"X-Forwarded-For": f"10.0.0.{i + 1}"},
            )
            assert r.status_code == 401

        # 6th attempt must be rate-limited with 429
        r_blocked = await ac.post(
            "/api/v1/auth/login",
            json={"username": "p2_admin", "password": "AdminPass123!"},
            headers={"X-Forwarded-For": "10.0.0.99"},
        )
        assert r_blocked.status_code == 429

        # Clearing bucket allows valid login again
        auth_api._login_attempts.clear()
        r_ok = await ac.post(
            "/api/v1/auth/login",
            json={"username": "p2_admin", "password": "AdminPass123!"},
        )
        assert r_ok.status_code == 200
        assert "access_token" in r_ok.json()


@pytest.mark.asyncio
async def test_shifts_rbac_upload_limit_and_invalid_status(phase2_db):
    mgr_hdr = {"Authorization": f"Bearer {create_access_token('p2_manager', UserRole.MANAGER.value)}"}
    adm_hdr = {"Authorization": f"Bearer {create_access_token('p2_admin', UserRole.ADMIN.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # MANAGER cannot wipe shift history
        r_mgr = await ac.delete("/api/v1/shifts/clear-history", headers=mgr_hdr)
        assert r_mgr.status_code == 403

        # ADMIN can wipe shift history
        r_adm = await ac.delete("/api/v1/shifts/clear-history", headers=adm_hdr)
        assert r_adm.status_code == 200

        # Invalid status query returns HTTP 400 (not 500)
        r_bad_status = await ac.get("/api/v1/shifts/monthly?status=NOT_A_REAL_STATUS", headers=mgr_hdr)
        assert r_bad_status.status_code == 400

        # File upload >15MB rejected with HTTP 400 on /shifts/import/file
        oversized = b"A" * (15 * 1024 * 1024 + 128)
        r_big = await ac.post(
            "/api/v1/shifts/import/file",
            headers=mgr_hdr,
            files={"file": ("huge.csv", oversized, "text/csv")},
            data={"column_mapping": "{}"},
        )
        assert r_big.status_code == 400
        assert "15MB" in r_big.json()["detail"]


@pytest.mark.asyncio
async def test_super_admin_cannot_self_deactivate_or_self_demote(phase2_db):
    factory, _ = phase2_db
    async with factory() as db:
        super_user = (await db.execute(select(User).where(User.username == "p2_super"))).scalar_one()
        super_id = super_user.id

    super_hdr = {"Authorization": f"Bearer {create_access_token('p2_super', UserRole.SUPER_ADMIN.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # Listing users without role param works with Optional[UserRole]
        r_list = await ac.get("/api/v1/users", headers=super_hdr)
        assert r_list.status_code == 200
        assert len(r_list.json()) >= 3

        # Self-deactivation blocked
        r_deact = await ac.put(
            f"/api/v1/users/{super_id}",
            headers=super_hdr,
            json={"is_active": False},
        )
        assert r_deact.status_code == 403

        # Self-demotion blocked
        r_demote = await ac.put(
            f"/api/v1/users/{super_id}",
            headers=super_hdr,
            json={"role": "ADMIN"},
        )
        assert r_demote.status_code == 403


@pytest.mark.asyncio
async def test_csv_export_neutralizes_formula_injection(phase2_db):
    factory, _ = phase2_db
    async with factory() as db:
        nvr = NVR(
            name="=HYPERLINK(\"http://evil\",\"NVR1\")",
            ip="192.168.10.20",
            port=80,
            username="admin",
            password="enc",
            status=NVRStatus.ONLINE,
        )
        db.add(nvr)
        await db.flush()
        db.add(
            Camera(
                nvr_id=nvr.id,
                channel_no=1,
                slot_idx=0,
                name="+CMD|' /C calc'!A0",
                ip="192.168.10.101",
                status="ONLINE",
                raw_state="@SUM(A1:A2)",
                is_online=True,
                is_enabled=True,
            )
        )
        await db.commit()

    adm_hdr = {"Authorization": f"Bearer {create_access_token('p2_admin', UserRole.ADMIN.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        res = await ac.get("/api/v1/cameras/export", headers=adm_hdr)
        assert res.status_code == 200
        body = res.content.decode("utf-8-sig")
        assert "'=HYPERLINK(" in body
        assert "'+CMD|" in body
        assert "'@SUM(A1:A2)" in body


def test_dynamic_shift_hours_and_report_timezone_bounds():
    # Default boundaries preserve exact legacy labels & durations
    s_type, s_label, s_dur = ShiftService.get_current_shift_type(datetime(2026, 12, 17, 9, 0))
    assert s_type == ShiftType.MORNING
    assert s_label == "Ca Sáng (07h - 14h)"
    assert s_dur == 7.0

    # Custom boundaries (08:00 - 16:30 -> 8.5h morning, 15.5h afternoon)
    s_type2, s_label2, s_dur2 = ShiftService.get_current_shift_type(
        datetime(2026, 12, 17, 15, 0),
        morning_start="08:00",
        afternoon_start="16:30",
    )
    assert s_type2 == ShiftType.MORNING
    assert s_label2 == "Ca Sáng (08h - 16:30)"
    assert s_dur2 == 8.5

    s_type3, s_label3, s_dur3 = ShiftService.get_current_shift_type(
        datetime(2026, 12, 17, 17, 0),
        morning_start="08:00",
        afternoon_start="16:30",
    )
    assert s_type3 == ShiftType.AFTERNOON
    assert s_label3 == "Ca Chiều (16:30 - 08h)"
    assert s_dur3 == 15.5

    # Report bounds return aware UTC for PostgreSQL and naive UTC for SQLite
    period = resolve_report_period(mode="month", month=12, year=2026)
    assert period["utc_start_aware"].tzinfo == timezone.utc
    assert period["utc_start_naive"].tzinfo is None

    fake_pg_db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    fake_sqlite_db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
    pg_start, pg_end = _resolve_utc_bounds(fake_pg_db, period)
    sq_start, sq_end = _resolve_utc_bounds(fake_sqlite_db, period)
    assert pg_start.tzinfo == timezone.utc and pg_end.tzinfo == timezone.utc
    assert sq_start.tzinfo is None and sq_end.tzinfo is None


@pytest.mark.asyncio
async def test_event_stream_respects_check_storage_false(phase2_db):
    factory, _ = phase2_db
    async with factory() as db:
        nvr = NVR(
            name="CamOnly-NVR",
            ip="192.168.20.50",
            port=80,
            username="admin",
            password="enc",
            check_storage=False,
            status=NVRStatus.WARNING,
            offline_channels=[1],
            hdd_status=[{"is_error": True, "permission_denied": True}],
        )
        db.add(nvr)
        await db.flush()
        db.add(
            Camera(
                nvr_id=nvr.id,
                channel_no=1,
                slot_idx=0,
                name="Gate Cam",
                ip="192.168.20.101",
                status="OFFLINE",
                is_online=False,
                is_enabled=True,
            )
        )
        await db.commit()
        nvr_id = nvr.id

    manager = DahuaEventStreamManager()
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _test_session():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    with patch("src.services.event_stream.get_async_session", _test_session):
        await manager._update_camera_state(
            nvr_id=nvr_id,
            nvr_name="CamOnly-NVR",
            channel_no=1,
            action="Stop",
            now=datetime.now(timezone.utc),
        )

    async with factory() as db:
        refreshed = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
        assert refreshed.offline_channels == []
        assert refreshed.status == NVRStatus.ONLINE


def test_alembic_001_002_003_chain_and_frontend_cameras_js():
    def _load_migration(filename: str):
        path = PROJECT_ROOT / "alembic" / "versions" / filename
        spec = importlib.util.spec_from_file_location(filename.replace(".py", ""), path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    m001 = _load_migration("001_initial_schema.py")
    m002 = _load_migration("002_camera_monitoring_upgrade.py")
    m003 = _load_migration("003_complete_schema_and_constraints.py")
    assert m003.down_revision == m002.revision

    sync_engine = create_engine("sqlite:///:memory:")
    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            m001.upgrade()
            m002.upgrade()
            m003.upgrade()
            # Idempotent second run must not raise
            m003.upgrade()

        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert {"users", "nvrs", "event_logs", "cameras", "shift_inspections", "system_settings", "camera_scan_histories"}.issubset(tables)
        nvr_cols = {c["name"] for c in insp.get_columns("nvrs")}
        assert "check_storage" in nvr_cols
        assert any(idx["name"] == "uq_nvrs_ip_port" and idx["unique"] for idx in insp.get_indexes("nvrs"))
        assert any(idx["name"] == "uq_cameras_nvr_channel" and idx["unique"] for idx in insp.get_indexes("cameras"))
        assert any(idx["name"] == "uq_shift_date_type_nvr" and idx["unique"] for idx in insp.get_indexes("shift_inspections"))
    sync_engine.dispose()

    cameras_js = (PROJECT_ROOT / "src" / "static" / "js" / "cameras.js").read_text(encoding="utf-8")
    assert "URL.revokeObjectURL" in cameras_js
    assert "renderNvrsList(NvrPageState.items)" in cameras_js
    assert "renderNvrsList(AppState.nvrs)" not in cameras_js
