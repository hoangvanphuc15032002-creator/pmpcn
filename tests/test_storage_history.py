from datetime import date, datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.api.dependencies import get_db
from src.core.database import Base
from src.core.security import create_access_token, get_password_hash
from src.main import app
from src.models.nvr import NVR, NVRStatus
from src.models.nvr_storage_sample import NVRStorageSample
from src.models.shift_inspection import ShiftInspection, ShiftStorageStatus, ShiftType
from src.models.user import User, UserRole
from src.services.nvr_poller import record_nvr_storage_sample

GIB = 1024 ** 3


@pytest_asyncio.fixture
async def history_db():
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
        db.add(
            User(
                username="tv_manager",
                email="tv_manager@example.com",
                hashed_password=get_password_hash("StrongPass123!"),
                role=UserRole.MANAGER,
                is_active=True,
            )
        )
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
        yield factory
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_record_storage_sample_dedup_and_48h_prune(history_db):
    factory = history_db
    now = datetime.now(timezone.utc)

    async with factory() as db:
        nvr = NVR(
            name="BL2",
            ip="10.0.0.10",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=True,
        )
        db.add(nvr)
        await db.flush()
        nvr_id = nvr.id

        # Old stale sample (> 48h ago) should be pruned
        db.add(
            NVRStorageSample(
                nvr_id=nvr_id,
                sampled_at=now - timedelta(hours=60),
                total_bytes=10000 * GIB,
                used_bytes=2000 * GIB,
                free_bytes=8000 * GIB,
                used_pct=20.0,
            )
        )
        await db.commit()

    async with factory() as db:
        # First fresh sample
        await record_nvr_storage_sample(
            db,
            nvr_id,
            [{"total_bytes": 10000 * GIB, "used_bytes": 3000 * GIB}],
            sampled_at=now - timedelta(minutes=10),
        )
        await db.commit()

    async with factory() as db:
        # Rapid repeat within 20s -> must deduplicate in-place (not add extra row)
        await record_nvr_storage_sample(
            db,
            nvr_id,
            [{"total_bytes": 10000 * GIB, "used_bytes": 3010 * GIB}],
            sampled_at=now - timedelta(minutes=10) + timedelta(seconds=20),
        )
        await db.commit()

    async with factory() as db:
        # Distinct sample 10m later with force_prune=True -> keeps 2 fresh samples, prunes 60h old row
        await record_nvr_storage_sample(
            db,
            nvr_id,
            [{"total_bytes": 10000 * GIB, "used_bytes": 3050 * GIB}],
            sampled_at=now,
            force_prune=True,
        )
        await db.commit()

    async with factory() as db:
        rows = (
            await db.execute(
                select(NVRStorageSample)
                .where(NVRStorageSample.nvr_id == nvr_id)
                .order_by(NVRStorageSample.sampled_at.asc())
            )
        ).scalars().all()
        assert len(rows) == 2
        assert rows[0].used_bytes == 3010 * GIB
        assert rows[1].used_bytes == 3050 * GIB


