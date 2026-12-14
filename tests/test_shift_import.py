"""Tests for real shift data import (Excel/CSV upload, manual paste/entry, live NVR HDD, and burn-rate math)."""

import io
import json
from datetime import date, datetime
from typing import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook, load_workbook
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.core.database import Base, get_db
from src.core.security import create_access_token, get_password_hash
from src.main import app
from src.models.nvr import NVR, NVRStatus
from src.models.shift_inspection import ShiftInspection, ShiftStorageStatus, ShiftType
from src.models.user import User, UserRole
from src.services.event_stream import event_stream_manager
from src.services.shift_import_parser import parse_capacity_cell, parse_log_sheet_file
from src.services.shift_service import ShiftService

TEST_DB_URL = "sqlite+aiosqlite:///:memory:"


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine(TEST_DB_URL, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with session_factory() as session:
        yield session

    await engine.dispose()


@pytest_asyncio.fixture
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
    await event_stream_manager.stop_all()


async def _seed_users_and_nvrs(db: AsyncSession):
    admin = User(
        username="admin_shift",
        email="admin_shift@example.com",
        hashed_password=get_password_hash("Admin123!"),
        role=UserRole.ADMIN,
        is_active=True,
    )
    viewer = User(
        username="viewer_shift",
        email="viewer_shift@example.com",
        hashed_password=get_password_hash("Viewer123!"),
        role=UserRole.USER,
        is_active=True,
    )
    db.add_all([admin, viewer])

    nvrs = [
        NVR(id=1, name="BL2", ip="10.0.0.1", port=80, username="admin", password="pw", status=NVRStatus.ONLINE),
        NVR(id=2, name="BXT", ip="10.0.0.2", port=80, username="admin", password="pw", status=NVRStatus.ONLINE),
        NVR(id=3, name="Bai 83ha", ip="10.0.0.3", port=80, username="admin", password="pw", status=NVRStatus.ONLINE),
        NVR(id=5, name="BXT 1", ip="10.0.0.5", port=80, username="admin", password="pw", status=NVRStatus.ONLINE),
        NVR(id=6, name="Kho", ip="10.0.0.6", port=80, username="admin", password="pw", status=NVRStatus.ONLINE),
        NVR(id=7, name="Xe nâng", ip="10.0.0.7", port=80, username="admin", password="pw", status=NVRStatus.ONLINE),
    ]
    db.add_all(nvrs)
    await db.commit()
    return admin, viewer, nvrs


def _auth_header(user: User) -> dict:
    token = create_access_token(subject=user.username, role=user.role.value)
    return {"Authorization": f"Bearer {token}"}


def _build_sample_logsheet_xlsx_bytes() -> bytes:
    """Create a realistic control-room log sheet mirroring merged date/header cells and multi-disk cells."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Thang11"

    ws.merge_cells("A1:A2")
    ws.merge_cells("B1:B2")
    ws.merge_cells("C1:C2")
    ws.merge_cells("D1:D2")
    ws.merge_cells("E1:K1")
    ws["A1"] = "NGÀY THÁNG"
    ws["B1"] = "BUỔI"
    ws["C1"] = "THỜI GIAN"
    ws["D1"] = "NGƯỜI KIỂM TRA"
    ws["E1"] = "ĐẦU THU"

    headers = ["Bảo Lâm", "Bảo Lâm 2", "Kho", "Bến xe tải 1", "Bến xe tải", "Xe nâng", "B6"]
    for idx, h in enumerate(headers, start=5):
        ws.cell(2, idx, h)

    rows_spec = [
        (datetime(2026, 11, 1), "Sáng", "7h", "Trương Đức Minh", ["7184/11159", "10500/11047", "0/5572\n1597/5572", "2879/11047", "0/5516\n2383/5516", "8921/11159", "5532/7360\n7358/7360"]),
        (None, "Chiều", "14h", "Trương Đức Minh", ["7006/11159", "10290/11047", "0/5572\n1387/5572", "2718/11047", "0/5516\n2208/5516", "8763/11159", "5421/7360\n7358/7360"]),
        (datetime(2026, 11, 2), "Sáng", "7h", "Đinh Văn Hưng", ["6580/11159", "9780/11047", "0/5572\n891/5572", "2344/11047", "0/5516\n1748/5516", "8420/11159", "5224/7360\n7358/7360"]),
        (datetime(2026, 11, 3), "Chiều", "14h", "", [None, None, None, None, None, None, None]),
    ]

    for r_idx, (dt, buoi, gio, insp, vals) in enumerate(rows_spec, start=3):
        ws.cell(r_idx, 1, dt)
        ws.cell(r_idx, 2, buoi)
        ws.cell(r_idx, 3, gio)
        ws.cell(r_idx, 4, insp)
        for c_off, val in enumerate(vals, start=5):
            ws.cell(r_idx, c_off, val)

    ws.merge_cells("A3:A4")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_capacity_cell_variants():
    assert parse_capacity_cell("7184/11159") == {"free_gb": 7184.0, "total_gb": 11159.0, "raw": "7184/11159"}
    assert parse_capacity_cell("0/5572\n1597/5572") == {
        "free_gb": 1597.0,
        "total_gb": 11144.0,
        "raw": "0/5572\n1597/5572",
    }
    assert parse_capacity_cell("5532/7360\n7358/7360")["free_gb"] == 12890.0
    assert parse_capacity_cell("7184,5", fallback_total_gb=11159) == {
        "free_gb": 7184.5,
        "total_gb": 11159.0,
        "raw": "7184,5",
    }
    assert parse_capacity_cell("-") is None
    assert parse_capacity_cell(None) is None


def test_parse_xlsx_merged_cells_and_nvr_matching():
    nvrs = [
        {"id": 1, "name": "BL2", "ip": "10.0.0.1"},
        {"id": 2, "name": "BXT", "ip": "10.0.0.2"},
        {"id": 3, "name": "Bai 83ha", "ip": "10.0.0.3"},
        {"id": 5, "name": "BXT 1", "ip": "10.0.0.5"},
        {"id": 6, "name": "Kho", "ip": "10.0.0.6"},
        {"id": 7, "name": "Xe nâng", "ip": "10.0.0.7"},
    ]
    raw_bytes = _build_sample_logsheet_xlsx_bytes()
    parsed = parse_log_sheet_file(raw_bytes, "so_truc.xlsx", nvrs)

    # Row 03/11 Chiều is completely blank in NVR cells, so only 3 valid shift rows should remain
    assert len(parsed["rows"]) == 3
    assert parsed["rows"][0]["inspection_date"] == "2026-11-01"
    assert parsed["rows"][0]["shift_type"] == "MORNING"
    # Row 4 had merged blank date under 01/11/2026 -> must resolve to 2026-11-01 AFTERNOON
    assert parsed["rows"][1]["inspection_date"] == "2026-11-01"
    assert parsed["rows"][1]["shift_type"] == "AFTERNOON"

    col_map = {c["header_name"]: c["suggested_nvr_id"] for c in parsed["detected_columns"]}
    assert col_map["Bảo Lâm 2"] == 1
    assert col_map["Kho"] == 6
    assert col_map["Bến xe tải 1"] == 5
    assert col_map["Bến xe tải"] == 2
    assert col_map["Xe nâng"] == 7
    assert col_map["B6"] is None  # Custom code requires explicit preview mapping (no hardcoded NVR map)
    assert col_map["Bảo Lâm"] is None  # Should remain unmapped cleanly when BL2 took ID=1

    # Multi-line sum for Kho on 01/11 MORNING: 0/5572 + 1597/5572 -> free 1597, total 11144
    kho_col_idx = str(next(c["col_index"] for c in parsed["detected_columns"] if c["header_name"] == "Kho"))
    assert parsed["rows"][0]["cells"][kho_col_idx]["free_gb"] == 1597.0
    assert parsed["rows"][0]["cells"][kho_col_idx]["total_gb"] == 11144.0


def test_parse_csv_shift_sheet():
    nvrs = [{"id": 1, "name": "BL2", "ip": "10.0.0.1"}]
    csv_text = "Ngày,Buổi,Người kiểm tra,BL2\n01/11/2026,Sáng,Minh,7000/11000\n01/11/2026,Chiều,Minh,6790/11000\n"
    parsed = parse_log_sheet_file(csv_text.encode("utf-8-sig"), "bl2.csv", nvrs)
    assert len(parsed["rows"]) == 2
    assert parsed["detected_columns"][0]["suggested_nvr_id"] == 1
    col_key = str(parsed["detected_columns"][0]["col_index"])
    assert parsed["rows"][1]["cells"][col_key]["free_gb"] == 6790.0


@pytest.mark.asyncio
async def test_burn_rate_chronological_sort_morning_to_afternoon(db_session: AsyncSession):
    _, _, _ = await _seed_users_and_nvrs(db_session)

    # Exact 30.0 GB/h consumption across 7h (Morning->Afternoon) AND 17h (Afternoon->Next Morning)
    await ShiftService.import_real_shift_rows(
        db=db_session,
        rows=[
            {"nvr_id": 1, "inspection_date": "2026-11-01", "shift_type": "MORNING", "free_gb": 10000.0, "total_gb": 11047.0},
            {"nvr_id": 1, "inspection_date": "2026-11-01", "shift_type": "AFTERNOON", "free_gb": 9790.0, "total_gb": 11047.0},
            {"nvr_id": 1, "inspection_date": "2026-11-02", "shift_type": "MORNING", "free_gb": 9280.0, "total_gb": 11047.0},
        ],
    )
    cal = await ShiftService.auto_calculate_burn_rates_from_history(db=db_session, nvr_id=1)
    assert cal["details"][0]["sample_count"] == 2
    assert cal["details"][0]["calibrated_gb_per_hour"] == pytest.approx(30.0, abs=0.05)


@pytest.mark.asyncio
async def test_preview_import_excel_per_nvr_and_replace_existing(client: AsyncClient, db_session: AsyncSession):
    admin, viewer, _ = await _seed_users_and_nvrs(db_session)
    xlsx_bytes = _build_sample_logsheet_xlsx_bytes()

    # Viewer blocked (403)
    resp_forbidden = await client.post(
        "/api/v1/shifts/import/preview-file",
        headers=_auth_header(viewer),
        files={"file": ("so_truc.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp_forbidden.status_code == 403

    # Preview as admin
    resp_prev = await client.post(
        "/api/v1/shifts/import/preview-file",
        headers=_auth_header(admin),
        files={"file": ("so_truc.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp_prev.status_code == 200
    prev_data = resp_prev.json()
    assert prev_data["total_rows"] == 3

    col_mapping = {
        str(c["col_index"]): c["suggested_nvr_id"]
        for c in prev_data["detected_columns"]
    }

    # Pre-seed an older record for BXT (id=2) and BL2 (id=1) in October to test selective replace_existing
    db_session.add_all([
        ShiftInspection(
            inspection_date=date(2026, 10, 15),
            shift_type=ShiftType.MORNING,
            shift_label="Ca Sáng (07h - 14h)",
            shift_duration_hours=7.0,
            nvr_id=1,
            nvr_name="BL2",
            nvr_ip="10.0.0.1",
            inspector_name="Old Demo",
            total_bytes=11047 * 1024 ** 3,
            used_bytes=1000 * 1024 ** 3,
            free_bytes=10047 * 1024 ** 3,
            burn_rate_gb_per_hour=20.0,
            required_gb_for_shift=140.0,
            is_sufficient=True,
            shortfall_gb=0.0,
            estimated_hours_remaining=500.0,
            status=ShiftStorageStatus.SAFE,
        ),
        ShiftInspection(
            inspection_date=date(2026, 10, 15),
            shift_type=ShiftType.MORNING,
            shift_label="Ca Sáng (07h - 14h)",
            shift_duration_hours=7.0,
            nvr_id=2,
            nvr_name="BXT",
            nvr_ip="10.0.0.2",
            inspector_name="Keep BXT",
            total_bytes=11032 * 1024 ** 3,
            used_bytes=1000 * 1024 ** 3,
            free_bytes=10032 * 1024 ** 3,
            burn_rate_gb_per_hour=20.0,
            required_gb_for_shift=140.0,
            is_sufficient=True,
            shortfall_gb=0.0,
            estimated_hours_remaining=500.0,
            status=ShiftStorageStatus.SAFE,
        ),
    ])
    await db_session.commit()

    # Import ONLY BL2 (only_nvr_id=1) with replace_existing=True
    resp_imp = await client.post(
        "/api/v1/shifts/import/file",
        headers=_auth_header(admin),
        files={"file": ("so_truc.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={
            "column_mapping": json.dumps(col_mapping),
            "only_nvr_id": "1",
            "replace_existing": "true",
        },
    )
    assert resp_imp.status_code == 200
    imp_data = resp_imp.json()
    assert imp_data["created_count"] == 3
    assert imp_data["deleted_count"] == 1  # Old BL2 Oct row removed
    assert imp_data["affected_nvr_ids"] == [1]
    # Exact 30.0 GB/h for BL2 in test fixture: (10500-10290)/7 = 30.0, (10290-9780)/17 = 30.0
    assert imp_data["calibration"]["details"][0]["calibrated_gb_per_hour"] == pytest.approx(30.0, abs=0.05)

    # Confirm BXT's Oct row was untouched!
    bxt_oct = await client.get("/api/v1/shifts/monthly?month=10&year=2026&nvr_id=2", headers=_auth_header(admin))
    assert bxt_oct.status_code == 200
    assert bxt_oct.json()["total_records"] == 1


@pytest.mark.asyncio
async def test_manual_import_upsert_and_template_download(client: AsyncClient, db_session: AsyncSession):
    admin, viewer, _ = await _seed_users_and_nvrs(db_session)

    # First insert 2 shifts for Kho (nvr_id=6)
    resp1 = await client.post(
        "/api/v1/shifts/import/manual",
        headers=_auth_header(admin),
        json={
            "nvr_id": 6,
            "replace_existing": False,
            "rows": [
                {"inspection_date": "2026-11-01", "shift_type": "MORNING", "inspector_name": "Minh", "raw_capacity": "0/5572\n1597/5572"},
                {"inspection_date": "2026-11-01", "shift_type": "AFTERNOON", "inspector_name": "Minh", "raw_capacity": "0/5572\n1415/5572"},
            ],
        },
    )
    assert resp1.status_code == 200
    assert resp1.json()["created_count"] == 2
    assert resp1.json()["calibration"]["details"][0]["calibrated_gb_per_hour"] == pytest.approx(26.0, abs=0.05)

    # Re-upload overlapping MORNING + new next MORNING without replace_existing -> updates 1, creates 1
    resp2 = await client.post(
        "/api/v1/shifts/import/manual",
        headers=_auth_header(admin),
        json={
            "nvr_id": 6,
            "replace_existing": False,
            "rows": [
                {"inspection_date": "2026-11-01", "shift_type": "MORNING", "inspector_name": "Minh (Sửa)", "raw_capacity": "1600/11144"},
                {"inspection_date": "2026-11-02", "shift_type": "MORNING", "inspector_name": "Hưng", "raw_capacity": "973/11144"},
            ],
        },
    )
    assert resp2.status_code == 200
    assert resp2.json()["updated_count"] == 1
    assert resp2.json()["created_count"] == 1

    # Template download works for admin and blocked for viewer
    tpl_forbidden = await client.get("/api/v1/shifts/import/template?nvr_id=1", headers=_auth_header(viewer))
    assert tpl_forbidden.status_code == 403

    tpl_ok = await client.get("/api/v1/shifts/import/template?nvr_id=1", headers=_auth_header(admin))
    assert tpl_ok.status_code == 200
    wb = load_workbook(io.BytesIO(tpl_ok.content))
    assert wb.active.cell(2, 5).value == "BL2"
    assert wb.active.cell(3, 4).value in (None, "")
    assert wb.active.cell(3, 5).value in (None, "")


@pytest.mark.asyncio
async def test_live_nvr_capture_uses_real_hdd_and_handles_full_disk(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch,
):
    admin, _, nvrs = await _seed_users_and_nvrs(db_session)

    async def fake_poll_single(nvr_id: int, db=None, storage_only: bool = True):
        nvr = await db.get(NVR, nvr_id)
        # Simulate real 0 GB free on BXT 1 (total 11047 GB, full disk!)
        nvr.hdd_status = [{"total_bytes": 11047 * 1024 ** 3, "used_bytes": 11047 * 1024 ** 3}]
        await db.commit()
        return {"id": nvr.id, "status": "ONLINE"}

    monkeypatch.setattr("src.services.nvr_poller.poll_single_nvr", fake_poll_single)

    resp = await client.post(
        "/api/v1/shifts/import/live-nvr",
        headers=_auth_header(admin),
        json={
            "nvr_id": 5,
            "inspection_date": "2026-11-30",
            "shift_type": "MORNING",
            "inspector_name": "Kỹ thuật SOC",
            "replace_existing": False,
            "send_telegram": False,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["created_count"] == 1

    check = await client.get("/api/v1/shifts/monthly?month=11&year=2026&nvr_id=5", headers=_auth_header(admin))
    item = check.json()["items"][0]
    assert item["free_gb"] == 0.0
    assert item["total_gb"] == 11047.0
    assert item["inspector_name"] == "Kỹ thuật SOC"
    assert item["status"] == "CRITICAL_INSUFFICIENT"
