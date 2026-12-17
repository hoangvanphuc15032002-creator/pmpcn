from datetime import date
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.api.dependencies import get_db
from src.core.database import Base
from src.core.security import create_access_token, get_password_hash
from src.main import app
from src.models.camera import Camera
from src.models.nvr import NVR, NVRStatus
from src.models.shift_inspection import ShiftType
from src.models.user import User, UserRole
from src.services.google_sheets_service import (
    GoogleSheetsService,
    format_month_sheet_name,
    format_nvr_storage_cell,
    suggest_sheet_column_name,
)


@pytest_asyncio.fixture
async def gsheet_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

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
        yield factory
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


def test_storage_formatting_and_month_names():
    assert format_month_sheet_name(date(2026, 12, 15)) == "T12.2026"
    assert format_month_sheet_name(date(2027, 1, 1)) == "T1.2027"
    assert suggest_sheet_column_name("BL") == "Bảo Lâm"
    assert suggest_sheet_column_name("BL2") == "Bảo Lâm 2"
    assert suggest_sheet_column_name("Bai 83ha") == "B6"
    assert suggest_sheet_column_name("BXT 1") == "Bến xe tải 1"

    gb = 1024 ** 3
    dual_nvr = NVR(
        name="BL2",
        ip="10.0.0.1",
        port=80,
        username="admin",
        password="pw",
        status=NVRStatus.ONLINE,
        hdd_status=[
            {"device_name": "HDD1", "total_bytes": 5516 * gb, "used_bytes": (5516 - 1208) * gb},
            {"device_name": "HDD2", "total_bytes": 5516 * gb, "used_bytes": 0},
        ],
    )
    assert format_nvr_storage_cell(dual_nvr, per_drive_multiline=True) == "1208/5516\n5516/5516"
    assert format_nvr_storage_cell(dual_nvr, per_drive_multiline=False) == "6724/11032"

    offline_nvr = NVR(
        name="OfflineNVR",
        ip="10.0.0.2",
        port=80,
        username="admin",
        password="pw",
        status=NVRStatus.OFFLINE,
        hdd_status=[],
    )
    assert format_nvr_storage_cell(offline_nvr, per_drive_multiline=True) == "OFFLINE"


def test_apps_script_templates_are_clean_js():
    token = "secret_abc_123"
    s_script = GoogleSheetsService.generate_storage_apps_script(token)
    c_script = GoogleSheetsService.generate_camera_apps_script(token)

    for script, expected_action in ((s_script, "sync_storage"), (c_script, "sync_camera")):
        assert f"const SECRET_TOKEN = '{token}';" in script
        assert "function doPost(e)" in script
        assert expected_action in script
        assert "{{" not in script and "}}" not in script


