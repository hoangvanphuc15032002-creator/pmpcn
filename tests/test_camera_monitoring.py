import json
import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.core.config import settings
settings.DATABASE_URL = "sqlite+aiosqlite:///:memory:"

from src.api.dependencies import get_db
from src.core.database import Base, _sync_ensure_schema_columns
from src.core.security import create_access_token, get_password_hash
from src.integrations.dahua_client import (
    CameraScanResult,
    DahuaClient,
    DahuaPollResult,
    clear_nvr_cache,
    normalize_connection_state,
    summarize_channels,
)
from src.integrations.telegram_client import telegram_client
from src.main import app
from src.models.camera import Camera
from src.models.camera_scan_history import CameraScanHistory
from src.models.event_log import EventLog, EventType
from src.models.nvr import NVR, NVRStatus
from src.models.system_setting import SystemSetting
from src.models.user import User, UserRole
from src.services.camera_monitor import scan_all_nvrs_cameras, scan_single_nvr_cameras


test_engine = create_async_engine(
    "sqlite+aiosqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
    echo=False,
)
TestSessionLocal = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


async def override_get_db():
    async with TestSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@pytest_asyncio.fixture(autouse=True)
async def setup_cam_test_db():
    clear_nvr_cache()
    prev_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db

    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with TestSessionLocal() as session:
        session.add_all([
            User(
                username="cam_admin",
                email="camadmin@example.com",
                hashed_password=get_password_hash("AdminPass123!"),
                role=UserRole.ADMIN,
                is_active=True,
            ),
            User(
                username="cam_mgr",
                email="cammgr@example.com",
                hashed_password=get_password_hash("MgrPass123!"),
                role=UserRole.MANAGER,
                is_active=True,
            ),
            User(
                username="cam_user",
                email="camuser@example.com",
                hashed_password=get_password_hash("UserPass123!"),
                role=UserRole.USER,
                is_active=True,
            ),
        ])
        await session.commit()

    yield

    from src.services.event_stream import event_stream_manager
    await event_stream_manager.stop_all()

    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)

    if prev_override is not None:
        app.dependency_overrides[get_db] = prev_override
    else:
        app.dependency_overrides.pop(get_db, None)
    clear_nvr_cache()


def _headers(role: str, username: str):
    return {"Authorization": f"Bearer {create_access_token(subject=username, role=role)}"}


# =============================================================================
# 1. PURE PARSER & NORMALIZATION TESTS
# =============================================================================
def test_normalize_connection_states():
    assert normalize_connection_state("Connected")["status"] == "ONLINE"
    assert normalize_connection_state("Unconnect")["status"] == "OFFLINE"
    assert normalize_connection_state("Connecting")["status"] == "OFFLINE"
    assert normalize_connection_state("Hibernation")["status"] == "WARNING"
    assert normalize_connection_state("Disable")["status"] == "DISABLED"
    assert normalize_connection_state("Empty")["status"] == "UNASSIGNED"
    assert normalize_connection_state("")["status"] == "UNASSIGNED"


def test_parse_cgi_remote_device_4ks2_and_ei():
    raw_4ks2 = """
    table.RemoteDevice[uuid:0].Address=192.168.1.101
    table.RemoteDevice[uuid:0].Enable=true
    table.RemoteDevice[uuid:0].Vendor=Private
    table.RemoteDevice[uuid:1].Address=192.168.1.102
    table.RemoteDevice[uuid:1].Enable=false
    """
    tbl_4ks2 = DahuaClient.parse_cgi_remote_device_table(raw_4ks2)
    rmap_4ks2 = DahuaClient.extract_remote_map(tbl_4ks2, None, total_channels=4)
    assert rmap_4ks2[1]["address"] == "192.168.1.101"
    assert rmap_4ks2[1]["enable"] is True
    assert rmap_4ks2[2]["address"] == "192.168.1.102"
    assert rmap_4ks2[2]["enable"] is False

    raw_ei = """
    table.RemoteDevice.uuid:System_CONFIG_NETCAMERA_INFO_0.Address=10.0.0.51
    table.RemoteDevice.uuid:System_CONFIG_NETCAMERA_INFO_0.Enable=true
    table.RemoteDevice.uuid:System_CONFIG_NETCAMERA_INFO_0.DeviceType=IPC-HFW2431S
    """
    tbl_ei = DahuaClient.parse_cgi_remote_device_table(raw_ei)
    rmap_ei = DahuaClient.extract_remote_map(tbl_ei, None, total_channels=4)
    assert rmap_ei[1]["address"] == "10.0.0.51"
    assert rmap_ei[1]["device_type"] == "IPC-HFW2431S"


