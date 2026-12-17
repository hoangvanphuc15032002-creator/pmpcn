import io
from datetime import date, datetime

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.api.dependencies import get_db
from src.core.database import Base
from src.core.security import create_access_token, get_password_hash
from src.main import app
from src.models.camera import Camera
from src.models.camera_scan_history import CameraScanHistory
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.models.shift_inspection import ShiftInspection, ShiftStorageStatus, ShiftType
from src.models.user import User, UserRole
from src.services.report_export_service import resolve_report_period


@pytest_asyncio.fixture
async def report_db():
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


def test_resolve_report_period_month_and_range():
    p_month = resolve_report_period(mode="month", month=12, year=2026)
    assert p_month["start_date"] == date(2026, 12, 1)
    assert p_month["end_date"] == date(2026, 12, 31)
    assert p_month["days_count"] == 31
    assert p_month["file_suffix"] == "T12_2026"

    p_range = resolve_report_period(mode="range", start_date_str="2026-12-10", end_date_str="2026-12-15")
    assert p_range["start_date"] == date(2026, 12, 10)
    assert p_range["end_date"] == date(2026, 12, 15)
    assert p_range["days_count"] == 6
    assert p_range["file_suffix"] == "20261210_20261215"

    with pytest.raises(ValueError):
        resolve_report_period(mode="range", start_date_str="2026-12-20", end_date_str="2026-12-10")

    with pytest.raises(ValueError):
        resolve_report_period(mode="range", start_date_str="2025-01-01", end_date_str="2026-12-31")


