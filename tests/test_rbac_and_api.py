import os
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

# Override database URL to SQLite before importing app modules
from src.core.config import settings
settings.DATABASE_URL = "sqlite+aiosqlite:///:memory:"

from src.api.dependencies import get_db
from src.core.database import Base
from src.core.security import create_access_token, get_password_hash
from src.main import app
from src.models.camera import Camera
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.models.shift_inspection import ShiftInspection, ShiftStorageStatus, ShiftType
from src.models.system_setting import SystemSetting
from src.models.user import User, UserRole

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

test_engine = create_async_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
    echo=False,
)
session_factory = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


async def override_get_db():
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


app.dependency_overrides[get_db] = override_get_db


@pytest_asyncio.fixture(autouse=True)
async def setup_test_db():
    """Create all tables before each test and drop after."""
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Seed baseline users with valid TLD emails
    async with session_factory() as session:
        users = [
            User(
                username="super_tester",
                email="super@example.com",
                hashed_password=get_password_hash("SuperPass123!"),
                role=UserRole.SUPER_ADMIN,
                is_active=True,
            ),
            User(
                username="admin_tester",
                email="admin@example.com",
                hashed_password=get_password_hash("AdminPass123!"),
                role=UserRole.ADMIN,
                is_active=True,
            ),
            User(
                username="manager_tester",
                email="manager@example.com",
                hashed_password=get_password_hash("ManagerPass123!"),
                role=UserRole.MANAGER,
                is_active=True,
            ),
            User(
                username="user_tester",
                email="user@example.com",
                hashed_password=get_password_hash("UserPass123!"),
                role=UserRole.USER,
                is_active=True,
            ),
        ]
        session.add_all(users)
        await session.commit()

    yield

    from src.services.event_stream import event_stream_manager
    await event_stream_manager.stop_all()

    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
def auth_headers():
    def _make_headers(role: UserRole, username: str = "test_user"):
        token = create_access_token(subject=username, role=role.value)
        return {"Authorization": f"Bearer {token}"}
    return _make_headers