def test_parse_cgi_states_kv_and_json_and_build_channels():
    kv_states = """
    states[0].channel=0
    states[0].connectionState=Connected
    states[1].channel=1
    states[1].connectionState=Unconnect
    states[2].channel=2
    states[2].connectionState=Unconnect
    states[3].channel=3
    states[3].connectionState=Empty
    """
    entries = DahuaClient.parse_cgi_camera_states(kv_states)
    assert len(entries) == 4

    channels = DahuaClient.build_channel_list(
        total_channels=4,
        state_entries=entries,
        title_map={1: "Cổng chính", 2: "Kho 8.1", 3: "Cam tắt"},
        remote_map={
            1: {"address": "192.168.1.11", "enable": True},
            2: {"address": "192.168.1.12", "enable": True},
            3: {"address": "192.168.1.13", "enable": False},
        },
    )
    assert channels[0]["status"] == "ONLINE"
    assert channels[0]["name"] == "Cổng chính"
    assert channels[1]["status"] == "OFFLINE"
    assert channels[1]["ip"] == "192.168.1.12"
    # Unconnect + remote.enable == False must be classified as DISABLED (not OFFLINE!)
    assert channels[2]["status"] == "DISABLED"
    assert channels[3]["status"] == "UNASSIGNED"

    # Also test JSON state format
    json_states = json.dumps({"params": {"states": [{"uniqueChannel": 0, "connectionState": "Connected"}]}})
    parsed_json = DahuaClient.parse_cgi_camera_states(json_states)
    assert parsed_json == [{"channel": 0, "connectionState": "Connected"}]


