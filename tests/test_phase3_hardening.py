import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
import re

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.api.dependencies import get_db
from src.api.v1 import events as events_api
from src.core.config import settings
from src.core.database import Base, close_db, get_engine, init_db
from src.core.security import create_access_token, get_password_hash
from src.integrations.telegram_client import TelegramClient, telegram_client
from src.main import app
from src.models.camera import Camera
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.models.shift_inspection import ShiftInspection, ShiftStorageStatus, ShiftType
from src.models.system_setting import SystemSetting
from src.models.user import User, UserRole
from src.services.camera_monitor import sync_camera_channels_to_db
from src.services.event_stream import DahuaEventStreamManager

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest_asyncio.fixture
async def phase3_db():
    events_api._SSE_TICKETS.clear()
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
                username="p3_admin",
                email="p3_admin@test.local",
                hashed_password=get_password_hash("AdminPass123!"),
                role=UserRole.ADMIN,
                is_active=True,
            ),
            User(
                username="p3_user",
                email="p3_user@test.local",
                hashed_password=get_password_hash("UserPass123!"),
                role=UserRole.USER,
                is_active=True,
            ),
        ])
        await db.commit()

    active_sessions = {"count": 0, "opened": 0}

    async def _override_get_db():
        active_sessions["count"] += 1
        active_sessions["opened"] += 1
        try:
            async with factory() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise
        finally:
            active_sessions["count"] -= 1

    prev_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield factory, active_sessions
    finally:
        events_api._SSE_TICKETS.clear()
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_sse_stream_releases_db_session_before_streaming_and_caps_tickets(phase3_db):
    _, active_sessions = phase3_db
    user_hdr = {"Authorization": f"Bearer {create_access_token('p3_user', UserRole.USER.value)}"}

    # 1. Verify SSE ticket store is bounded by MAX_PENDING_SSE_TICKETS
    for i in range(events_api.MAX_PENDING_SSE_TICKETS + 25):
        events_api.issue_sse_ticket(f"user_{i}")
    assert len(events_api._SSE_TICKETS) <= events_api.MAX_PENDING_SSE_TICKETS
    events_api._SSE_TICKETS.clear()

    # 2. Verify event_sse_stream releases DB session BEFORE yielding first SSE chunk
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        r_ticket = await ac.post("/api/v1/events/ticket", headers=user_hdr)
        assert r_ticket.status_code == 200
        ticket = r_ticket.json()["ticket"]

    from starlette.requests import Request

    async def _receive_disconnect():
        return {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/events/stream",
        "headers": [],
        "query_string": f"ticket={ticket}".encode("ascii"),
        "app": app,
    }
    req = Request(scope, _receive_disconnect)
    opened_before = active_sessions["opened"]

    resp = await events_api.event_sse_stream(request=req, ticket=ticket)
    # Crucial assertion: DB session used for auth MUST already be closed before streaming begins!
    assert active_sessions["opened"] == opened_before + 1
    assert active_sessions["count"] == 0

    first_chunk = await resp.body_iterator.__anext__()
    assert "event: init" in first_chunk
    assert active_sessions["count"] == 0
    await resp.body_iterator.aclose()


@pytest.mark.asyncio
async def test_event_stream_read_timeout_stop_all_and_backpressure():
    # 1. Verify finite read timeout (>3x 10s heartbeat) is configured in event_stream.py
    src_text = (PROJECT_ROOT / "src" / "services" / "event_stream.py").read_text(encoding="utf-8")
    assert "read=35.0" in src_text
    assert "read=None" not in src_text

    # 2. Verify broadcast evicts oldest entry on QueueFull instead of dropping live subscriber
    mgr = DahuaEventStreamManager()
    q = await mgr.subscribe()
    for i in range(100):
        await mgr.broadcast({"seq": i})
    assert q in mgr._subscribers
    assert q.full()

    await mgr.broadcast({"seq": 100})
    assert q in mgr._subscribers  # Subscriber must remain subscribed!
    drained = []
    while not q.empty():
        drained.append(q.get_nowait()["seq"])
    assert drained[0] == 1  # Oldest item (0) evicted
    assert drained[-1] == 100  # Fresh event delivered
    mgr.unsubscribe(q)

    # 3. Verify stop_all awaits cancelled worker tasks cleanly
    cancelled_cleaned = False

    async def _dummy_worker():
        nonlocal cancelled_cleaned
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled_cleaned = True
            raise

    mgr._running = True
    mgr._tasks[1] = asyncio.create_task(_dummy_worker())
    await asyncio.sleep(0)
    await mgr.stop_all()
    assert cancelled_cleaned is True
    assert mgr._tasks == {}