@pytest.mark.asyncio
async def test_storage_history_endpoint_realtime_freeze_cold_start_and_exclusion(history_db):
    factory = history_db
    now = datetime.now(timezone.utc)

    async with factory() as db:
        nvr_growing = NVR(
            name="BL2",
            ip="10.0.1.1",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=True,
        )
        nvr_frozen = NVR(
            name="BXT",
            ip="10.0.1.2",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=True,
        )
        nvr_cold = NVR(
            name="Kho",
            ip="10.0.1.3",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=True,
            hdd_status=[{"total_bytes": 10000 * GIB, "used_bytes": 4600 * GIB}],
            last_polled_at=now,
        )
        nvr_cam_only = NVR(
            name="Chima",
            ip="10.0.1.4",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=False,
        )
        db.add_all([nvr_growing, nvr_frozen, nvr_cold, nvr_cam_only])
        await db.flush()

        # 1. Growing NVR: 60 samples over 10h (tests downsampling to max_points=12)
        for i in range(60):
            used_g = 2000 + i * 5
            db.add(
                NVRStorageSample(
                    nvr_id=nvr_growing.id,
                    sampled_at=now - timedelta(minutes=(59 - i) * 10),
                    total_bytes=10000 * GIB,
                    used_bytes=used_g * GIB,
                    free_bytes=(10000 - used_g) * GIB,
                    used_pct=round((used_g / 10000) * 100, 2),
                )
            )

        # 2. Frozen NVR: unchanged for 45 minutes with 5000G free -> is_flat MUST be True
        for mins_ago in (45, 30, 15, 0):
            db.add(
                NVRStorageSample(
                    nvr_id=nvr_frozen.id,
                    sampled_at=now - timedelta(minutes=mins_ago),
                    total_bytes=10000 * GIB,
                    used_bytes=5000 * GIB,
                    free_bytes=5000 * GIB,
                    used_pct=50.0,
                )
            )

        # 3. Cold-start NVR: 0 live samples, 2 ShiftInspections from 10 days ago (inserted AFTERNOON first to verify chronological sort)
        db.add_all([
            ShiftInspection(
                inspection_date=(now - timedelta(days=10)).date(),
                shift_type=ShiftType.AFTERNOON,
                shift_label="Ca Chiều (14h - 07h)",
                shift_duration_hours=17.0,
                nvr_id=nvr_cold.id,
                nvr_name=nvr_cold.name,
                nvr_ip=nvr_cold.ip,
                total_bytes=10000 * GIB,
                used_bytes=4250 * GIB,
                free_bytes=5750 * GIB,
                status=ShiftStorageStatus.SAFE,
            ),
            ShiftInspection(
                inspection_date=(now - timedelta(days=10)).date(),
                shift_type=ShiftType.MORNING,
                shift_label="Ca Sáng (07h - 14h)",
                shift_duration_hours=7.0,
                nvr_id=nvr_cold.id,
                nvr_name=nvr_cold.name,
                nvr_ip=nvr_cold.ip,
                total_bytes=10000 * GIB,
                used_bytes=4000 * GIB,
                free_bytes=6000 * GIB,
                status=ShiftStorageStatus.SAFE,
            ),
        ])
        await db.commit()
        ids = (nvr_growing.id, nvr_frozen.id, nvr_cold.id, nvr_cam_only.id)

    hdr = {"Authorization": f"Bearer {create_access_token('tv_manager', UserRole.MANAGER.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.get("/api/v1/dashboard/storage-history?hours=24&max_points=12", headers=hdr)
        assert resp.status_code == 200
        body = resp.json()

    series = body["series"]
    g_id, f_id, c_id, cam_id = ids

    # Camera-only NVR must be excluded
    assert str(cam_id) not in series

    # Growing NVR: realtime, downsampled to <= 12 points, positive delta, not flat
    s_grow = series[str(g_id)]
    assert s_grow["source"] == "realtime"
    assert len(s_grow["points"]) <= 12
    assert s_grow["points"][0]["used_gb"] == 2000.0
    assert s_grow["points"][-1]["used_gb"] == 2295.0
    assert s_grow["delta_used_gb"] == 295.0
    assert s_grow["is_flat"] is False

    # Frozen NVR: realtime, is_flat=True
    s_frz = series[str(f_id)]
    assert s_frz["source"] == "realtime"
    assert s_frz["is_flat"] is True
    assert s_frz["delta_used_gb"] == 0.0

    # Cold-start NVR: seeded from shift inspections + live point
    s_cold = series[str(c_id)]
    assert s_cold["source"] == "shift_seed"
    assert len(s_cold["points"]) == 3
    assert s_cold["points"][0]["used_gb"] == 4000.0
    assert s_cold["points"][1]["used_gb"] == 4250.0
    assert s_cold["points"][-1]["used_gb"] == 4600.0
    assert s_cold["delta_used_gb"] == 600.0


@pytest.mark.asyncio
async def test_storage_history_no_zoneinfo_and_burn_rate_estimate_on_empty_history(history_db):
    from pathlib import Path

    # Regression guard: dashboard.py must NEVER depend on ZoneInfo/tzdata (missing on fresh Windows Python)
    dash_src = Path("src/api/v1/dashboard.py").read_text(encoding="utf-8")
    assert "ZoneInfo" not in dash_src

    factory = history_db
    now = datetime.now(timezone.utc)
    async with factory() as db:
        nvr_brand_new = NVR(
            name="NewNVR",
            ip="10.0.9.9",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=True,
            channel_count=32,
            hdd_status=[{"total_bytes": 11000 * GIB, "used_bytes": 3000 * GIB}],
            last_polled_at=now,
        )
        db.add(nvr_brand_new)
        await db.commit()
        new_id = nvr_brand_new.id

    hdr = {"Authorization": f"Bearer {create_access_token('tv_manager', UserRole.MANAGER.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.get("/api/v1/dashboard/storage-history?hours=24", headers=hdr)
        assert resp.status_code == 200
        s = resp.json()["series"][str(new_id)]

    assert s["source"] == "estimated"
    assert len(s["points"]) == 9
    assert s["points"][-1]["used_gb"] == 3000.0
    assert s["points"][0]["used_gb"] < s["points"][-1]["used_gb"]
    assert s["delta_used_gb"] > 0
    assert s["is_flat"] is False


@pytest.mark.asyncio
async def test_storage_history_daily_7_days_mode(history_db):
    factory = history_db
    now = datetime.now(timezone.utc)
    vn_today = (now + timedelta(hours=7)).date()

    async with factory() as db:
        nvr = NVR(
            name="BL2-Daily",
            ip="10.0.10.1",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=True,
            channel_count=32,
            hdd_status=[{"total_bytes": 11000 * GIB, "used_bytes": 6200 * GIB}],
            last_polled_at=now,
        )
        db.add(nvr)
        await db.flush()

        # Real shift checkpoints for the previous 3 days
        for days_ago, used_g in ((3, 4100), (2, 4800), (1, 5500)):
            db.add(
                ShiftInspection(
                    inspection_date=vn_today - timedelta(days=days_ago),
                    shift_type=ShiftType.AFTERNOON,
                    shift_label="Ca Chiều (14h - 07h)",
                    shift_duration_hours=17.0,
                    nvr_id=nvr.id,
                    nvr_name=nvr.name,
                    nvr_ip=nvr.ip,
                    total_bytes=11000 * GIB,
                    used_bytes=used_g * GIB,
                    free_bytes=(11000 - used_g) * GIB,
                    status=ShiftStorageStatus.SAFE,
                )
            )
        await db.commit()
        nvr_id = nvr.id

    hdr = {"Authorization": f"Bearer {create_access_token('tv_manager', UserRole.MANAGER.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.get("/api/v1/dashboard/storage-history?granularity=daily&days=7", headers=hdr)
        assert resp.status_code == 200
        body = resp.json()

    assert body["granularity"] == "daily"
    assert body["days"] == 7
    s = body["series"][str(nvr_id)]
    assert s["granularity"] == "daily"
    assert len(s["points"]) == 7
    assert s["points"][-1]["date_label"] == "Nay"
    assert s["points"][-1]["used_gb"] == 6200.0
    # Real shift readings for days -3, -2, -1 preserved accurately
    assert s["points"][3]["used_gb"] == 4100.0
    assert s["points"][4]["used_gb"] == 4800.0
    assert s["points"][5]["used_gb"] == 5500.0
    assert s["points"][5]["daily_delta_gb"] == 700.0
    assert s["avg_daily_gb"] > 0
    assert s["source"] == "daily_hybrid"


@pytest.mark.asyncio
async def test_storage_history_today_hourly_mode(history_db):
    factory = history_db
    now = datetime.now(timezone.utc)

    async with factory() as db:
        nvr = NVR(
            name="BL2-Today",
            ip="10.0.11.1",
            port=80,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            check_storage=True,
            channel_count=32,
            hdd_status=[{"total_bytes": 11000 * GIB, "used_bytes": 4500 * GIB}],
            last_polled_at=now,
        )
        db.add(nvr)
        await db.commit()
        nvr_id = nvr.id

    hdr = {"Authorization": f"Bearer {create_access_token('tv_manager', UserRole.MANAGER.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.get("/api/v1/dashboard/storage-history?granularity=today", headers=hdr)
        assert resp.status_code == 200
        body = resp.json()

    assert body["granularity"] == "today"
    s = body["series"][str(nvr_id)]
    assert s["granularity"] == "today"
    pts = s["points"]
    assert len(pts) >= 2
    assert pts[0]["time_label"] == "00:00"
    assert pts[0]["today_written_gb"] == 0.0
    assert pts[-1]["time_label"] == "Nay"
    assert pts[-1]["used_gb"] == 4500.0
    assert pts[-1]["today_written_gb"] >= 0.0
    assert s["is_flat"] is False