# =============================================================================
# 2. RPC2 & CGI PROTOCOL ENGINE TESTS (WITH CACHING & LOGOUT)
# =============================================================================
@pytest.mark.asyncio
async def test_rpc2_scan_secgetcameraall_cache_and_logout(monkeypatch):
    calls = []

    async def fake_post(self, url, **kwargs):
        body = kwargs.get("json") or {}
        method = body.get("method")
        calls.append((str(url), method, body.get("params")))
        req = httpx.Request("POST", str(url))

        if method == "global.login" and not body.get("session"):
            return httpx.Response(
                200,
                json={
                    "result": False,
                    "session": "sess-123",
                    "params": {"realm": "Login to NVR", "random": "rnd999", "encryption": "Default"},
                },
                request=req,
            )
        if method == "global.login" and body.get("session") == "sess-123":
            return httpx.Response(200, json={"result": True, "session": "sess-123"}, request=req)
        if method == "LogicDeviceManager.getCameraState":
            return httpx.Response(
                200,
                json={
                    "result": True,
                    "params": {
                        "states": [
                            {"channel": 0, "connectionState": "Connected"},
                            {"channel": 1, "connectionState": "Unconnect"},
                            {"channel": 2, "connectionState": "Empty"},
                        ]
                    },
                },
                request=req,
            )
        if method == "configManager.getConfig" and (body.get("params") or {}).get("name") == "ChannelTitle":
            return httpx.Response(
                200,
                json={"result": True, "params": {"table": [{"Name": "Cổng B4"}, {"Name": "Kho 8.1"}]}},
                request=req,
            )
        if method == "LogicDeviceManager.getCameraAll":
            return httpx.Response(200, json={"result": False, "error": {"message": "unsupported"}}, request=req)
        if method == "LogicDeviceManager.secGetCameraAll":
            return httpx.Response(
                200,
                json={
                    "result": True,
                    "params": {
                        "camera": [
                            {"UniqueChannel": 0, "Enable": True, "DeviceInfo": {"Address": "192.168.1.201", "Vendor": "Private"}},
                            {"UniqueChannel": 1, "Enable": True, "DeviceInfo": {"Address": "192.168.1.202", "Vendor": "ONVIF"}},
                        ]
                    },
                },
                request=req,
            )
        if method == "configManager.getConfig" and (body.get("params") or {}).get("name") == "RemoteDevice":
            return httpx.Response(200, json={"result": True, "params": {"table": {}}}, request=req)
        if method == "global.logout":
            return httpx.Response(200, json={"result": True}, request=req)
        return httpx.Response(404, request=req)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    client = DahuaClient(ip="10.10.10.10", port=8880, username="admin", password="secret", total_channels=4, nvr_id=99)
    res1 = await client.scan_cameras()

    assert res1.is_online is True
    assert res1.used_protocol == "RPC2"
    assert res1.cached_meta is False
    assert res1.summary["online"] == 1
    assert res1.summary["offline"] == 1
    assert res1.summary["empty"] == 2
    assert res1.channels[0]["name"] == "Cổng B4"
    assert res1.channels[0]["ip"] == "192.168.1.201"
    assert res1.channels[1]["status"] == "OFFLINE"
    assert res1.channels[1]["ip"] == "192.168.1.202"
    assert any(m == "global.logout" for _, m, _ in calls)
    assert any(m == "LogicDeviceManager.secGetCameraAll" for _, m, _ in calls)

    # Second scan must reuse meta_cache & protocol_cache (no ChannelTitle/RemoteDevice/getCameraAll calls)
    calls.clear()
    res2 = await client.scan_cameras()
    assert res2.is_online is True
    assert res2.cached_meta is True
    methods_second = [m for _, m, _ in calls]
    assert "LogicDeviceManager.getCameraState" in methods_second
    assert "global.logout" in methods_second
    assert "LogicDeviceManager.getCameraAll" not in methods_second
    assert "configManager.getConfig" not in methods_second


@pytest.mark.asyncio
async def test_auto_mode_falls_back_from_rpc2_to_cgi_post(monkeypatch):
    async def fake_post(self, url, **kwargs):
        url_str = str(url)
        req = httpx.Request("POST", url_str)
        if "/RPC2_Login" in url_str:
            return httpx.Response(404, text="Not Found", request=req)
        if "/cgi-bin/api/LogicDeviceManager/getCameraState" in url_str:
            return httpx.Response(
                200,
                json={"states": [{"channel": 0, "connectionState": "Connected"}, {"channel": 1, "connectionState": "Unconnect"}]},
                request=req,
            )
        return httpx.Response(404, request=req)

    async def fake_get(self, url, **kwargs):
        url_str = str(url)
        req = httpx.Request("GET", url_str)
        if "action=getCameraState" in url_str:
            return httpx.Response(404, text="Not Found", request=req)
        if "name=ChannelTitle" in url_str:
            return httpx.Response(200, text="table.ChannelTitle[0].Name=Cam 1\ntable.ChannelTitle[1].Name=Cam 2\n", request=req)
        if "name=RemoteDevice" in url_str:
            return httpx.Response(
                200,
                text="table.RemoteDevice[uuid:0].Address=192.168.1.51\ntable.RemoteDevice[uuid:1].Address=192.168.1.52\n",
                request=req,
            )
        return httpx.Response(404, request=req)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    client = DahuaClient(ip="10.20.30.40", port=8889, username="admin", password="secret", total_channels=4, nvr_id=101)
    res = await client.scan_cameras()
    assert res.is_online is True
    assert res.used_protocol == "CGI"
    assert res.summary["online"] == 1
    assert res.summary["offline"] == 1
    assert res.channels[1]["ip"] == "192.168.1.52"