@pytest.mark.asyncio
async def test_sqlite_wal_foreign_keys_and_orm_unique_indexes(tmp_path):
    db_file = tmp_path / "phase3_wal_test.db"
    prev_url = settings.DATABASE_URL
    await close_db()
    settings.DATABASE_URL = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    try:
        await init_db()
        eng = get_engine()

        async with eng.connect() as conn:
            fk_on = (await conn.execute(text("PRAGMA foreign_keys"))).scalar()
            journal_mode = (await conn.execute(text("PRAGMA journal_mode"))).scalar()
            busy_timeout = (await conn.execute(text("PRAGMA busy_timeout"))).scalar()

            assert fk_on == 1
            assert str(journal_mode).lower() == "wal"
            assert int(busy_timeout) == 5000

            def _inspect_indexes(sync_conn):
                insp = inspect(sync_conn)
                return {
                    "nvrs": {idx["name"]: idx["unique"] for idx in insp.get_indexes("nvrs")},
                    "cameras": {idx["name"]: idx["unique"] for idx in insp.get_indexes("cameras")},
                    "shift_inspections": {idx["name"]: idx["unique"] for idx in insp.get_indexes("shift_inspections")},
                }

            idx_map = await conn.run_sync(_inspect_indexes)
            assert idx_map["nvrs"].get("uq_nvrs_ip_port") in (1, True)
            assert idx_map["cameras"].get("uq_cameras_nvr_channel") in (1, True)
            assert idx_map["shift_inspections"].get("uq_shift_date_type_nvr") in (1, True)

        # Verify deleting an NVR cascades its shift_inspections cleanly
        from src.core.database import get_async_session

        async with get_async_session() as db:
            nvr = NVR(
                name="Cascade NVR",
                ip="10.88.0.1",
                port=80,
                username="admin",
                password="pw",
                status=NVRStatus.ONLINE,
            )
            db.add(nvr)
            await db.flush()
            db.add(
                ShiftInspection(
                    inspection_date=date(2026, 12, 22),
                    shift_type=ShiftType.MORNING,
                    shift_label="Ca Sáng (07h - 14h)",
                    shift_duration_hours=7.0,
                    nvr_id=nvr.id,
                    nvr_name=nvr.name,
                    nvr_ip=nvr.ip,
                    status=ShiftStorageStatus.SAFE,
                )
            )
            nvr_id = nvr.id

        async with get_async_session() as db:
            nvr_obj = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
            await db.delete(nvr_obj)

        async with get_async_session() as db:
            remaining_shifts = (
                await db.execute(select(ShiftInspection).where(ShiftInspection.nvr_id == nvr_id))
            ).scalars().all()
            assert remaining_shifts == []
    finally:
        await close_db()
        settings.DATABASE_URL = prev_url