@pytest.mark.asyncio
async def test_google_sheets_payloads_and_api_sync(gsheet_db, monkeypatch):
    gb = 1024 ** 3
    async with gsheet_db() as db:
        admin = User(
            username="gs_admin",
            email="gs_admin@test.local",
            hashed_password=get_password_hash("AdminPass123!"),
            role=UserRole.ADMIN,
            is_active=True,
        )
        viewer = User(
            username="gs_viewer",
            email="gs_viewer@test.local",
            hashed_password=get_password_hash("UserPass123!"),
            role=UserRole.USER,
            is_active=True,
        )
        nvr_bl2 = NVR(
            name="BL2",
            ip="10.10.0.1",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=True,
            channel_count=2,
            hdd_status=[
                {"device_name": "HDD1", "total_bytes": 5516 * gb, "used_bytes": (5516 - 1052) * gb},
                {"device_name": "HDD2", "total_bytes": 5516 * gb, "used_bytes": 0},
            ],
        )
        nvr_chima = NVR(
            name="Chima",
            ip="10.10.0.2",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=False,  # Camera-only 6-month loop NVR
            channel_count=2,
            hdd_status=[
                {"device_name": "HDD1", "total_bytes": 11047 * gb, "used_bytes": 5000 * gb},
            ],
        )
        nvr_down = NVR(
            name="BXT",
            ip="10.10.0.3",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.OFFLINE,
            check_storage=True,
            channel_count=3,
            hdd_status=[],
        )
        db.add_all([admin, viewer, nvr_bl2, nvr_chima, nvr_down])
        await db.flush()

        db.add_all([
            Camera(nvr_id=nvr_bl2.id, channel_no=1, slot_idx=0, name="Cầu nâng 1", ip="10.10.1.1", status="OFFLINE", is_online=False),
            Camera(nvr_id=nvr_bl2.id, channel_no=2, slot_idx=1, name="Cổng chính", ip="10.10.1.2", status="ONLINE", is_online=True),
            Camera(nvr_id=nvr_chima.id, channel_no=25, slot_idx=24, name="Camera 25", ip="10.10.2.25", status="OFFLINE", is_online=False),
            Camera(nvr_id=nvr_chima.id, channel_no=26, slot_idx=25, name="Camera 26", ip="10.10.2.26", status="ONLINE", is_online=True),
        ])
        await db.commit()
        bl2_id = nvr_bl2.id
        chima_id = nvr_chima.id

    admin_hdr = {"Authorization": f"Bearer {create_access_token('gs_admin', UserRole.ADMIN.value)}"}
    viewer_hdr = {"Authorization": f"Bearer {create_access_token('gs_viewer', UserRole.USER.value)}"}

    captured_posts = []

    async def fake_post(cls, webhook_url, payload, timeout_seconds=25.0):
        captured_posts.append((webhook_url, payload))
        return {
            "success": True,
            "status_code": 200,
            "message": f"Mock OK ({payload.get('action')} -> {payload.get('sheet_name')})",
            "data": {"ok": True, "sheet_name": payload.get("sheet_name")},
        }

    monkeypatch.setattr(GoogleSheetsService, "post_to_webhook", classmethod(fake_post))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # RBAC: USER cannot access /settings/google-sheets
        assert (await ac.get("/api/v1/settings/google-sheets", headers=viewer_hdr)).status_code == 403

        # 1. GET default config & suggested mappings
        r_get = await ac.get("/api/v1/settings/google-sheets", headers=admin_hdr)
        assert r_get.status_code == 200
        cfg = r_get.json()
        assert cfg["secret_token"]
        assert len(cfg["nvr_mappings"]) == 3
        bl2_map = next(m for m in cfg["nvr_mappings"] if m["nvr_id"] == bl2_id)
        assert bl2_map["column_name"] == "Bảo Lâm 2"

        # 2. Save webhook URLs & enable
        r_save = await ac.post(
            "/api/v1/settings/google-sheets",
            headers=admin_hdr,
            json={
                "enabled": True,
                "secret_token": "tok_verify_999",
                "storage_enabled": True,
                "storage_webhook_url": "https://script.google.com/macros/s/storage_exec/exec",
                "camera_enabled": True,
                "camera_webhook_url": "https://script.google.com/macros/s/camera_exec/exec",
                "per_drive_multiline": True,
                "column_map": {str(bl2_id): "Bảo Lâm 2", str(chima_id): "Chi Ma"},
            },
        )
        assert r_save.status_code == 200
        assert r_save.json()["config"]["is_configured"] is True

        # 3. Fetch Apps Scripts with embedded secret token
        r_scripts = await ac.get("/api/v1/settings/google-sheets/scripts", headers=admin_hdr)
        assert r_scripts.status_code == 200
        assert "tok_verify_999" in r_scripts.json()["storage_script"]
        assert "tok_verify_999" in r_scripts.json()["camera_script"]

        # 4. Test webhook ping
        r_test = await ac.post(
            "/api/v1/settings/google-sheets/test",
            headers=admin_hdr,
            json={"target": "storage"},
        )
        assert r_test.status_code == 200
        assert r_test.json()["success"] is True
        assert captured_posts[-1][1]["action"] == "ping"

        # 5. Trigger manual sync for 2027-01-01 MORNING (verifies new-month tab name T1.2027!)
        captured_posts.clear()
        r_sync = await ac.post(
            "/api/v1/settings/google-sheets/sync-now",
            headers=admin_hdr,
            json={
                "shift_type": "MORNING",
                "inspection_date": "2027-01-01",
                "poll_live": False,
            },
        )
        assert r_sync.status_code == 200
        sync_body = r_sync.json()
        assert sync_body["success"] is True
        assert sync_body["sheet_name"] == "T1.2027"
        assert len(captured_posts) == 2

        # Verify File 1 (Storage) payload
        st_url, st_payload = captured_posts[0]
        assert st_url.endswith("/storage_exec/exec")
        assert st_payload["action"] == "sync_storage"
        assert st_payload["sheet_name"] == "T1.2027"
        assert st_payload["date_str"] == "01/01/2027"
        assert st_payload["buoi"] == "Sáng"
        assert st_payload["thoi_gian"] == "7h"
        assert st_payload["inspector"] == ""
        assert st_payload["overwrite_inspector"] is False
        entry_by_col = {e["column_name"]: e["value"] for e in st_payload["entries"]}
        assert entry_by_col["Bảo Lâm 2"] == "1052/5516\n5516/5516"
        assert entry_by_col["Bến xe tải"] == "OFFLINE"
        assert "Chi Ma" not in entry_by_col  # Skipped because check_storage=False!

        # Verify File 2 (Camera) payload
        cam_url, cam_payload = captured_posts[1]
        assert cam_url.endswith("/camera_exec/exec")
        assert cam_payload["action"] == "sync_camera"
        assert cam_payload["sheet_name"] == "T1.2027"
        assert cam_payload["inspector"] == ""
        assert cam_payload["overwrite_inspector"] is False
        # 1 offline on BL2 + 1 offline on Chima (camera-only STILL counted!) + 3 channels on OFFLINE BXT = 5
        assert cam_payload["offline_cameras"] == 5
        assert "BL2: 1 cam (Cầu nâng 1)" in cam_payload["note"]
        assert "Chima: 1 cam (kênh 25)" in cam_payload["note"]
        assert "Đầu thu BXT off" in cam_payload["note"]

        # 6. Verify last_sync was saved and returned in GET /settings/google-sheets
        r_get_after = await ac.get("/api/v1/settings/google-sheets", headers=admin_hdr)
        assert r_get_after.status_code == 200
        assert r_get_after.json()["last_sync"]["sheet_name"] == "T1.2027"
        assert r_get_after.json()["last_sync"]["success"] is True