# =============================================================================
# 3. GROUND-UP NVR LIFECYCLE, STATUS RECOVERY & CAMERA MONITOR API TESTS
# =============================================================================
@pytest.mark.asyncio
async def test_nvr_create_initial_sync_and_recovery_clears_offline_channels(monkeypatch):
    """Adding an NVR immediately syncs cameras + HDD, and subsequent recovery resets offline_channels to []."""
    sent_alerts = []

    async def fake_send_loss(**kwargs):
        sent_alerts.append(("loss", kwargs))
        return True

    async def fake_send_restore(**kwargs):
        sent_alerts.append(("restore", kwargs))
        return True

    monkeypatch.setattr(telegram_client, "send_video_loss_alert", fake_send_loss)
    monkeypatch.setattr(telegram_client, "send_video_restored_alert", fake_send_restore)

    # Enable Telegram & camera_alerts in DB
    async with TestSessionLocal() as db:
        db.add_all([
            SystemSetting(key="telegram_bot_token", value="123:FAKE"),
            SystemSetting(key="telegram_chat_id", value="-100999"),
            SystemSetting(key="telegram_enabled", value="true"),
            SystemSetting(key="telegram_camera_alerts", value="true"),
        ])
        await db.commit()

    # Initial poll on NVR creation: CH1 Online, CH2 Offline, CH3 Empty, CH4 Disabled
    initial_channels = [
        {"channel_no": 1, "slot_idx": 0, "name": "Cổng 1", "ip": "192.168.1.11", "status": "ONLINE", "status_label": "Online", "raw_state": "Connected", "is_online": True, "is_enabled": True, "is_configured": True},
        {"channel_no": 2, "slot_idx": 1, "name": "Cổng 2", "ip": "192.168.1.12", "status": "OFFLINE", "status_label": "Offline", "raw_state": "Unconnect", "is_online": False, "is_enabled": True, "is_configured": True},
        {"channel_no": 3, "slot_idx": 2, "name": "Camera 03", "ip": "", "status": "UNASSIGNED", "status_label": "Kênh trống", "raw_state": "Empty", "is_online": False, "is_enabled": True, "is_configured": False},
        {"channel_no": 4, "slot_idx": 3, "name": "Cam Tắt", "ip": "192.168.1.14", "status": "DISABLED", "status_label": "Đã tắt", "raw_state": "Disable", "is_online": False, "is_enabled": False, "is_configured": False},
    ]

    async def fake_poll_all(self, refresh_meta=False):
        return DahuaPollResult(
            is_online=True,
            status=NVRStatus.WARNING,
            device_info={"deviceType": "DHI-NVR5232-EI"},
            hdd_status=[{"id": "dev_sda", "total_bytes": 4 * (1024 ** 4), "used_bytes": 1 * (1024 ** 4), "is_error": False}],
            channel_count=2,
            offline_channels=[2],
            cameras=initial_channels,
            cameras_scanned=True,
            used_protocol="RPC2",
            used_scheme="http",
            latency_ms=320,
        )

    monkeypatch.setattr(DahuaClient, "poll_all", fake_poll_all)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        admin_h = _headers("ADMIN", "cam_admin")
        mgr_h = _headers("MANAGER", "cam_mgr")
        user_h = _headers("USER", "cam_user")

        # 1. Create NVR -> immediately synced!
        resp_create = await ac.post(
            "/api/v1/nvrs",
            json={
                "name": "NVR Bãi Xe",
                "ip": "14.241.63.35",
                "port": 8889,
                "scheme": "http",
                "protocol": "auto",
                "total_channels": 4,
                "username": "admin",
                "password": "secret",
                "location": "Khu A",
            },
            headers=admin_h,
        )
        assert resp_create.status_code == 201
        nvr_data = resp_create.json()
        nvr_id = nvr_data["id"]
        assert nvr_data["model"] == "DHI-NVR5232-EI"
        assert nvr_data["used_protocol"] == "RPC2"
        assert nvr_data["channel_count"] == 2
        assert nvr_data["offline_channels"] == [2]
        assert len(sent_alerts) == 0  # Initial add must NOT spam Telegram

        # 2. Overview endpoint (USER can read; OFFLINE sorted first!)
        resp_ov = await ac.get("/api/v1/cameras/overview?status=configured", headers=user_h)
        assert resp_ov.status_code == 200
        ov = resp_ov.json()
        assert ov["totals"]["online"] == 1
        assert ov["totals"]["offline"] == 1
        assert ov["totals"]["disabled"] == 1
        assert ov["totals"]["empty"] == 1
        assert len(ov["cameras"]) == 2
        assert ov["cameras"][0]["channel_no"] == 2  # OFFLINE pushed to top
        assert ov["cameras"][0]["status"] == "OFFLINE"

        # 3. USER cannot trigger live scan-all (403)
        resp_forbid = await ac.post("/api/v1/cameras/scan-all", headers=user_h)
        assert resp_forbid.status_code == 403

        # 4. Now simulate CH2 recovering to ONLINE and CH1 staying ONLINE -> offline_channels MUST reset to []!
        recovered_channels = [dict(c) for c in initial_channels]
        recovered_channels[1] = {**recovered_channels[1], "status": "ONLINE", "status_label": "Online", "raw_state": "Connected", "is_online": True}

        async def fake_scan_recovered(self, refresh_meta=False, timeout_seconds=None):
            return CameraScanResult(
                is_online=True,
                nvr_status="online",
                used_protocol="RPC2",
                used_scheme="http",
                latency_ms=210,
                channels=recovered_channels,
                summary=summarize_channels(recovered_channels),
            )

        monkeypatch.setattr(DahuaClient, "scan_cameras", fake_scan_recovered)

        resp_scan = await ac.post("/api/v1/cameras/scan-all", headers=mgr_h)
        assert resp_scan.status_code == 200
        scan_body = resp_scan.json()
        assert scan_body["totals"]["online"] == 2
        assert scan_body["totals"]["offline"] == 0
        assert scan_body["totals"]["uptime_percentage"] == 100.0

        # Verify NVR record in DB has offline_channels == [] and status == ONLINE!
        async with TestSessionLocal() as db:
            nvr_db = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
            assert nvr_db.offline_channels == []
            assert nvr_db.status == NVRStatus.ONLINE
            cam2_db = (await db.execute(select(Camera).where(Camera.nvr_id == nvr_id, Camera.channel_no == 2))).scalar_one()
            assert cam2_db.status == "ONLINE"
            assert cam2_db.is_online is True

        # Recovery Telegram notification was sent for CH2!
        assert len(sent_alerts) == 1
        assert sent_alerts[0][0] == "restore"
        assert sent_alerts[0][1]["restored_channels"] == [2]

        # 5. History & CSV Export endpoints
        resp_hist = await ac.get("/api/v1/cameras/history", headers=user_h)
        assert resp_hist.status_code == 200
        hist_data = resp_hist.json()
        assert hist_data["total_stored"] == 1
        assert hist_data["entries"][0]["totals"]["online"] == 2

        resp_csv = await ac.get("/api/v1/cameras/export?status=configured", headers=user_h)
        assert resp_csv.status_code == 200
        assert "text/csv" in resp_csv.headers["content-type"]
        assert "Cổng 1" in resp_csv.text
        assert "Cổng 2" in resp_csv.text

        # 6. Bulk credentials update
        resp_bulk = await ac.post(
            "/api/v1/nvrs/bulk-credentials",
            json={"nvr_ids": [nvr_id], "username": "super_nvr", "protocol": "cgi", "rescan_after": False},
            headers=admin_h,
        )
        assert resp_bulk.status_code == 200
        assert resp_bulk.json()["updated_count"] == 1
        async with TestSessionLocal() as db:
            nvr_db = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
            assert nvr_db.username == "super_nvr"
            assert nvr_db.protocol == "cgi"