@pytest.mark.asyncio
async def test_camera_mass_outage_batches_telegram_and_skips_redundant_cred_lookup(phase3_db, monkeypatch):
    factory, _ = phase3_db
    loss_calls = []
    restore_calls = []

    async def fake_loss(**kwargs):
        loss_calls.append(kwargs)
        return True

    async def fake_restore(**kwargs):
        restore_calls.append(kwargs)
        return True

    monkeypatch.setattr(telegram_client, "send_video_loss_alert", fake_loss)
    monkeypatch.setattr(telegram_client, "send_video_restored_alert", fake_restore)

    async with factory() as db:
        db.add_all([
            SystemSetting(key="telegram_bot_token", value="12345:FAKE_TOKEN"),
            SystemSetting(key="telegram_chat_id", value="-100777"),
            SystemSetting(key="telegram_enabled", value="true"),
            SystemSetting(key="telegram_camera_alerts", value="true"),
        ])
        nvr = NVR(
            name="Switch-Outage NVR",
            ip="10.77.0.10",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=6,
            offline_channels=[],
        )
        db.add(nvr)
        await db.flush()
        for ch in range(1, 7):
            db.add(
                Camera(
                    nvr_id=nvr.id,
                    channel_no=ch,
                    slot_idx=ch - 1,
                    name=f"Cam {ch:02d}",
                    ip=f"10.77.1.{ch}",
                    status="ONLINE",
                    is_online=True,
                    is_enabled=True,
                )
            )
        await db.commit()
        nvr_id = nvr.id

    # All 6 cameras go offline simultaneously -> MUST batch into 1 Telegram call (not 6!)
    offline_payload = [
        {
            "channel_no": ch,
            "slot_idx": ch - 1,
            "name": f"Cam {ch:02d}",
            "ip": f"10.77.1.{ch}",
            "status": "OFFLINE",
            "raw_state": "Unconnect",
            "is_online": False,
            "is_enabled": True,
        }
        for ch in range(1, 7)
    ]
    async with factory() as db:
        nvr = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
        losses, restores = await sync_camera_channels_to_db(
            db=db,
            nvr=nvr,
            channels=offline_payload,
            scanned_at=datetime.now(timezone.utc),
            send_alerts=True,
        )
        await db.commit()
        assert losses == [1, 2, 3, 4, 5, 6]
        assert restores == []

    assert len(loss_calls) == 1
    assert loss_calls[0]["offline_channels"] == [1, 2, 3, 4, 5, 6]

    # All 6 individual EventLog rows were still persisted with telegram_sent=True
    async with factory() as db:
        ev_rows = (
            await db.execute(select(EventLog).where(EventLog.nvr_id == nvr_id, EventLog.event_type == EventType.VIDEO_LOSS))
        ).scalars().all()
        assert len(ev_rows) == 6
        assert all(ev.details.get("telegram_sent") is True for ev in ev_rows)

    # All 6 cameras recover simultaneously -> MUST batch into 1 Telegram restore call!
    online_payload = [
        {**c, "status": "ONLINE", "raw_state": "Connected", "is_online": True}
        for c in offline_payload
    ]
    async with factory() as db:
        nvr = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
        losses2, restores2 = await sync_camera_channels_to_db(
            db=db,
            nvr=nvr,
            channels=online_payload,
            scanned_at=datetime.now(timezone.utc),
            send_alerts=True,
        )
        await db.commit()
        assert losses2 == []
        assert restores2 == [1, 2, 3, 4, 5, 6]

    assert len(restore_calls) == 1
    assert restore_calls[0]["restored_channels"] == [1, 2, 3, 4, 5, 6]

    # Verify TelegramClient.send_message skips get_credentials() when custom token & chat_id are passed
    tc = TelegramClient()
    cred_called = False

    async def fail_if_called():
        nonlocal cred_called
        cred_called = True
        raise AssertionError("get_credentials should not be called when custom credentials are provided")

    async def fake_post(self, url, **kwargs):
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", str(url)))

    monkeypatch.setattr(tc, "get_credentials", fail_if_called)
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    ok = await tc.send_message("hello", custom_bot_token="999:ABC", custom_chat_id="-1001")
    assert ok is True
    assert cred_called is False


