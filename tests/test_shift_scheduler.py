from datetime import date, datetime
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.core.database import Base
from src.models.nvr import NVR, NVRStatus
from src.models.shift_inspection import ShiftInspection, ShiftStorageStatus, ShiftType
from src.models.system_setting import SystemSetting
from src.services.shift_scheduler import ShiftScheduler

TEST_DB_URL = "sqlite+aiosqlite:///:memory:"
engine = create_async_engine(
    TEST_DB_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
    echo=False,
)
SessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


@pytest_asyncio.fixture(autouse=True)
async def setup_db(monkeypatch):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with SessionLocal() as db:
        db.add_all([
            SystemSetting(key="shift_morning_start", value="07:00"),
            SystemSetting(key="shift_afternoon_start", value="14:00"),
            SystemSetting(key="telegram_enabled", value="false"),
        ])
        db.add(NVR(
            name="BL2",
            ip="14.241.63.35",
            port=8889,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
        ))
        await db.commit()

    monkeypatch.setattr("src.services.shift_scheduler.get_async_session", SessionLocal)
    monkeypatch.setattr("src.services.system_settings_service.get_async_session", SessionLocal)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.mark.asyncio
async def test_shift_scheduler_catchup_when_started_late_within_window(monkeypatch):
    executed = []

    async def fake_execute(shift_type: ShiftType):
        executed.append(shift_type)

    scheduler = ShiftScheduler(catchup_window_minutes=30)
    monkeypatch.setattr(scheduler, "_execute_audit", fake_execute)

    # 06:58 -> before 07:00, nothing should run
    res_early = await scheduler.check_and_run_due_shifts(datetime(2026, 12, 2, 6, 58, 0))
    assert res_early == []

    # 07:12 -> server started 12 minutes late -> MUST catch-up MORNING shift once
    res_late = await scheduler.check_and_run_due_shifts(datetime(2026, 12, 2, 7, 12, 0))
    assert res_late == [ShiftType.MORNING]
    assert executed == [ShiftType.MORNING]

    # Subsequent tick at 07:12:20 -> in-memory guard prevents duplicate
    res_dup = await scheduler.check_and_run_due_shifts(datetime(2026, 12, 2, 7, 12, 20))
    assert res_dup == []

    # 14:40 -> 40 minutes past 14:00 (outside 30-min catch-up window) -> does NOT trigger stale afternoon catch-up
    res_too_late = await scheduler.check_and_run_due_shifts(datetime(2026, 12, 2, 14, 40, 0))
    assert res_too_late == []


@pytest.mark.asyncio
async def test_shift_scheduler_skips_catchup_if_already_recorded_in_db(monkeypatch):
    executed = []

    async def fake_execute(shift_type: ShiftType):
        executed.append(shift_type)

    async with SessionLocal() as db:
        db.add(ShiftInspection(
            inspection_date=date(2026, 12, 2),
            shift_type=ShiftType.AFTERNOON,
            shift_label="Ca Chiều (14h - 07h)",
            shift_duration_hours=17.0,
            nvr_id=1,
            nvr_name="BL2",
            nvr_ip="14.241.63.35",
            total_bytes=1000 * (1024 ** 3),
            used_bytes=500 * (1024 ** 3),
            free_bytes=500 * (1024 ** 3),
            burn_rate_gb_per_hour=20.0,
            required_gb_for_shift=340.0,
            is_sufficient=True,
            shortfall_gb=0.0,
            estimated_hours_remaining=25.0,
            status=ShiftStorageStatus.SAFE,
            telegram_sent=True,
        ))
        await db.commit()

    # Fresh scheduler simulating a server restart at 14:08 after 14:00 already ran
    scheduler = ShiftScheduler(catchup_window_minutes=30)
    monkeypatch.setattr(scheduler, "_execute_audit", fake_execute)

    res = await scheduler.check_and_run_due_shifts(datetime(2026, 12, 2, 14, 8, 0))
    assert res == []
    assert executed == []