@pytest.mark.asyncio
async def test_nvr_offline_does_not_spam_camera_video_loss(monkeypatch):
    """When an entire NVR becomes unreachable, individual cameras must NOT emit VIDEO_LOSS alerts."""
    async with TestSessionLocal() as db:
        nvr = NVR(
            name="NVR Down Test",
            ip="192.168.99.99",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=2,
            offline_channels=[],
        )
        db.add(nvr)
        await db.flush()
        db.add_all([
            Camera(nvr_id=nvr.id, channel_no=1, slot_idx=0, name="C1", ip="192.168.99.1", status="ONLINE", is_online=True),
            Camera(nvr_id=nvr.id, channel_no=2, slot_idx=1, name="C2", ip="192.168.99.2", status="ONLINE", is_online=True),
        ])
        await db.commit()
        nvr_id = nvr.id

    async def fake_offline_scan(self, refresh_meta=False, timeout_seconds=None):
        return CameraScanResult(
            is_online=False,
            nvr_status="offline",
            latency_ms=1500,
            error_message="Quá thời gian kết nối",
            error_code="ConnectTimeout",
        )

    monkeypatch.setattr(DahuaClient, "scan_cameras", fake_offline_scan)

    async with TestSessionLocal() as db:
        nvr = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
        await scan_single_nvr_cameras(db, nvr, send_alerts=False, record_history=True)

    async with TestSessionLocal() as db:
        events = (await db.execute(select(EventLog).where(EventLog.nvr_id == nvr_id))).scalars().all()
        assert len(events) == 1
        assert events[0].event_type == EventType.NVR_OFFLINE