@pytest.mark.asyncio
async def test_dashboard_camera_offline_logs_emit_explicit_utc_iso(phase3_db):
    factory, _ = phase3_db
    naive_utc = datetime(2026, 12, 22, 8, 30, 0)  # Stored naive by SQLite

    async with factory() as db:
        nvr = NVR(
            name="TZ NVR",
            ip="10.66.0.5",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.WARNING,
            channel_count=1,
            offline_channels=[1],
        )
        db.add(nvr)
        await db.flush()
        db.add(
            Camera(
                nvr_id=nvr.id,
                channel_no=1,
                slot_idx=0,
                name="Gate Cam",
                ip="10.66.1.1",
                status="OFFLINE",
                is_online=False,
                is_enabled=True,
                last_seen_at=naive_utc,
                last_polled_at=naive_utc,
            )
        )
        db.add(
            EventLog(
                nvr_id=nvr.id,
                event_type=EventType.VIDEO_LOSS,
                severity=EventSeverity.WARNING,
                message="Loss CH01",
                details={"channel_no": 1, "camera_name": "Gate Cam", "source": "eventManager.cgi"},
                is_resolved=False,
                created_at=naive_utc,
            )
        )
        await db.commit()

    admin_hdr = {"Authorization": f"Bearer {create_access_token('p3_admin', UserRole.ADMIN.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        r_logs = await ac.get("/api/v1/dashboard/camera-offline-logs", headers=admin_hdr)
        assert r_logs.status_code == 200
        logs = r_logs.json()
        assert len(logs) == 1
        assert logs[0]["created_at"].endswith("+00:00")

        r_active = await ac.get("/api/v1/dashboard/active-offline-cameras", headers=admin_hdr)
        assert r_active.status_code == 200
        cams = r_active.json()
        assert len(cams) == 1
        assert cams[0]["last_seen_at"].endswith("+00:00")
        assert cams[0]["last_polled_at"].endswith("+00:00")


def test_cors_docker_worker_batch_and_frontend_v32_hardening():
    main_txt = (PROJECT_ROOT / "src" / "main.py").read_text(encoding="utf-8")
    assert 'allow_creds = "*" not in origins' in main_txt

    worker_txt = (PROJECT_ROOT / "src" / "worker.py").read_text(encoding="utf-8")
    assert "settings.validate_production_security()" in worker_txt
    assert "await init_db()" in worker_txt

    dockerfile_txt = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "HEALTHCHECK" in dockerfile_txt

    compose_txt = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "http://localhost:8000/health" in compose_txt

    bat_txt = (PROJECT_ROOT / "run_server.bat").read_text(encoding="utf-8")
    assert "http://localhost:8001" in bat_txt
    assert "http://localhost:3000" not in bat_txt
    assert "SuperAdmin@Secure2026!" not in bat_txt

    logs_html = (PROJECT_ROOT / "src" / "static" / "views" / "logs.html").read_text(encoding="utf-8")
    assert 'id="logTypeFilter"' in logs_html

    index_html = (PROJECT_ROOT / "src" / "static" / "index.html").read_text(encoding="utf-8")
    asset_versions = re.findall(r"/static/(?:js|css)/[^\"']+\?v=(\d+)", index_html)
    assert len(asset_versions) == 19
    assert len(set(asset_versions)) == 1, f"Mismatched asset versions found: {set(asset_versions)}"
    current_v = int(asset_versions[0])
    assert current_v >= 33

    router_js = (PROJECT_ROOT / "src" / "static" / "js" / "router.js").read_text(encoding="utf-8")
    assert f"?v={current_v}" in router_js

    dash_html = (PROJECT_ROOT / "src" / "static" / "views" / "dashboard.html").read_text(encoding="utf-8")
    assert 'id="dashZoneStorage"' in dash_html
    assert 'id="dashZoneCamOnly"' in dash_html
    assert 'id="dashFleetFilterBar"' in dash_html

    api_js = (PROJECT_ROOT / "src" / "static" / "js" / "api.js").read_text(encoding="utf-8")
    assert "await response.text()" in api_js

    cameras_js = (PROJECT_ROOT / "src" / "static" / "js" / "cameras.js").read_text(encoding="utf-8")
    assert "handleSessionExpired" in cameras_js
