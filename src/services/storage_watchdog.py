import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_async_session
from src.integrations.dahua_client import DahuaPollResult
from src.integrations.telegram_client import telegram_client
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.services.shift_service import ShiftService
from src.services.system_settings_service import SystemSettingsService

logger = logging.getLogger(__name__)

# Detection thresholds
FREEZE_THRESHOLD_MINUTES = 30.0          # Alert if used_bytes unchanged for >= 30 mins
MIN_WRITE_DELTA_BYTES = 5 * 1024 * 1024  # 5 MB threshold to consider storage actively writing
FIFO_FULL_FREE_GB = 10.0                 # Skip freeze check when <= 10 GB free (full Overwrite FIFO)
FIFO_FULL_FREE_PCT = 1.5                 # Or <= 1.5% free
ERRATIC_LOW_RATIO = 0.25                 # < 25% of expected GB/h
ERRATIC_SPIKE_RATIO = 2.5                # > 250% of expected GB/h
ERRATIC_LOW_STREAK_LIMIT = 3             # 3 consecutive low-rate cycles (~15 min)
ERRATIC_SPIKE_STREAK_LIMIT = 2           # 2 consecutive spike cycles (~10 min)
TIMEOUT_STREAK_LIMIT = 2                 # 2 consecutive storage CGI timeouts (~10 min)
ALERT_COOLDOWN_SECONDS = 1800            # 30-minute cooldown per (nvr_id, anomaly_code)


@dataclass
class _NVRWatchState:
    baseline_ts: Optional[datetime] = None
    baseline_used_bytes: Optional[int] = None
    last_ts: Optional[datetime] = None
    last_used_bytes: Optional[int] = None
    last_good_disk_count: Optional[int] = None
    timeout_streak: int = 0
    low_rate_streak: int = 0
    spike_streak: int = 0