@pytest.mark.asyncio
async def test_auth_login_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # Valid login
        resp = await ac.post(
            "/api/v1/auth/login",
            json={"username": "super_tester", "password": "SuperPass123!"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "access_token" in data
        assert data["user"]["role"] == "SUPER_ADMIN"

        # Invalid login
        bad_resp = await ac.post(
            "/api/v1/auth/login",
            json={"username": "super_tester", "password": "WrongPassword!"},
        )
        assert bad_resp.status_code == 401


@pytest.mark.asyncio
async def test_rbac_user_management(auth_headers):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        super_headers = auth_headers(UserRole.SUPER_ADMIN, "super_tester")
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")
        user_headers = auth_headers(UserRole.USER, "user_tester")

        # 1. SUPER_ADMIN can list users
        resp_super = await ac.get("/api/v1/users", headers=super_headers)
        assert resp_super.status_code == 200
        assert len(resp_super.json()) >= 4

        # 2. ADMIN is forbidden from user management
        resp_admin = await ac.get("/api/v1/users", headers=admin_headers)
        assert resp_admin.status_code == 403

        # 3. USER is forbidden from user management
        resp_user = await ac.get("/api/v1/users", headers=user_headers)
        assert resp_user.status_code == 403


@pytest.mark.asyncio
async def test_nvr_crud_and_rbac(auth_headers):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")
        user_headers = auth_headers(UserRole.USER, "user_tester")

        # 1. USER cannot create NVR (Forbidden)
        resp_create_user = await ac.post(
            "/api/v1/nvrs",
            json={
                "name": "Gate NVR",
                "ip": "192.168.1.50",
                "port": 80,
                "username": "admin",
                "password": "Password123",
                "location": "North Gate",
            },
            headers=user_headers,
        )
        assert resp_create_user.status_code == 403

        # 2. ADMIN can create NVR
        resp_create_admin = await ac.post(
            "/api/v1/nvrs",
            json={
                "name": "Gate NVR",
                "ip": "192.168.1.50",
                "port": 80,
                "username": "admin",
                "password": "Password123",
                "location": "North Gate",
            },
            headers=admin_headers,
        )
        assert resp_create_admin.status_code == 201
        created_nvr = resp_create_admin.json()
        nvr_id = created_nvr["id"]
        assert created_nvr["name"] == "Gate NVR"
        assert created_nvr["ip"] == "192.168.1.50"

        # 3. USER can read/list NVRs
        resp_list = await ac.get("/api/v1/nvrs", headers=user_headers)
        assert resp_list.status_code == 200
        data = resp_list.json()
        assert data["total"] == 1
        assert data["items"][0]["name"] == "Gate NVR"

        # 4. ADMIN can update NVR
        resp_update = await ac.put(
            f"/api/v1/nvrs/{nvr_id}",
            json={"location": "North Gate - Building 2"},
            headers=admin_headers,
        )
        assert resp_update.status_code == 200
        assert resp_update.json()["location"] == "North Gate - Building 2"

        # 5. ADMIN can delete NVR
        resp_delete = await ac.delete(f"/api/v1/nvrs/{nvr_id}", headers=admin_headers)
        assert resp_delete.status_code == 204


@pytest.mark.asyncio
async def test_dashboard_stats_and_rbac(auth_headers):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        manager_headers = auth_headers(UserRole.MANAGER, "manager_tester")
        user_headers = auth_headers(UserRole.USER, "user_tester")

        # Seed an NVR and EventLog
        async with session_factory() as session:
            nvr = NVR(
                name="Server Room NVR",
                ip="10.0.0.100",
                port=80,
                username="admin",
                password="pw",
                status=NVRStatus.ONLINE,
                channel_count=16,
                offline_channels=[3],
                hdd_status=[{"id": "disk0", "state": "Normal", "is_error": False}],
            )
            session.add(nvr)
            await session.flush()

            event = EventLog(
                nvr_id=nvr.id,
                event_type=EventType.VIDEO_LOSS,
                severity=EventSeverity.WARNING,
                message="Video loss on CH-3",
                details={"channels": [3]},
                is_resolved=False,
            )
            session.add(event)
            await session.commit()

        # 1. USER cannot access dashboard (Forbidden)
        resp_user = await ac.get("/api/v1/dashboard/stats", headers=user_headers)
        assert resp_user.status_code == 403

        # 2. MANAGER can access dashboard
        resp_mgr = await ac.get("/api/v1/dashboard/stats", headers=manager_headers)
        assert resp_mgr.status_code == 200
        stats = resp_mgr.json()
        assert stats["total_nvrs"] == 1
        assert stats["online_nvrs"] == 1
        assert stats["total_channels"] == 16
        assert stats["offline_cameras"] == 1
        assert stats["hdd_error_count"] == 0
        assert stats["system_uptime_percentage"] == 100.0
        assert len(stats["recent_alerts"]) == 1
        assert stats["recent_alerts"][0]["event_type"] == "VIDEO_LOSS"
        assert len(stats["nvr_storage_breakdown"]) == 1
        assert stats["nvr_storage_breakdown"][0]["nvr_name"] == "Server Room NVR"

        # 3. Verify /dashboard/events listing and PATCH /dashboard/events/{id}/resolve
        resp_events = await ac.get("/api/v1/dashboard/events?limit=100", headers=manager_headers)
        assert resp_events.status_code == 200
        events_list = resp_events.json()
        assert isinstance(events_list, list)
        assert len(events_list) == 1
        event_id = events_list[0]["id"]
        assert events_list[0]["is_resolved"] is False

        resp_resolve = await ac.patch(f"/api/v1/dashboard/events/{event_id}/resolve", headers=manager_headers)
        assert resp_resolve.status_code == 200
        assert resp_resolve.json()["is_resolved"] is True


@pytest.mark.asyncio
async def test_web_ui_root():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.get("/")
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "")
        assert "NVR SOC CENTER" in resp.text


@pytest.mark.asyncio
async def test_camera_matrix_endpoints():
    """Verify 32-channel visual matrix retrieval and status breakdown."""
    async with session_factory() as db:
        user = User(
            username="sec_admin",
            email="secadmin@test.local",
            hashed_password=get_password_hash("SecPass123!"),
            role=UserRole.ADMIN,
            is_active=True,
        )
        db.add(user)

        nvr = NVR(
            name="HQ SOC NVR",
            ip="192.168.1.50",
            port=80,
            username="admin",
            password="pwd",
            status=NVRStatus.ONLINE,
            channel_count=32,
            offline_channels=[6, 14],
        )
        db.add(nvr)
        await db.flush()

        for ch in range(1, 33):
            is_off = ch in [6, 14]
            is_empty = ch in [2, 12, 26]
            st = "UNASSIGNED" if is_empty else ("OFFLINE" if is_off else "ONLINE")
            cam = Camera(
                nvr_id=nvr.id,
                channel_no=ch,
                slot_idx=ch - 1,
                name=f"Camera {ch:02d}" if not is_empty else f"Kênh {ch}",
                ip=f"192.168.1.{ch + 10}" if not is_empty else "",
                device_type="IPC-HFW1831E" if not is_empty else "",
                status=st,
                is_online=(st == "ONLINE"),
                is_enabled=True,
            )
            db.add(cam)
        await db.commit()

    token = create_access_token(subject="sec_admin", role="ADMIN")
    headers = {"Authorization": f"Bearer {token}"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.get("/api/v1/nvrs/1/cameras", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["nvr_id"] == 1
        assert data["total_slots"] == 32
        assert data["total_configured"] == 29
        assert data["online_count"] == 27
        assert data["offline_count"] == 2
        assert data["unassigned_count"] == 3
        assert len(data["channels"]) == 32
        assert data["channels"][5]["status"] == "OFFLINE"  # ch 6
        assert data["channels"][1]["status"] == "UNASSIGNED"  # ch 2
        assert data["channels"][0]["status"] == "ONLINE"  # ch 1


@pytest.mark.asyncio
async def test_event_stream_endpoints_and_logic(auth_headers):
    """Verify Dahua real-time event stream status query (authenticated) and VideoLoss event handling."""
    from src.services.event_stream import event_stream_manager
    event_stream_manager.session_factory = session_factory

    # 1. Test status API requires authentication
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        unauth_resp = await ac.get("/api/v1/events/status")
        assert unauth_resp.status_code == 401

        user_headers = auth_headers(UserRole.USER, "user_tester")
        resp = await ac.get("/api/v1/events/status", headers=user_headers)
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    # 2. Setup NVR and camera in DB
    async with session_factory() as db:
        nvr = NVR(
            name="Stream Test NVR",
            ip="192.168.1.99",
            port=80,
            username="admin",
            password="pwd",
            status=NVRStatus.ONLINE,
            channel_count=32,
            offline_channels=[],
        )
        db.add(nvr)
        await db.flush()

        cam = Camera(
            nvr_id=nvr.id,
            channel_no=4,
            slot_idx=3,
            name="Cổng Chính",
            ip="192.168.1.104",
            status="ONLINE",
            is_online=True,
            is_enabled=True,
        )
        db.add(cam)
        await db.commit()
        nvr_id = nvr.id

    # 3. Simulate VideoLoss Start (Camera 4 goes offline)
    event_line_loss = "Code=VideoLoss;action=Start;index=3;data={}"
    await event_stream_manager._handle_event_line(nvr_id, "Stream Test NVR", event_line_loss)

    async with session_factory() as db:
        cam_check = (await db.execute(select(Camera).where(Camera.nvr_id == nvr_id, Camera.channel_no == 4))).scalar_one()
        assert cam_check.status == "OFFLINE"
        assert cam_check.is_online is False

        nvr_check = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
        assert 4 in nvr_check.offline_channels

    # 4. Simulate VideoLoss Stop (Camera 4 recovers online)
    event_line_restore = "Code=VideoLoss;action=Stop;index=3;data={}"
    await event_stream_manager._handle_event_line(nvr_id, "Stream Test NVR", event_line_restore)

    async with session_factory() as db:
        cam_check = (await db.execute(select(Camera).where(Camera.nvr_id == nvr_id, Camera.channel_no == 4))).scalar_one()
        assert cam_check.status == "ONLINE"
        assert cam_check.is_online is True

        nvr_check = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
        assert 4 not in nvr_check.offline_channels


@pytest.mark.asyncio
async def test_shift_inspections_and_settings_endpoints(auth_headers):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")
        manager_headers = auth_headers(UserRole.MANAGER, "manager_tester")
        user_headers = auth_headers(UserRole.USER, "user_tester")

        # 1. Seed an NVR with storage
        async with session_factory() as db:
            nvr = NVR(
                name="Warehouse Shift NVR",
                ip="192.168.1.99",
                port=80,
                username="admin",
                password="pw",
                status=NVRStatus.ONLINE,
                channel_count=16,
                offline_channels=[],
                hdd_status=[{
                    "id": "sda",
                    "total_bytes": 10 * (1024 ** 4),  # 10 TB
                    "used_bytes": 2 * (1024 ** 4),   # 2 TB
                    "is_error": False,
                }],
            )
            db.add(nvr)
            await db.commit()

        # 2. RBAC: User cannot access shifts
        resp_user_shift = await ac.get("/api/v1/shifts/monthly", headers=user_headers)
        assert resp_user_shift.status_code == 403

        # 3. Manager can access hourly burn rates
        resp_burn = await ac.get("/api/v1/shifts/hourly-burn-rates", headers=manager_headers)
        assert resp_burn.status_code == 200
        burn_data = resp_burn.json()
        assert len(burn_data) >= 1
        nvr_item = next(b for b in burn_data if b["name"] == "Warehouse Shift NVR")
        assert nvr_item["burn_rate_gb_h"] > 0
        assert nvr_item["can_last_morning"] is True
        assert nvr_item["can_last_afternoon"] is True

        # 4. Manager can run immediate shift inspection
        resp_inspect = await ac.post(
            "/api/v1/shifts/inspect-now",
            json={"shift_type": "MORNING", "send_telegram": False},
            headers=manager_headers,
        )
        assert resp_inspect.status_code == 200
        inspect_res = resp_inspect.json()
        assert inspect_res["shift_type"] == "MORNING"
        assert inspect_res["total_nvrs"] >= 1
        assert inspect_res["safe_count"] >= 1

        # 5. Import real shift inspection history rows via /shifts/import/manual
        resp_import = await ac.post(
            "/api/v1/shifts/import/manual",
            json={
                "nvr_id": 1,
                "replace_existing": False,
                "rows": [
                    {
                        "inspection_date": "2026-11-01",
                        "shift_type": "MORNING",
                        "inspector_name": "Kỹ thuật A",
                        "free_gb": 8000.0,
                        "total_gb": 10240.0,
                    },
                    {
                        "inspection_date": "2026-11-01",
                        "shift_type": "AFTERNOON",
                        "inspector_name": "Kỹ thuật A",
                        "free_gb": 7825.0,
                        "total_gb": 10240.0,
                    },
                ],
            },
            headers=manager_headers,
        )
        assert resp_import.status_code == 200
        import_res = resp_import.json()
        assert import_res["success"] is True
        assert import_res["created_count"] == 2
        assert "calibration" in import_res

        # Removed /seed-sample-data must no longer exist
        resp_old_seed = await ac.post(
            "/api/v1/shifts/seed-sample-data",
            json={"month": 11, "year": 2026},
            headers=manager_headers,
        )
        assert resp_old_seed.status_code == 404

        # 5b. Auto-calibrate burn rates endpoint
        resp_calib = await ac.post(
            "/api/v1/shifts/auto-calibrate-burn-rates",
            json={},
            headers=manager_headers,
        )
        assert resp_calib.status_code == 200
        calib_res = resp_calib.json()
        assert calib_res["success"] is True

        # 6. Query monthly summary
        resp_summary = await ac.get("/api/v1/shifts/monthly?month=11&year=2026", headers=manager_headers)
        assert resp_summary.status_code == 200
        summary_data = resp_summary.json()
        assert summary_data["total_records"] > 0
        assert summary_data["month"] == 11
        assert "inspector_name" in summary_data["items"][0]

        # 7. Settings: Manager cannot configure Telegram (Admin only)
        resp_mgr_cfg = await ac.post(
            "/api/v1/settings/telegram",
            json={"bot_token": "123:ABC", "chat_id": "-100123"},
            headers=manager_headers,
        )
        assert resp_mgr_cfg.status_code == 403

        # 8. Admin can get & update Telegram settings
        resp_admin_get = await ac.get("/api/v1/settings/telegram", headers=admin_headers)
        assert resp_admin_get.status_code == 200

        resp_admin_save = await ac.post(
            "/api/v1/settings/telegram",
            json={
                "bot_token": "987654321:FakeTelegramBotTokenForTestingOnlyXYZ",
                "chat_id": "-100987654321",
                "enabled": True,
                "shift_alerts": True,
                "emergency_alerts": True,
                "morning_start": "07:00",
                "afternoon_start": "14:00",
            },
            headers=admin_headers,
        )
        assert resp_admin_save.status_code == 200
        save_res = resp_admin_save.json()
        assert save_res["success"] is True
        assert save_res["config"]["has_token"] is True
        assert save_res["config"]["has_chat_id"] is True


@pytest.mark.asyncio
async def test_event_stream_dispatches_telegram_from_db_settings(monkeypatch):
    """Ensure VideoLoss events automatically send Telegram alerts from DB settings even when .env flag is False."""
    from src.integrations.telegram_client import telegram_client
    from src.services.event_stream import event_stream_manager

    event_stream_manager.session_factory = session_factory
    settings.TELEGRAM_ENABLED = False  # Simulate .env default false

    sent_calls = []

    async def fake_send_loss(**kwargs):
        sent_calls.append(("loss", kwargs))
        return True

    async def fake_send_restore(**kwargs):
        sent_calls.append(("restore", kwargs))
        return True

    monkeypatch.setattr(telegram_client, "send_video_loss_alert", fake_send_loss)
    monkeypatch.setattr(telegram_client, "send_video_restored_alert", fake_send_restore)

    async with session_factory() as db:
        db.add_all([
            SystemSetting(key="telegram_bot_token", value="999:FakeBotToken"),
            SystemSetting(key="telegram_chat_id", value="-100888777"),
            SystemSetting(key="telegram_enabled", value="true"),
        ])
        nvr = NVR(
            name="Gate NVR Telegram",
            ip="192.168.1.201",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
        )
        db.add(nvr)
        await db.commit()
        nvr_id = nvr.id

    await event_stream_manager._handle_event_line(nvr_id, "Gate NVR Telegram", "Code=VideoLoss;action=Start;index=6;data={}")
    assert len(sent_calls) == 1
    assert sent_calls[0][0] == "loss"
    assert sent_calls[0][1]["offline_channels"] == [7]
    assert sent_calls[0][1]["bot_token"] == "999:FakeBotToken"
    assert sent_calls[0][1]["chat_id"] == "-100888777"

    async with session_factory() as db:
        ev = (await db.execute(select(EventLog).where(EventLog.nvr_id == nvr_id))).scalar_one()
        assert ev.event_type == EventType.VIDEO_LOSS
        assert ev.details["source"] == "eventManager.cgi"
        assert ev.details["telegram_sent"] is True
        assert ev.is_resolved is False

    # Restore signal resolves prior loss & notifies Telegram
    await event_stream_manager._handle_event_line(nvr_id, "Gate NVR Telegram", "Code=VideoLoss;action=Stop;index=6;data={}")
    assert len(sent_calls) == 2
    assert sent_calls[1][0] == "restore"


@pytest.mark.asyncio
async def test_poll_all_storage_endpoint_and_rbac(auth_headers, monkeypatch):
    """Verify bulk storage-only poll updates HDD capacity without creating fake VideoLoss/Restored logs."""
    from src.integrations.dahua_client import DahuaClient, DahuaPollResult

    async def fake_poll_storage_only(self):
        return DahuaPollResult(
            is_online=True,
            status=NVRStatus.ONLINE,
            hdd_status=[{
                "id": "dev_sda",
                "device_name": "HDD1",
                "state": "Normal",
                "is_error": False,
                "total_bytes": 10 * (1024 ** 4),
                "used_bytes": 3 * (1024 ** 4),
                "free_bytes": 7 * (1024 ** 4),
            }],
            hdd_errors=[],
        )

    monkeypatch.setattr(DahuaClient, "poll_storage_only", fake_poll_storage_only)

    async with session_factory() as db:
        db.add(NVR(
            name="Bulk Storage NVR",
            ip="192.168.1.210",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[5],
            hdd_status=[],
        ))
        await db.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        user_headers = auth_headers(UserRole.USER, "user_tester")
        manager_headers = auth_headers(UserRole.MANAGER, "manager_tester")

        resp_forbidden = await ac.post("/api/v1/nvrs/poll-all-storage", headers=user_headers)
        assert resp_forbidden.status_code == 403

        resp_ok = await ac.post("/api/v1/nvrs/poll-all-storage", headers=manager_headers)
        assert resp_ok.status_code == 200
        body = resp_ok.json()
        assert body["success"] is True
        assert body["total_nvrs"] == 1
        assert body["online"] == 1
        assert body["hdd_errors"] == 0

    async with session_factory() as db:
        nvr_after = (await db.execute(select(NVR).where(NVR.name == "Bulk Storage NVR"))).scalar_one()
        assert len(nvr_after.hdd_status) == 1
        assert nvr_after.hdd_status[0]["total_bytes"] == 10 * (1024 ** 4)
        # offline_channels untouched & zero fake VIDEO_RESTORED events
        assert nvr_after.offline_channels == [5]
        logs = (await db.execute(select(EventLog).where(EventLog.nvr_id == nvr_after.id))).scalars().all()
        assert len(logs) == 0


@pytest.mark.asyncio
async def test_storage_permission_denied_403_replaces_stale_hdd_and_warns(auth_headers, monkeypatch):
    """Verify HTTP 403 on storage endpoints clears stale HDD numbers and exposes explicit HTTP 403 warnings."""
    import httpx
    from src.integrations.dahua_client import DahuaClient

    orig_get = httpx.AsyncClient.get

    async def fake_http_get(self, url, **kwargs):
        url_str = str(url)
        if not url_str.startswith("http://192.168.1.222"):
            return await orig_get(self, url, **kwargs)
        req = httpx.Request("GET", url_str)
        if "magicBox.cgi" in url_str:
            return httpx.Response(200, text="deviceType=31\nserialNumber=TEST403\n", request=req)
        return httpx.Response(403, text="Error\r\nAuthority:check failure.\r\n", request=req)

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_http_get)

    # 1. Verify DahuaClient directly distinguishes 403 Authority:check failure
    client = DahuaClient(ip="192.168.1.222", port=80, username="user_low", password="pw")
    direct_res = await client.poll_storage_only()
    assert direct_res.is_online is True
    assert direct_res.status == NVRStatus.WARNING
    assert direct_res.storage_status_code == 403
    assert direct_res.storage_error and "HTTP 403" in direct_res.storage_error

    # 2. Seed NVR with OLD stale HDD capacity (10 TB) that must NOT be kept when HTTP 403 occurs
    async with session_factory() as db:
        nvr = NVR(
            name="Restricted NVR",
            ip="192.168.1.222",
            port=80,
            username="user_low",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
            hdd_status=[{
                "id": "dev_sda",
                "device_name": "HDD1",
                "state": "Success",
                "is_error": False,
                "total_bytes": 10 * (1024 ** 4),
                "used_bytes": 4 * (1024 ** 4),
                "free_bytes": 6 * (1024 ** 4),
            }],
        )
        db.add(nvr)
        await db.commit()
        nvr_id = nvr.id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")

        # 3. Bulk refresh reports HTTP 403 explicitly and clears stale bytes
        resp_bulk = await ac.post("/api/v1/nvrs/poll-all-storage", headers=admin_headers)
        assert resp_bulk.status_code == 200
        bulk_data = resp_bulk.json()
        assert bulk_data["permission_denied_count"] == 1
        assert bulk_data["permission_denied_nvrs"] == ["Restricted NVR"]
        assert "HTTP 403" in bulk_data["message"]

        # 4. Single NVR manual poll also returns HTTP 403 warning
        resp_single = await ac.post(f"/api/v1/nvrs/{nvr_id}/poll?storage_only=true", headers=admin_headers)
        assert resp_single.status_code == 200
        single_data = resp_single.json()
        assert single_data["status"] == "WARNING"
        assert "HTTP 403" in single_data["storage_error"]
        assert "HTTP 403" in single_data["message"]

        # 5. NVR list, Dashboard stats, and Hourly Burn Rates expose storage_error and zero stale bytes
        resp_nvrs = await ac.get("/api/v1/nvrs", headers=admin_headers)
        nvr_item = resp_nvrs.json()["items"][0]
        assert "HTTP 403" in nvr_item["storage_error"]
        assert nvr_item["hdd_status"][0]["permission_denied"] is True
        assert nvr_item["hdd_status"][0]["total_bytes"] == 0

        resp_dash = await ac.get("/api/v1/dashboard/stats", headers=admin_headers)
        dash_item = resp_dash.json()["nvr_storage_breakdown"][0]
        assert "HTTP 403" in dash_item["storage_error"]
        assert dash_item["total_bytes"] == 0

        resp_burn = await ac.get("/api/v1/shifts/hourly-burn-rates", headers=admin_headers)
        assert "HTTP 403" in resp_burn.json()[0]["storage_error"]

    # 6. Only 1 EventLog warning recorded across both polls (no duplicate EventLog spam)
    async with session_factory() as db:
        logs = (await db.execute(select(EventLog).where(EventLog.nvr_id == nvr_id))).scalars().all()
        assert len(logs) == 1
        assert logs[0].details.get("permission_denied") is True
        assert logs[0].details.get("status_code") == 403


@pytest.mark.asyncio
async def test_dashboard_stats_includes_burn_rate_and_remaining_time(auth_headers):
    """Ensure /dashboard/stats includes per-NVR hourly burn rate and remaining time matching /shifts/hourly-burn-rates."""
    async with session_factory() as db:
        nvr = NVR(
            name="NVR Chart Forecast",
            ip="192.168.1.230",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
            hdd_status=[{
                "id": "dev_sda",
                "device_name": "HDD1",
                "state": "Success",
                "is_error": False,
                "total_bytes": 1000 * (1024 ** 3),
                "used_bytes": 800 * (1024 ** 3),
                "free_bytes": 200 * (1024 ** 3),
            }],
        )
        db.add(nvr)
        await db.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")
        resp_dash = await ac.get("/api/v1/dashboard/stats", headers=admin_headers)
        resp_burn = await ac.get("/api/v1/shifts/hourly-burn-rates", headers=admin_headers)

        assert resp_dash.status_code == 200
        assert resp_burn.status_code == 200

        dash_item = resp_dash.json()["nvr_storage_breakdown"][0]
        burn_item = resp_burn.json()[0]

        assert dash_item["burn_rate_gb_h"] == burn_item["burn_rate_gb_h"] == 15.2
        assert dash_item["hours_remaining"] == burn_item["hours_remaining"]
        assert dash_item["days_remaining"] == burn_item["days_remaining"]
        assert dash_item["can_last_morning"] is True
        assert dash_item["can_last_afternoon"] is False


@pytest.mark.asyncio
async def test_paginated_endpoints_for_shifts_events_camlogs_and_users(auth_headers):
    """Verify server-side pagination for shifts, audit events, camera offline logs, and users."""
    from datetime import date

    async with session_factory() as db:
        nvr = NVR(
            name="NVR Paged",
            ip="192.168.1.240",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
            hdd_status=[],
        )
        db.add(nvr)
        await db.flush()

        # Seed 5 shift records in Dec 2026
        for day in range(1, 6):
            db.add(ShiftInspection(
                inspection_date=date(2026, 12, day),
                shift_type=ShiftType.MORNING,
                shift_label="Ca Sáng (07h - 14h)",
                shift_duration_hours=7.0,
                inspector_name=f"Tester {day}",
                nvr_id=nvr.id,
                nvr_name=nvr.name,
                nvr_ip=nvr.ip,
                total_bytes=1000 * (1024 ** 3),
                used_bytes=200 * (1024 ** 3),
                free_bytes=800 * (1024 ** 3),
                burn_rate_gb_per_hour=15.0,
                required_gb_for_shift=105.0,
                is_sufficient=True,
                shortfall_gb=0.0,
                estimated_hours_remaining=53.3,
                status=ShiftStorageStatus.SAFE,
            ))

        # Seed 5 event logs (3 VIDEO_LOSS from eventManager.cgi, 2 NVR_OFFLINE)
        for i in range(3):
            db.add(EventLog(
                nvr_id=nvr.id,
                event_type=EventType.VIDEO_LOSS,
                severity=EventSeverity.WARNING,
                message=f"VideoLoss cam {i + 1}",
                details={"channel_no": i + 1, "camera_name": f"Cam {i + 1}", "source": "eventManager.cgi"},
                is_resolved=False,
            ))
        for i in range(2):
            db.add(EventLog(
                nvr_id=nvr.id,
                event_type=EventType.NVR_OFFLINE,
                severity=EventSeverity.CRITICAL,
                message=f"NVR offline alert {i + 1}",
                details={"source": "nvr_poller"},
                is_resolved=True,
            ))
        await db.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        super_headers = auth_headers(UserRole.SUPER_ADMIN, "super_tester")
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")

        # 1. Shifts monthly pagination
        r_shift_p2 = await ac.get(
            "/api/v1/shifts/monthly?month=12&year=2026&page=2&page_size=2",
            headers=admin_headers,
        )
        assert r_shift_p2.status_code == 200
        s_data = r_shift_p2.json()
        assert s_data["total_records"] == 5
        assert s_data["page"] == 2
        assert s_data["page_size"] == 2
        assert s_data["total_pages"] == 3
        assert len(s_data["items"]) == 2
        assert s_data["safe_count"] == 5  # Full-month KPI totals preserved across pages

        # 2. Events paged + server-side search
        r_ev_p1 = await ac.get(
            "/api/v1/dashboard/events/paged?page=1&page_size=2",
            headers=admin_headers,
        )
        assert r_ev_p1.status_code == 200
        ev_data = r_ev_p1.json()
        assert ev_data["total"] == 5
        assert ev_data["total_pages"] == 3
        assert len(ev_data["items"]) == 2

        r_ev_search = await ac.get(
            "/api/v1/dashboard/events/paged?search=offline&page=1&page_size=10",
            headers=admin_headers,
        )
        assert r_ev_search.status_code == 200
        assert r_ev_search.json()["total"] == 2

        # 3. Camera offline logs paged + source filter
        r_cam_p2 = await ac.get(
            "/api/v1/dashboard/camera-offline-logs/paged?source=eventManager.cgi&page=2&page_size=2",
            headers=admin_headers,
        )
        assert r_cam_p2.status_code == 200
        cam_data = r_cam_p2.json()
        assert cam_data["total"] == 3
        assert cam_data["total_pages"] == 2
        assert len(cam_data["items"]) == 1

        # 4. Users paged (Super Admin only)
        r_usr_p1 = await ac.get(
            "/api/v1/users/paged?page=1&page_size=2",
            headers=super_headers,
        )
        assert r_usr_p1.status_code == 200
        usr_data = r_usr_p1.json()
        assert usr_data["total"] >= 4
        assert len(usr_data["items"]) == 2


@pytest.mark.asyncio
async def test_dashboard_stats_includes_per_nvr_camera_status(auth_headers):
    """Verify /api/v1/dashboard/stats returns unified NVR storage + per-NVR camera breakdown for Dashboard & Wallboard."""
    async with session_factory() as db:
        nvr_with_cams = NVR(
            name="NVR-Tram-A",
            ip="10.0.1.10",
            port=80,
            username="admin",
            password="pw",
            channel_count=3,
            total_channels=16,
            status=NVRStatus.ONLINE,
            hdd_status=[{"total_bytes": 10 * (1024 ** 3), "used_bytes": 4 * (1024 ** 3)}],
        )
        nvr_fallback = NVR(
            name="NVR-Fallback",
            ip="10.0.1.11",
            port=80,
            username="admin",
            password="pw",
            channel_count=4,
            total_channels=8,
            offline_channels=[2],
            status=NVRStatus.WARNING,
            hdd_status=[{"total_bytes": 20 * (1024 ** 3), "used_bytes": 10 * (1024 ** 3)}],
        )
        db.add_all([nvr_with_cams, nvr_fallback])
        await db.flush()

        db.add_all([
            Camera(
                nvr_id=nvr_with_cams.id,
                channel_no=1,
                slot_idx=0,
                name="Cong Chinh",
                ip="192.168.1.101",
                status="ONLINE",
                is_online=True,
            ),
            Camera(
                nvr_id=nvr_with_cams.id,
                channel_no=2,
                slot_idx=1,
                name="Kho Hang",
                ip="192.168.1.102",
                status="OFFLINE",
                is_online=False,
            ),
            Camera(
                nvr_id=nvr_with_cams.id,
                channel_no=3,
                slot_idx=2,
                name="Bai Xe",
                ip="192.168.1.103",
                status="WARNING",
                is_online=False,
            ),
            Camera(
                nvr_id=nvr_with_cams.id,
                channel_no=4,
                slot_idx=3,
                name="Slot Trong",
                ip="",
                status="UNASSIGNED",
                is_online=False,
            ),
        ])
        await db.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")
        resp = await ac.get("/api/v1/dashboard/stats", headers=admin_headers)
        assert resp.status_code == 200
        data = resp.json()

        # Global camera counters derived from configured DB cameras
        assert data["total_channels"] == 3
        assert data["online_cameras"] == 1
        assert data["offline_cameras"] == 1
        assert data["warning_cameras"] == 1

        breakdown = {item["nvr_name"]: item for item in data["nvr_storage_breakdown"]}
        assert "NVR-Tram-A" in breakdown
        assert "NVR-Fallback" in breakdown

        a = breakdown["NVR-Tram-A"]
        assert a["cameras_online"] == 1
        assert a["cameras_offline"] == 1
        assert a["cameras_warning"] == 1
        assert a["cameras_configured"] == 3
        assert a["cameras_total_slots"] == 16
        assert len(a["camera_channels"]) == 16
        assert [c["channel_no"] for c in a["offline_camera_list"]] == [2, 3]
        assert a["camera_channels"][0]["st"] == "ONLINE"
        assert a["camera_channels"][1]["st"] == "OFFLINE"
        assert a["camera_channels"][2]["st"] == "WARNING"
        assert a["camera_channels"][3]["st"] == "UNASSIGNED"

        fb = breakdown["NVR-Fallback"]
        assert fb["cameras_configured"] == 4
        assert fb["cameras_online"] == 3
        assert fb["cameras_offline"] == 1
        assert fb["cameras_total_slots"] == 8
        assert len(fb["camera_channels"]) == 8
        assert [c["channel_no"] for c in fb["offline_camera_list"]] == [2]
        assert fb["camera_channels"][1]["st"] == "OFFLINE"
        assert fb["camera_channels"][0]["st"] == "ONLINE"


@pytest.mark.asyncio
async def test_configurable_polling_intervals_api_and_rbac(auth_headers):
    """Verify GET/POST /api/v1/settings/polling persistence, RBAC, and sync with /settings/telegram."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        user_headers = auth_headers(UserRole.USER, "user_tester")
        manager_headers = auth_headers(UserRole.MANAGER, "manager_tester")
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")

        # 1. Any authenticated user can read polling intervals
        r_user_get = await ac.get("/api/v1/settings/polling", headers=user_headers)
        assert r_user_get.status_code == 200
        defaults = r_user_get.json()
        assert defaults["camera_poll_interval_seconds"] == 60
        assert defaults["nvr_poll_interval_minutes"] == 5
        assert defaults["ui_refresh_interval_seconds"] == 30

        # 2. USER role cannot update polling intervals
        r_user_post = await ac.post(
            "/api/v1/settings/polling",
            json={"camera_poll_interval_seconds": 30},
            headers=user_headers,
        )
        assert r_user_post.status_code == 403

        # 3. MANAGER role can update all 3 scan/refresh intervals without needing Telegram credentials
        r_mgr_post = await ac.post(
            "/api/v1/settings/polling",
            json={
                "camera_poll_interval_seconds": 25,
                "nvr_poll_interval_minutes": 2,
                "ui_refresh_interval_seconds": 15,
            },
            headers=manager_headers,
        )
        assert r_mgr_post.status_code == 200
        cfg = r_mgr_post.json()["config"]
        assert cfg["camera_poll_interval_seconds"] == 25
        assert cfg["nvr_poll_interval_minutes"] == 2
        assert cfg["ui_refresh_interval_seconds"] == 15

        # 4. Persisted values reflected in both /settings/polling and /settings/telegram
        r_get_again = await ac.get("/api/v1/settings/polling", headers=user_headers)
        assert r_get_again.status_code == 200
        assert r_get_again.json() == cfg

        r_tele = await ac.get("/api/v1/settings/telegram", headers=admin_headers)
        assert r_tele.status_code == 200
        tele_data = r_tele.json()
        assert tele_data["camera_poll_interval_seconds"] == 25
        assert tele_data["nvr_poll_interval_minutes"] == 2
        assert tele_data["ui_refresh_interval_seconds"] == 15


@pytest.mark.asyncio
async def test_nvr_check_storage_toggle_and_exclusion(auth_headers):
    """Verify check_storage=False excludes NVR from HDD errors, shift audits, burn rates, and watchdog while keeping camera health."""
    from datetime import datetime, timezone
    from src.integrations.dahua_client import DahuaPollResult
    from src.services.shift_service import ShiftService
    from src.services.storage_watchdog import StorageWatchdog

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        admin_headers = auth_headers(UserRole.ADMIN, "admin_tester")
        manager_headers = auth_headers(UserRole.MANAGER, "manager_tester")

        # Seed 2 NVRs: one with check_storage=True, one with check_storage=False (6-month loop camera-only)
        async with session_factory() as db:
            nvr_monitored = NVR(
                name="NVR-StorageOn",
                ip="10.20.0.1",
                port=80,
                username="admin",
                password="pw",
                status=NVRStatus.ONLINE,
                check_storage=True,
                channel_count=16,
                offline_channels=[],
                hdd_status=[
                    {
                        "id": "dev_0",
                        "state": "Normal",
                        "is_error": False,
                        "total_bytes": 10 * (1024 ** 4),
                        "used_bytes": 4 * (1024 ** 4),
                    }
                ],
            )
            nvr_cam_only = NVR(
                name="NVR-CamOnly6M",
                ip="10.20.0.2",
                port=80,
                username="admin",
                password="pw",
                status=NVRStatus.WARNING,
                check_storage=True,  # will toggle OFF via PUT API below
                channel_count=24,
                offline_channels=[],
                hdd_status=[
                    {
                        "id": "disk_err",
                        "state": "Error",
                        "is_error": True,
                        "permission_denied": True,
                        "error_message": "HTTP 403",
                        "total_bytes": 8 * (1024 ** 4),
                        "used_bytes": 7 * (1024 ** 4),
                    }
                ],
            )
            db.add_all([nvr_monitored, nvr_cam_only])
            await db.commit()
            await db.refresh(nvr_monitored)
            await db.refresh(nvr_cam_only)
            monitored_id = nvr_monitored.id
            cam_only_id = nvr_cam_only.id

        # 1. Toggle check_storage=False via PUT /nvrs/{id} -> clears storage WARNING back to ONLINE
        resp_put = await ac.put(
            f"/api/v1/nvrs/{cam_only_id}",
            json={"check_storage": False},
            headers=admin_headers,
        )
        assert resp_put.status_code == 200
        put_data = resp_put.json()
        assert put_data["check_storage"] is False
        assert put_data["storage_error"] is None
        assert put_data["status"] == "ONLINE"

        # 2. Dashboard stats keeps NVR-CamOnly6M visible with cameras, but excludes its HDD errors/storage
        resp_stats = await ac.get("/api/v1/dashboard/stats", headers=manager_headers)
        assert resp_stats.status_code == 200
        stats = resp_stats.json()
        assert stats["total_nvrs"] == 2
        assert stats["hdd_error_count"] == 0  # stale disk_err ignored because check_storage=False

        by_name = {item["nvr_name"]: item for item in stats["nvr_storage_breakdown"]}
        assert by_name["NVR-StorageOn"]["check_storage"] is True
        assert by_name["NVR-StorageOn"]["total_bytes"] > 0

        cam_only_stat = by_name["NVR-CamOnly6M"]
        assert cam_only_stat["check_storage"] is False
        assert cam_only_stat["total_bytes"] == 0
        assert cam_only_stat["drives"] == []
        assert cam_only_stat["storage_error"] is None
        assert cam_only_stat["cameras_online"] == 24

        # 3. Hourly burn rates excludes check_storage=False NVRs
        resp_rates = await ac.get("/api/v1/shifts/hourly-burn-rates", headers=manager_headers)
        assert resp_rates.status_code == 200
        rate_ids = [r["nvr_id"] for r in resp_rates.json()]
        assert rate_ids == [monitored_id]

        # 4. Shift inspection excludes check_storage=False NVRs
        async with session_factory() as db:
            shift_res = await ShiftService.perform_shift_inspection(db=db, send_telegram=False)
            assert shift_res["total_nvrs"] == 1
            assert [r["nvr_id"] for r in shift_res["reports"]] == [monitored_id]

            # 5. StorageWatchdog skips check_storage=False NVRs
            watchdog = StorageWatchdog()
            nvr_obj = await db.get(NVR, cam_only_id)
            fake_poll = DahuaPollResult(
                is_online=True,
                status=NVRStatus.ONLINE,
                storage_timed_out=True,
                polled_at=datetime.now(timezone.utc),
            )
            assert await watchdog.evaluate_nvr_poll(db, nvr_obj, fake_poll, send_alerts=False) == []
            assert await watchdog.evaluate_nvr_poll(db, nvr_obj, fake_poll, send_alerts=False) == []


@pytest.mark.asyncio
async def test_utc_timestamp_serialization_from_sqlite(auth_headers):
    """Verify naive UTC datetimes stored in SQLite are serialized with explicit UTC timezone (+00:00 / Z)."""
    from datetime import datetime, timezone

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        manager_headers = auth_headers(UserRole.MANAGER, "manager_tester")

        # Seed NVR with naive UTC timestamp (exact representation returned by SQLite)
        naive_utc = datetime(2026, 12, 12, 4, 16, 27)
        async with session_factory() as db:
            nvr = NVR(
                name="NVR-TZ",
                ip="10.30.0.1",
                port=80,
                username="admin",
                password="pw",
                status=NVRStatus.ONLINE,
                last_polled_at=naive_utc,
                last_camera_scan_at=naive_utc,
            )
            db.add(nvr)
            await db.commit()

        r_cam = await ac.get("/api/v1/cameras/overview", headers=manager_headers)
        assert r_cam.status_code == 200
        cam_data = r_cam.json()
        assert cam_data["scanned_at"].endswith(("Z", "+00:00"))
        assert cam_data["nvrs"][0]["last_camera_scan_at"].endswith(("Z", "+00:00"))

        r_nvr = await ac.get("/api/v1/nvrs", headers=manager_headers)
        assert r_nvr.status_code == 200
        nvr_item = r_nvr.json()["items"][0]
        assert nvr_item["last_polled_at"].endswith(("Z", "+00:00"))
        assert nvr_item["last_camera_scan_at"].endswith(("Z", "+00:00"))
        assert nvr_item["created_at"].endswith(("Z", "+00:00"))










