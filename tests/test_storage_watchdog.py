from datetime import datetime, timedelta, timezone
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.core.database import Base
from src.integrations.dahua_client import DahuaPollResult
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.models.system_setting import SystemSetting
from src.services.event_stream import DahuaEventStreamManager
from src.services.storage_watchdog import StorageWatchdog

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
async def setup_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with SessionLocal() as db:
        db.add_all([
            SystemSetting(key="telegram_bot_token", value="123456:TEST_TOKEN"),
            SystemSetting(key="telegram_chat_id", value="-1001234567890"),
            SystemSetting(key="telegram_enabled", value="true"),
            SystemSetting(key="telegram_emergency_alerts", value="true"),
        ])
        await db.commit()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


def _make_poll_result(
    used_gb: float,
    total_gb: float = 1000.0,
    disk_count: int = 1,
    timed_out: bool = False,
    polled_at: datetime = None,
) -> DahuaPollResult:
    disks = []
    if not timed_out and disk_count > 0:
        per_tot = int((total_gb / disk_count) * (1024 ** 3))
        per_used = int((used_gb / disk_count) * (1024 ** 3))
        for i in range(disk_count):
            disks.append({
                "id": f"dev_sd{chr(97 + i)}",
                "device_name": f"HDD{i + 1}",
                "state": "Normal",
                "is_error": False,
                "total_bytes": per_tot,
                "used_bytes": per_used,
                "free_bytes": max(0, per_tot - per_used),
            })
    return DahuaPollResult(
        is_online=True,
        status=NVRStatus.WARNING if timed_out else NVRStatus.ONLINE,
        hdd_status=disks,
        storage_status_code=408 if timed_out else 200,
        storage_timed_out=timed_out,
        polled_at=polled_at or datetime.now(timezone.utc),
    )


@pytest.mark.asyncio
async def test_storage_freeze_30_minutes_alerts_and_recovers(monkeypatch):
    sent_alerts = []
    sent_recoveries = []

    async def fake_anomaly(**kwargs):
        sent_alerts.append(kwargs)
        return True

    async def fake_recovery(**kwargs):
        sent_recoveries.append(kwargs)
        return True

    monkeypatch.setattr("src.services.storage_watchdog.telegram_client.send_storage_anomaly_alert", fake_anomaly)
    monkeypatch.setattr("src.services.storage_watchdog.telegram_client.send_storage_recovered_alert", fake_recovery)

    async with SessionLocal() as db:
        nvr = NVR(
            name="BL2",
            ip="14.241.63.35",
            port=8889,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
        )
        db.add(nvr)
        await db.commit()

        watchdog = StorageWatchdog(freeze_threshold_minutes=30.0)
        t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)

        # t=0..25 min: stagnant used_gb=500 -> should NOT alert before 30 min
        for mins in (0, 5, 10, 15, 20, 25):
            codes = await watchdog.evaluate_nvr_poll(
                db, nvr, _make_poll_result(used_gb=500.0), now=t0 + timedelta(minutes=mins)
            )
            assert codes == []
        assert len(sent_alerts) == 0

        # t=30 min: stagnant for 30 minutes -> MUST trigger STORAGE_FREEZE & Telegram alert
        codes = await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=500.0), now=t0 + timedelta(minutes=30)
        )
        assert codes == ["STORAGE_FREEZE"]
        assert len(sent_alerts) == 1
        assert "30 phút" in sent_alerts[0]["title"]

        # t=35 min: resumes writing (501.5 GB) -> MUST resolve EventLog & send Telegram recovery
        codes = await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=501.5), now=t0 + timedelta(minutes=35)
        )
        assert codes == []
        assert len(sent_recoveries) == 1

        events = (await db.execute(select(EventLog).order_by(EventLog.id.asc()))).scalars().all()
        assert len(events) == 2
        assert events[0].event_type == EventType.HDD_ERROR
        assert events[0].is_resolved is True
        assert events[1].event_type == EventType.HDD_NORMAL


@pytest.mark.asyncio
async def test_fifo_full_overwrite_disk_not_flagged_as_frozen(monkeypatch):
    sent_alerts = []

    async def fake_anomaly(**kwargs):
        sent_alerts.append(kwargs)
        return True

    monkeypatch.setattr("src.services.storage_watchdog.telegram_client.send_storage_anomaly_alert", fake_anomaly)

    async with SessionLocal() as db:
        nvr = NVR(
            name="BXT 1",
            ip="14.241.63.94",
            port=8884,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
        )
        db.add(nvr)
        await db.commit()

        watchdog = StorageWatchdog(freeze_threshold_minutes=30.0)
        t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)

        # Full 100% disk (free_gb=0) staying at 1000 GB used for 60 mins -> should NOT false-alarm
        for mins in (0, 15, 30, 45, 60):
            codes = await watchdog.evaluate_nvr_poll(
                db, nvr, _make_poll_result(used_gb=1000.0, total_gb=1000.0), now=t0 + timedelta(minutes=mins)
            )
            assert codes == []
        assert len(sent_alerts) == 0