@pytest.mark.asyncio
async def test_auto_migration_upgrades_legacy_sqlite_schema():
    """Verify _sync_ensure_schema_columns safely adds new columns to a pre-upgrade DB without losing data."""
    legacy_engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with legacy_engine.begin() as conn:
        await conn.execute(text("""
            CREATE TABLE nvrs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name VARCHAR(100) NOT NULL,
                ip VARCHAR(45) NOT NULL,
                port INTEGER NOT NULL DEFAULT 80,
                username VARCHAR(50) NOT NULL,
                password VARCHAR(255) NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'UNKNOWN',
                channel_count INTEGER NOT NULL DEFAULT 0,
                offline_channels TEXT NOT NULL DEFAULT '[]',
                hdd_status TEXT NOT NULL DEFAULT '[]'
            )
        """))
        await conn.execute(text("""
            CREATE TABLE cameras (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nvr_id INTEGER NOT NULL,
                channel_no INTEGER NOT NULL,
                slot_idx INTEGER NOT NULL DEFAULT 0,
                name VARCHAR(100) NOT NULL DEFAULT '',
                ip VARCHAR(45) NOT NULL DEFAULT '',
                status VARCHAR(20) NOT NULL DEFAULT 'UNASSIGNED',
                is_online BOOLEAN NOT NULL DEFAULT 0,
                is_enabled BOOLEAN NOT NULL DEFAULT 1
            )
        """))
        await conn.execute(text("INSERT INTO nvrs (name, ip, port, username, password) VALUES ('Legacy NVR', '1.2.3.4', 80, 'admin', 'pw')"))
        await conn.run_sync(_sync_ensure_schema_columns)

        def _get_cols(sync_conn):
            insp = inspect(sync_conn)
            return (
                {c["name"] for c in insp.get_columns("nvrs")},
                {c["name"] for c in insp.get_columns("cameras")},
            )

        nvr_cols, cam_cols = await conn.run_sync(_get_cols)
        assert {"scheme", "protocol", "model", "total_channels", "used_protocol", "last_camera_scan_at", "last_scan_latency_ms", "last_camera_error"}.issubset(nvr_cols)
        assert {"vendor", "raw_state"}.issubset(cam_cols)

        row = (await conn.execute(text("SELECT name, scheme, protocol, total_channels FROM nvrs"))).first()
        assert row == ("Legacy NVR", "http", "auto", 32)
    await legacy_engine.dispose()