@pytest.mark.asyncio
async def test_separated_storage_and_camera_excel_exports(report_db):
    gb = 1024 ** 3
    async with report_db() as db:
        mgr = User(
            username="rep_mgr",
            email="rep_mgr@test.local",
            hashed_password=get_password_hash("MgrPass123!"),
            role=UserRole.MANAGER,
            is_active=True,
        )
        viewer = User(
            username="rep_user",
            email="rep_user@test.local",
            hashed_password=get_password_hash("UserPass123!"),
            role=UserRole.USER,
            is_active=True,
        )
        nvr_kho = NVR(
            name="Kho",
            ip="10.10.0.6",
            port=80,
            username="admin",
            password="pw",
            location="Khu Kho",
            status=NVRStatus.ONLINE,
            check_storage=True,
            channel_count=16,
        )
        nvr_chima = NVR(
            name="Chima",
            ip="10.10.0.9",
            port=80,
            username="admin",
            password="pw",
            location="Chi Ma",
            status=NVRStatus.ONLINE,
            check_storage=False,
            channel_count=8,
        )
        db.add_all([mgr, viewer, nvr_kho, nvr_chima])
        await db.flush()

        db.add_all([
            Camera(nvr_id=nvr_kho.id, channel_no=5, slot_idx=4, name="Cổng Kho 5", ip="10.10.6.5", status="OFFLINE", is_online=False),
            Camera(nvr_id=nvr_chima.id, channel_no=2, slot_idx=1, name="Hàng rào 2", ip="10.10.9.2", status="ONLINE", is_online=True),
        ])

        # Seed 2 shift storage inspections on 14/12 & 15/12/2026 for Kho
        db.add_all([
            ShiftInspection(
                inspection_date=date(2026, 12, 14),
                shift_type=ShiftType.MORNING,
                shift_label="Ca Sáng (07h - 14h)",
                shift_duration_hours=7.0,
                nvr_id=nvr_kho.id,
                nvr_name="Kho",
                nvr_ip="10.10.0.6",
                inspector_name="Hoàng Văn Phúc",
                total_bytes=11160 * gb,
                used_bytes=(11160 - 5105) * gb,
                free_bytes=5105 * gb,
                burn_rate_gb_per_hour=28.0,
                required_gb_for_shift=196.0,
                is_sufficient=True,
                shortfall_gb=0.0,
                estimated_hours_remaining=182.3,
                status=ShiftStorageStatus.SAFE,
                telegram_sent=True,
            ),
            ShiftInspection(
                inspection_date=date(2026, 12, 15),
                shift_type=ShiftType.AFTERNOON,
                shift_label="Ca Chiều (14h - 07h)",
                shift_duration_hours=17.0,
                nvr_id=nvr_kho.id,
                nvr_name="Kho",
                nvr_ip="10.10.0.6",
                inspector_name="Long",
                total_bytes=11161 * gb,
                used_bytes=(11161 - 120) * gb,
                free_bytes=120 * gb,
                burn_rate_gb_per_hour=28.0,
                required_gb_for_shift=476.0,
                is_sufficient=False,
                shortfall_gb=356.0,
                estimated_hours_remaining=4.3,
                status=ShiftStorageStatus.CRITICAL_INSUFFICIENT,
                telegram_sent=True,
            ),
            # Historical shift row on Chima (which now has check_storage=False) -> MUST be excluded from storage export!
            ShiftInspection(
                inspection_date=date(2026, 12, 15),
                shift_type=ShiftType.MORNING,
                shift_label="Ca Sáng (07h - 14h)",
                shift_duration_hours=7.0,
                nvr_id=nvr_chima.id,
                nvr_name="Chima",
                nvr_ip="10.10.0.9",
                inspector_name="Old",
                total_bytes=55000 * gb,
                used_bytes=20000 * gb,
                free_bytes=35000 * gb,
                burn_rate_gb_per_hour=20.0,
                required_gb_for_shift=140.0,
                is_sufficient=True,
                shortfall_gb=0.0,
                estimated_hours_remaining=1750.0,
                status=ShiftStorageStatus.SAFE,
                telegram_sent=False,
            ),
        ])

        # Seed UTC events testing GMT+7 midnight boundary:
        # 2026-12-14 17:30:00 UTC == 2026-12-15 00:30:00 GMT+7 (Morning shift on 15/12/2026!)
        db.add_all([
            EventLog(
                nvr_id=nvr_kho.id,
                event_type=EventType.VIDEO_LOSS,
                severity=EventSeverity.WARNING,
                message="Mất tín hiệu kênh 05 (Cổng Kho 5)",
                details={"channel_no": 5, "camera_name": "Cổng Kho 5", "ip": "10.10.6.5", "source": "eventManager.cgi"},
                is_resolved=False,
                created_at=datetime(2026, 12, 14, 17, 30, 0),
            ),
            EventLog(
                nvr_id=nvr_kho.id,
                event_type=EventType.VIDEO_RESTORED,
                severity=EventSeverity.INFO,
                message="Khôi phục kênh 05 (Cổng Kho 5)",
                details={"channel_no": 5, "camera_name": "Cổng Kho 5", "ip": "10.10.6.5", "source": "camera_poller"},
                is_resolved=True,
                created_at=datetime(2026, 12, 15, 1, 0, 0),  # 08:00 GMT+7 on 15/12
            ),
            EventLog(
                nvr_id=nvr_chima.id,
                event_type=EventType.NVR_OFFLINE,
                severity=EventSeverity.CRITICAL,
                message="Đầu ghi Chima mất kết nối",
                details={"source": "camera_poller"},
                is_resolved=False,
                created_at=datetime(2026, 12, 15, 8, 15, 0),  # 15:15 GMT+7 Afternoon on 15/12
            ),
        ])

        db.add(
            CameraScanHistory(
                scan_type="all",
                scanned_at=datetime(2026, 12, 15, 0, 5, 0),  # 07:05 GMT+7 Morning on 15/12
                duration_ms=420,
                has_issues=True,
                nvr_total=2,
                nvr_online=2,
                nvr_offline=0,
                cameras_online=23,
                cameras_offline=1,
                snapshot=[
                    {
                        "nvr_id": nvr_kho.id,
                        "name": "Kho",
                        "nvr_status": "WARNING",
                        "offline_cameras": [{"channel": 5, "name": "Cổng Kho 5"}],
                    }
                ],
            )
        )
        await db.commit()
        kho_id = nvr_kho.id
        chima_id = nvr_chima.id

    mgr_hdr = {"Authorization": f"Bearer {create_access_token('rep_mgr', UserRole.MANAGER.value)}"}
    usr_hdr = {"Authorization": f"Bearer {create_access_token('rep_user', UserRole.USER.value)}"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. RBAC: USER blocked
        assert (await ac.get("/api/v1/reports/preview?mode=month&month=12&year=2026", headers=usr_hdr)).status_code == 403

        # 2. Preview for custom date range 15/12..15/12 -> verifies GMT+7 midnight boundary,
        #    excludes check_storage=False (Chima) from storage AND excludes NVR_OFFLINE from camera report!
        r_prev = await ac.get(
            "/api/v1/reports/preview?mode=range&start_date=2026-12-15&end_date=2026-12-15",
            headers=mgr_hdr,
        )
        assert r_prev.status_code == 200
        prev = r_prev.json()
        assert prev["days_count"] == 1
        assert prev["storage"]["total_records"] == 1  # Chima excluded!
        assert prev["storage"]["critical_count"] == 1
        assert prev["camera"]["video_loss_count"] == 1  # 2026-12-14 17:30 UTC counted on 15/12 GMT+7!
        assert prev["camera"]["video_restored_count"] == 1
        assert "nvr_offline_count" not in prev["camera"]
        assert prev["camera"]["unresolved_count"] == 1  # Only VIDEO_LOSS counted; NVR_OFFLINE excluded!

        # 3. Export Storage Report for custom range 14/12..15/12 -> strictly includes only check_storage=True (Kho)
        r_st = await ac.get(
            "/api/v1/reports/export/storage?mode=range&start_date=2026-12-14&end_date=2026-12-15",
            headers=mgr_hdr,
        )
        assert r_st.status_code == 200
        assert "Bao_cao_dung_luong_o_ghi_20261214_20261215.xlsx" in r_st.headers["content-disposition"]
        wb_st = load_workbook(io.BytesIO(r_st.content))
        assert len(wb_st.sheetnames) == 3
        ws_matrix = wb_st.worksheets[0]
        assert ws_matrix.max_column == 5  # 4 fixed cols + 1 monitored NVR (Kho only; Chima excluded!)
        assert ws_matrix.cell(4, 5).value == "Kho"
        assert ws_matrix.cell(5, 1).value == "14/12/2026"
        assert ws_matrix.cell(5, 5).value == "5105/11160"
        assert ws_matrix.cell(7, 1).value == "15/12/2026"
        assert ws_matrix.cell(8, 5).value == "120/11161"
        ws_detail = wb_st.worksheets[1]
        assert ws_detail.max_row == 4  # 2 header rows + 2 shift records (Chima excluded!)

        # Directly requesting storage export for a check_storage=False NVR returns 400
        r_st_chima = await ac.get(
            f"/api/v1/reports/export/storage?mode=month&month=12&year=2026&nvr_id={chima_id}",
            headers=mgr_hdr,
        )
        assert r_st_chima.status_code == 400

        # 4. Export Camera Incidents Report for month 12/2026 (faults only: include_restored=false)
        #    Strictly camera faults only — NO NVR_OFFLINE column or rows!
        r_cam = await ac.get(
            "/api/v1/reports/export/camera-incidents?mode=month&month=12&year=2026&include_restored=false",
            headers=mgr_hdr,
        )
        assert r_cam.status_code == 200
        assert "Bao_cao_su_co_camera_T12_2026.xlsx" in r_cam.headers["content-disposition"]
        wb_cam = load_workbook(io.BytesIO(r_cam.content))
        assert len(wb_cam.sheetnames) == 3
        ws_cam_daily = wb_cam.worksheets[0]
        assert ws_cam_daily.max_column == 5  # NGÀY THÁNG | BUỔI | THỜI GIAN | CAMERA MẤT | CHI TIẾT SỰ CỐ / GHI CHÚ
        # Row for 15/12/2026 Morning: row = 4 + (15 - 1)*2 = 32
        assert ws_cam_daily.cell(32, 1).value == "15/12/2026"
        assert ws_cam_daily.cell(32, 4).value == 1  # 1 camera lost on Morning 15/12
        assert "Cổng Kho 5" in (ws_cam_daily.cell(32, 5).value or "")
        # Row 33 = 15/12 Afternoon -> Chima NVR_OFFLINE MUST NOT appear!
        assert ws_cam_daily.cell(33, 4).value == 0
        assert (ws_cam_daily.cell(33, 5).value or "") == ""

        ws_cam_detail = wb_cam.worksheets[1]
        assert ws_cam_detail.max_row == 3  # 2 header rows + 1 VIDEO_LOSS event (NVR_OFFLINE & VIDEO_RESTORED excluded!)
        assert ws_cam_detail.cell(3, 2).value == "00:30:00 15/12/2026"  # GMT+7 converted accurately!

        ws_cam_stats = wb_cam.worksheets[2]
        assert ws_cam_stats.max_column == 9  # No "Lượt NVR mất kết nối" column!

        # 5. Filter by specific nvr_id with include_restored=true
        r_cam_kho = await ac.get(
            f"/api/v1/reports/export/camera-incidents?mode=range&start_date=2026-12-15&end_date=2026-12-15&nvr_id={kho_id}&include_restored=true",
            headers=mgr_hdr,
        )
        assert r_cam_kho.status_code == 200
        wb_kho = load_workbook(io.BytesIO(r_cam_kho.content))
        assert wb_kho.worksheets[1].max_row == 4  # 2 header rows + VIDEO_LOSS + VIDEO_RESTORED