class StorageWatchdog:
    """Monitors Dahua NVR storage health every 5 minutes for HDD freeze and erratic write behavior."""

    def __init__(
        self,
        freeze_threshold_minutes: float = FREEZE_THRESHOLD_MINUTES,
        cooldown_seconds: int = ALERT_COOLDOWN_SECONDS,
    ) -> None:
        self.freeze_threshold_minutes = freeze_threshold_minutes
        self.cooldown_seconds = cooldown_seconds
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False
        self._states: Dict[int, _NVRWatchState] = {}
        self._active_alerts: Dict[Tuple[int, str], datetime] = {}
        self._wakeup_event: Optional[asyncio.Event] = None

    def reset(self) -> None:
        """Clear in-memory tracking state (primarily for tests)."""
        self._states.clear()
        self._active_alerts.clear()

    def clear_nvr(self, nvr_id: int) -> None:
        """Clear in-memory tracking state and active alert markers for a single NVR."""
        self._states.pop(nvr_id, None)
        for key in [k for k in self._active_alerts if k[0] == nvr_id]:
            self._active_alerts.pop(key, None)

    def notify_config_changed(self) -> None:
        """Wake up sleep immediately so updated nvr_poll_interval_minutes takes effect."""
        if self._wakeup_event is not None:
            self._wakeup_event.set()

    def start(self) -> None:
        """Start the periodic storage watchdog background loop."""
        if self._running:
            return
        self._running = True
        self._wakeup_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="StorageWatchdogLoop")
        interval_min = max(1, settings.NVR_POLL_INTERVAL_MINUTES)
        logger.info(
            "StorageWatchdog STARTED (Default interval: %d min; freeze alert threshold: %.0f min).",
            interval_min,
            self.freeze_threshold_minutes,
        )

    async def stop(self) -> None:
        """Gracefully stop the storage watchdog background loop."""
        if not self._running:
            return
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._wakeup_event = None
        logger.info("StorageWatchdog STOPPED.")

    async def _sleep_interruptible(self, seconds: float) -> None:
        if self._wakeup_event is None:
            await asyncio.sleep(max(1.0, seconds))
            return
        self._wakeup_event.clear()
        try:
            await asyncio.wait_for(self._wakeup_event.wait(), timeout=max(1.0, seconds))
        except asyncio.TimeoutError:
            pass

    async def _run_loop(self) -> None:
        """Periodic polling loop executing every configured nvr_poll_interval_minutes."""
        from src.services.nvr_poller import poll_all_nvrs_storage

        # Short initial delay so FastAPI startup and event streams settle first
        await self._sleep_interruptible(15)
        while self._running:
            interval_min = max(1, settings.NVR_POLL_INTERVAL_MINUTES)
            try:
                cfg = await SystemSettingsService.get_polling_config()
                interval_min = max(1, min(60, int(cfg.get("nvr_poll_interval_minutes", interval_min))))
                await poll_all_nvrs_storage(db=None, send_alerts=True)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("StorageWatchdog poll cycle error: %s", exc, exc_info=True)

            await self._sleep_interruptible(interval_min * 60)

    async def evaluate_nvr_poll(
        self,
        db: AsyncSession,
        nvr: NVR,
        poll_result: DahuaPollResult,
        now: Optional[datetime] = None,
        custom_rates: Optional[Dict[str, float]] = None,
        send_alerts: bool = True,
    ) -> List[str]:
        """Analyze a fresh NVR storage poll sample for freeze, CGI timeout, disk loss, or erratic writes."""
        if not getattr(nvr, "check_storage", True):
            self.clear_nvr(nvr.id)
            return []

        ts = now or poll_result.polled_at or datetime.now(timezone.utc)
        state = self._states.setdefault(nvr.id, _NVRWatchState())
        triggered: List[str] = []

        # Skip offline or HTTP 401/403 NVRs (handled separately by nvr_poller)
        if not poll_result.is_online or poll_result.storage_error:
            state.baseline_ts = None
            state.baseline_used_bytes = None
            state.last_ts = None
            state.last_used_bytes = None
            state.low_rate_streak = 0
            state.spike_streak = 0
            state.timeout_streak = 0
            return triggered

        tele_cfg: Optional[Dict[str, Any]] = None

        async def _get_tele_cfg() -> Dict[str, Any]:
            nonlocal tele_cfg
            if tele_cfg is None:
                tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
            return tele_cfg

        # 1. Check storage CGI timeout while NVR is online (classic Dahua HDD I/O hang)
        if poll_result.storage_timed_out:
            state.timeout_streak += 1
            if state.timeout_streak >= TIMEOUT_STREAK_LIMIT:
                code = "STORAGE_CGI_TIMEOUT"
                await self._raise_anomaly(
                    db=db,
                    nvr=nvr,
                    code=code,
                    title="Đầu ghi treo phản hồi ổ cứng (Timeout CGI)",
                    detail=(
                        f"Đầu ghi '{nvr.name}' vẫn online nhưng không phản hồi truy vấn ổ cứng "
                        f"({state.timeout_streak} chu kỳ liên tiếp). Dấu hiệu treo I/O ổ cứng!"
                    ),
                    severity=EventSeverity.CRITICAL,
                    now=ts,
                    metrics={},
                    send_alerts=send_alerts,
                    tele_cfg=await _get_tele_cfg(),
                )
                triggered.append(code)
            return triggered
        else:
            if (nvr.id, "STORAGE_CGI_TIMEOUT") in self._active_alerts:
                await self._resolve_anomaly(
                    db=db,
                    nvr=nvr,
                    code="STORAGE_CGI_TIMEOUT",
                    title="Đầu ghi phản hồi ổ cứng trở lại",
                    detail=f"Truy vấn ổ cứng trên đầu ghi '{nvr.name}' đã phản hồi bình thường.",
                    now=ts,
                    send_alerts=send_alerts,
                    tele_cfg=await _get_tele_cfg(),
                )
            state.timeout_streak = 0

        # 2. Check sudden disk count drop (e.g. 2 HDDs -> 1 HDD or 0 HDD)
        valid_disks = [
            d for d in (poll_result.hdd_status or [])
            if isinstance(d, dict) and not d.get("permission_denied") and int(d.get("total_bytes") or 0) > 0
        ]
        curr_disk_count = len(valid_disks)
        if state.last_good_disk_count is not None and curr_disk_count < state.last_good_disk_count:
            code = "DISK_COUNT_DROP"
            await self._raise_anomaly(
                db=db,
                nvr=nvr,
                code=code,
                title="Số lượng ổ cứng bị tụt / mất ổ đột ngột",
                detail=(
                    f"Đầu ghi '{nvr.name}' trước đó nhận {state.last_good_disk_count} ổ cứng, "
                    f"hiện chỉ còn {curr_disk_count} ổ!"
                ),
                severity=EventSeverity.CRITICAL,
                now=ts,
                metrics={"prev_disks": state.last_good_disk_count, "curr_disks": curr_disk_count},
                send_alerts=send_alerts,
                tele_cfg=await _get_tele_cfg(),
            )
            triggered.append(code)
        elif curr_disk_count > 0:
            if (nvr.id, "DISK_COUNT_DROP") in self._active_alerts and (
                state.last_good_disk_count is None or curr_disk_count >= state.last_good_disk_count
            ):
                await self._resolve_anomaly(
                    db=db,
                    nvr=nvr,
                    code="DISK_COUNT_DROP",
                    title="Đã nhận lại đủ ổ cứng",
                    detail=f"Đầu ghi '{nvr.name}' đã nhận lại {curr_disk_count} ổ cứng.",
                    now=ts,
                    send_alerts=send_alerts,
                    tele_cfg=await _get_tele_cfg(),
                )
            state.last_good_disk_count = curr_disk_count

        # 3. Aggregate bytes
        total_bytes = sum(int(d.get("total_bytes") or 0) for d in valid_disks)
        used_bytes = sum(int(d.get("used_bytes") or 0) for d in valid_disks)
        if total_bytes <= 0:
            return triggered

        free_bytes = max(0, total_bytes - used_bytes)
        free_gb = free_bytes / (1024 ** 3)
        total_gb = total_bytes / (1024 ** 3)
        free_pct = (free_bytes / total_bytes) * 100.0

        # Skip freeze / erratic write checks when disk is in full 100% Overwrite FIFO mode
        if free_gb <= FIFO_FULL_FREE_GB or free_pct <= FIFO_FULL_FREE_PCT:
            state.baseline_ts = None
            state.baseline_used_bytes = None
            state.last_ts = ts
            state.last_used_bytes = used_bytes
            state.low_rate_streak = 0
            state.spike_streak = 0
            return triggered

        # Require at least 1 active camera before flagging stagnant write
        total_ch = nvr.channel_count if nvr.channel_count and nvr.channel_count > 0 else 16
        active_channels = max(0, total_ch - len(nvr.offline_channels or []))
        if active_channels == 0:
            state.baseline_ts = ts
            state.baseline_used_bytes = used_bytes
            state.last_ts = ts
            state.last_used_bytes = used_bytes
            return triggered

        # 4. 30-Minute Storage Freeze Detection (used_bytes stagnant < 5 MB)
        if state.baseline_ts is None or state.baseline_used_bytes is None:
            state.baseline_ts = ts
            state.baseline_used_bytes = used_bytes
        elif used_bytes < state.baseline_used_bytes - (50 * 1024 * 1024):
            # Storage cleared/reformatted -> reset baseline
            state.baseline_ts = ts
            state.baseline_used_bytes = used_bytes
        elif abs(used_bytes - state.baseline_used_bytes) < MIN_WRITE_DELTA_BYTES:
            stagnant_min = (ts - state.baseline_ts).total_seconds() / 60.0
            if stagnant_min >= self.freeze_threshold_minutes:
                code = "STORAGE_FREEZE"
                await self._raise_anomaly(
                    db=db,
                    nvr=nvr,
                    code=code,
                    title=f"Nghi ngờ treo ổ cứng / Ngừng ghi {stagnant_min:.0f} phút",
                    detail=(
                        f"Đầu ghi '{nvr.name}' vẫn online và còn {free_gb:.2f} GB trống, "
                        f"nhưng dung lượng đã sử dụng đứng yên không tăng trong {stagnant_min:.0f} phút qua!"
                    ),
                    severity=EventSeverity.CRITICAL,
                    now=ts,
                    metrics={
                        "free_gb": free_gb,
                        "total_gb": total_gb,
                        "stagnant_minutes": stagnant_min,
                    },
                    send_alerts=send_alerts,
                    tele_cfg=await _get_tele_cfg(),
                )
                triggered.append(code)
        else:
            # Actively writing again -> reset baseline and resolve freeze alert if open
            state.baseline_ts = ts
            state.baseline_used_bytes = used_bytes
            if (nvr.id, "STORAGE_FREEZE") in self._active_alerts:
                await self._resolve_anomaly(
                    db=db,
                    nvr=nvr,
                    code="STORAGE_FREEZE",
                    title="Ổ cứng đã ghi dữ liệu trở lại",
                    detail=f"Đầu ghi '{nvr.name}' đã tiếp tục ghi dữ liệu bình thường vào ổ cứng.",
                    now=ts,
                    send_alerts=send_alerts,
                    tele_cfg=await _get_tele_cfg(),
                )

        # 5. Erratic / Abnormal Write Rate Detection between consecutive samples
        if state.last_ts is not None and state.last_used_bytes is not None:
            delta_hours = (ts - state.last_ts).total_seconds() / 3600.0
            delta_bytes = used_bytes - state.last_used_bytes
            if delta_hours >= (4.0 / 60.0) and delta_bytes > 0:
                actual_gb_h = (delta_bytes / (1024 ** 3)) / delta_hours
                cfg_rates = custom_rates
                if cfg_rates is None:
                    cfg_rates = (await _get_tele_cfg()).get("burn_rates", {})
                expected_gb_h = ShiftService.calculate_nvr_burn_rate(nvr, cfg_rates)

                if expected_gb_h > 0 and actual_gb_h < expected_gb_h * ERRATIC_LOW_RATIO:
                    state.low_rate_streak += 1
                    state.spike_streak = 0
                    if state.low_rate_streak >= ERRATIC_LOW_STREAK_LIMIT:
                        code = "ERRATIC_WRITE_LOW"
                        await self._raise_anomaly(
                            db=db,
                            nvr=nvr,
                            code=code,
                            title="Ghi dữ liệu chập chờn / Tốc độ tụt bất thường",
                            detail=(
                                f"Đầu ghi '{nvr.name}' ghi chỉ đạt ~{actual_gb_h:.2f} GB/h "
                                f"(thấp hơn nhiều so với mức chuẩn ~{expected_gb_h:.1f} GB/h)."
                            ),
                            severity=EventSeverity.WARNING,
                            now=ts,
                            metrics={
                                "free_gb": free_gb,
                                "total_gb": total_gb,
                                "actual_gb_h": actual_gb_h,
                                "expected_gb_h": expected_gb_h,
                            },
                            send_alerts=send_alerts,
                            tele_cfg=await _get_tele_cfg(),
                        )
                        triggered.append(code)
                elif expected_gb_h > 0 and actual_gb_h > expected_gb_h * ERRATIC_SPIKE_RATIO:
                    state.spike_streak += 1
                    state.low_rate_streak = 0
                    if state.spike_streak >= ERRATIC_SPIKE_STREAK_LIMIT:
                        code = "ERRATIC_WRITE_SPIKE"
                        await self._raise_anomaly(
                            db=db,
                            nvr=nvr,
                            code=code,
                            title="Dung lượng ghi tăng đột biến bất thường",
                            detail=(
                                f"Đầu ghi '{nvr.name}' ghi tới ~{actual_gb_h:.2f} GB/h "
                                f"(vượt ngưỡng chuẩn ~{expected_gb_h:.1f} GB/h)."
                            ),
                            severity=EventSeverity.WARNING,
                            now=ts,
                            metrics={
                                "free_gb": free_gb,
                                "total_gb": total_gb,
                                "actual_gb_h": actual_gb_h,
                                "expected_gb_h": expected_gb_h,
                            },
                            send_alerts=send_alerts,
                            tele_cfg=await _get_tele_cfg(),
                        )
                        triggered.append(code)
                else:
                    state.low_rate_streak = 0
                    state.spike_streak = 0
                    for err_code in ("ERRATIC_WRITE_LOW", "ERRATIC_WRITE_SPIKE"):
                        if (nvr.id, err_code) in self._active_alerts:
                            await self._resolve_anomaly(
                                db=db,
                                nvr=nvr,
                                code=err_code,
                                title="Tốc độ ghi ổ cứng ổn định trở lại",
                                detail=f"Đầu ghi '{nvr.name}' đang ghi ở tốc độ bình thường (~{actual_gb_h:.1f} GB/h).",
                                now=ts,
                                send_alerts=send_alerts,
                                tele_cfg=await _get_tele_cfg(),
                            )

        state.last_ts = ts
        state.last_used_bytes = used_bytes
        return triggered

    async def _raise_anomaly(
        self,
        db: AsyncSession,
        nvr: NVR,
        code: str,
        title: str,
        detail: str,
        severity: EventSeverity,
        now: datetime,
        metrics: Dict[str, Any],
        send_alerts: bool,
        tele_cfg: Dict[str, Any],
    ) -> None:
        """Persist EventLog and send cooldown-protected Telegram alert."""
        alert_key = (nvr.id, code)
        last_sent = self._active_alerts.get(alert_key)
        if last_sent is not None and (now - last_sent).total_seconds() < self.cooldown_seconds:
            return

        if nvr.status == NVRStatus.ONLINE:
            nvr.status = NVRStatus.WARNING

        telegram_sent = False
        if send_alerts and tele_cfg.get("enabled"):
            try:
                telegram_sent = await telegram_client.send_storage_anomaly_alert(
                    nvr_name=nvr.name,
                    ip=f"{nvr.ip}:{nvr.port}",
                    title=title,
                    detail=detail,
                    severity=severity.value,
                    location=nvr.location,
                    metrics=metrics,
                    bot_token=tele_cfg.get("bot_token"),
                    chat_id=tele_cfg.get("chat_id"),
                )
            except Exception as exc:
                logger.warning("Failed to dispatch Telegram storage anomaly alert: %s", exc)

        self._active_alerts[alert_key] = now
        db.add(
            EventLog(
                nvr_id=nvr.id,
                event_type=EventType.HDD_ERROR,
                severity=severity,
                message=f"[{code}] {detail}",
                details={
                    "anomaly_code": code,
                    "source": "storage_watchdog",
                    "metrics": metrics,
                    "telegram_sent": telegram_sent,
                },
                is_resolved=False,
            )
        )
        await db.flush()
        logger.warning("StorageWatchdog ALERT [%s] on NVR '%s': %s", code, nvr.name, detail)

    async def _resolve_anomaly(
        self,
        db: AsyncSession,
        nvr: NVR,
        code: str,
        title: str,
        detail: str,
        now: datetime,
        send_alerts: bool,
        tele_cfg: Dict[str, Any],
    ) -> None:
        """Resolve open watchdog EventLogs and dispatch recovery notification."""
        self._active_alerts.pop((nvr.id, code), None)

        open_stmt = select(EventLog).where(
            EventLog.nvr_id == nvr.id,
            EventLog.event_type == EventType.HDD_ERROR,
            EventLog.is_resolved == False,
        )
        for ev in (await db.execute(open_stmt)).scalars().all():
            if (ev.details or {}).get("anomaly_code") == code:
                ev.is_resolved = True

        telegram_sent = False
        if send_alerts and tele_cfg.get("enabled"):
            try:
                telegram_sent = await telegram_client.send_storage_recovered_alert(
                    nvr_name=nvr.name,
                    ip=f"{nvr.ip}:{nvr.port}",
                    title=title,
                    detail=detail,
                    location=nvr.location,
                    bot_token=tele_cfg.get("bot_token"),
                    chat_id=tele_cfg.get("chat_id"),
                )
            except Exception as exc:
                logger.warning("Failed to dispatch Telegram storage recovery alert: %s", exc)

        db.add(
            EventLog(
                nvr_id=nvr.id,
                event_type=EventType.HDD_NORMAL,
                severity=EventSeverity.INFO,
                message=f"[{code}] {detail}",
                details={
                    "anomaly_code": code,
                    "source": "storage_watchdog",
                    "telegram_sent": telegram_sent,
                },
                is_resolved=True,
            )
        )
        await db.flush()
        logger.info("StorageWatchdog RESOLVED [%s] on NVR '%s': %s", code, nvr.name, detail)


# Global singleton instance
storage_watchdog = StorageWatchdog()