@pytest.mark.asyncio
async def test_storage_cgi_timeout_and_erratic_low_write_and_disk_drop(monkeypatch):
    sent_alerts = []

    async def fake_anomaly(**kwargs):
        sent_alerts.append(kwargs)
        return True

    monkeypatch.setattr("src.services.storage_watchdog.telegram_client.send_storage_anomaly_alert", fake_anomaly)

    async with SessionLocal() as db:
        nvr = NVR(
            name="Kho",
            ip="14.241.64.10",
            port=8885,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
        )
        db.add(nvr)
        await db.commit()

        watchdog = StorageWatchdog(freeze_threshold_minutes=30.0)
        t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)

        # 1. Erratic low write rate: expected ~15.2 GB/h; writing only 0.12 GB per 5m (~1.44 GB/h < 25%) for 3 polls
        await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=500.0, disk_count=2), now=t0, custom_rates={}
        )
        await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=500.12, disk_count=2), now=t0 + timedelta(minutes=5), custom_rates={}
        )
        await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=500.24, disk_count=2), now=t0 + timedelta(minutes=10), custom_rates={}
        )
        codes = await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=500.36, disk_count=2), now=t0 + timedelta(minutes=15), custom_rates={}
        )
        assert "ERRATIC_WRITE_LOW" in codes

        # 2. Disk count drop: 2 -> 1 disk
        codes = await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=501.5, disk_count=1), now=t0 + timedelta(minutes=20), custom_rates={}
        )
        assert "DISK_COUNT_DROP" in codes

        # 3. Two consecutive storage CGI timeouts -> STORAGE_CGI_TIMEOUT
        await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=0, timed_out=True), now=t0 + timedelta(minutes=25), custom_rates={}
        )
        codes = await watchdog.evaluate_nvr_poll(
            db, nvr, _make_poll_result(used_gb=0, timed_out=True), now=t0 + timedelta(minutes=30), custom_rates={}
        )
        assert codes == ["STORAGE_CGI_TIMEOUT"]
        assert len(sent_alerts) == 3


@pytest.mark.asyncio
async def test_event_stream_handles_dahua_storage_failure_and_stop(monkeypatch):
    sent_alerts = []
    sent_recoveries = []

    async def fake_anomaly(**kwargs):
        sent_alerts.append(kwargs)
        return True

    async def fake_recovery(**kwargs):
        sent_recoveries.append(kwargs)
        return True

    monkeypatch.setattr("src.services.event_stream.telegram_client.send_storage_anomaly_alert", fake_anomaly)
    monkeypatch.setattr("src.services.event_stream.telegram_client.send_storage_recovered_alert", fake_recovery)

    async with SessionLocal() as db:
        nvr = NVR(
            name="BXT",
            ip="14.241.63.0",
            port=8883,
            username="admin",
            password="pw",
            status=NVRStatus.ONLINE,
            channel_count=16,
            offline_channels=[],
        )
        db.add(nvr)
        await db.commit()
        nvr_id = nvr.id

    mgr = DahuaEventStreamManager()
    mgr.session_factory = SessionLocal
    mgr._statuses[nvr_id] = {
        "nvr_id": nvr_id,
        "name": "BXT",
        "connected": True,
        "active_losses": set(),
        "active_storage_events": set(),
    }

    await mgr._handle_event_line(nvr_id, "BXT", "Code=StorageFailure;action=Start;index=0")
    assert len(sent_alerts) == 1
    assert "StorageFailure" in sent_alerts[0]["title"]

    await mgr._handle_event_line(nvr_id, "BXT", "Code=StorageFailure;action=Stop;index=0")
    assert len(sent_recoveries) == 1

    async with SessionLocal() as db:
        events = (await db.execute(select(EventLog).order_by(EventLog.id.asc()))).scalars().all()
        assert len(events) == 2
        assert events[0].event_type == EventType.HDD_ERROR
        assert events[0].severity == EventSeverity.CRITICAL
        assert events[0].is_resolved is True
        assert events[1].event_type == EventType.HDD_NORMAL
