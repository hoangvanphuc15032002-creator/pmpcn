import asyncio
import logging
from datetime import datetime
from typing import List, Optional, Set, Tuple

from sqlalchemy import and_, func, select

from src.core.database import get_async_session
from src.models.shift_inspection import ShiftInspection, ShiftType
from src.services.camera_monitor import scan_all_nvrs_cameras
from src.services.google_sheets_service import GoogleSheetsService
from src.services.nvr_poller import poll_all_nvrs_storage
from src.services.shift_service import ShiftService
from src.services.system_settings_service import SystemSettingsService

logger = logging.getLogger(__name__)

DEFAULT_CATCHUP_WINDOW_MINUTES = 30


class ShiftScheduler:
    """Background scheduler that executes automated storage audits at shift changeover times."""

    def __init__(self, catchup_window_minutes: int = DEFAULT_CATCHUP_WINDOW_MINUTES) -> None:
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False
        self.catchup_window_minutes = catchup_window_minutes
        # Track executed shifts today to prevent duplicate runs: "YYYY-MM-DD:MORNING"
        self._executed_shifts: Set[str] = set()

    @staticmethod
    def _parse_hhmm(time_str: str, fallback: Tuple[int, int]) -> Tuple[int, int]:
        """Parse 'H:MM' or 'HH:MM' into validated (hour, minute) tuple."""
        try:
            parts = str(time_str or "").strip().split(":")
            if len(parts) == 2:
                hr = int(parts[0])
                mn = int(parts[1])
                if 0 <= hr <= 23 and 0 <= mn <= 59:
                    return hr, mn
        except (TypeError, ValueError):
            pass
        return fallback

    def start(self) -> None:
        """Start the background shift scheduler loop."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop(), name="ShiftSchedulerLoop")
        logger.info(
            "ShiftScheduler background service STARTED (07:00 & 14:00 audits, catch-up window: %d min).",
            self.catchup_window_minutes,
        )

    async def stop(self) -> None:
        """Gracefully stop the background scheduler."""
        if not self._running:
            return
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("ShiftScheduler background service STOPPED.")

    async def _run_loop(self) -> None:
        """Loop running every 20 seconds checking for shift trigger and catch-up times."""
        while self._running:
            try:
                await self.check_and_run_due_shifts()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Error in ShiftScheduler loop: %s", exc, exc_info=True)

            await asyncio.sleep(20)

    async def check_and_run_due_shifts(self, current_time: Optional[datetime] = None) -> List[ShiftType]:
        """Check scheduled shift times and run any due or recently missed shift within catch-up window."""
        now = current_time or datetime.now()
        today = now.date()
        today_str = today.strftime("%Y-%m-%d")

        cfg = await SystemSettingsService.get_telegram_config()
        morning_hm = self._parse_hhmm(cfg.get("morning_start", "07:00"), (7, 0))
        afternoon_hm = self._parse_hhmm(cfg.get("afternoon_start", "14:00"), (14, 0))

        schedule_targets = [
            (ShiftType.MORNING, morning_hm),
            (ShiftType.AFTERNOON, afternoon_hm),
        ]

        executed_now: List[ShiftType] = []
        max_delay_seconds = max(0, self.catchup_window_minutes) * 60

        for shift_type, (hr, mn) in schedule_targets:
            shift_key = f"{today_str}:{shift_type.value}"
            if shift_key in self._executed_shifts:
                continue

            scheduled_dt = datetime(now.year, now.month, now.day, hr, mn, 0)
            delay_seconds = (now - scheduled_dt).total_seconds()
            if not (0 <= delay_seconds <= max_delay_seconds):
                continue

            # Guard against duplicate runs after server restarts by checking DB
            already_recorded = await self._shift_already_recorded(today, shift_type, is_catchup=(delay_seconds >= 60))
            if already_recorded:
                self._executed_shifts.add(shift_key)
                logger.debug(
                    "Skipping %s for %s (already recorded in database).",
                    shift_type.value,
                    today_str,
                )
                continue

            self._executed_shifts.add(shift_key)
            if delay_seconds >= 60:
                logger.info(
                    "⏰ Catch-up trigger for missed %s shift (scheduled %02d:%02d, delayed %.1f min)...",
                    shift_type.value,
                    hr,
                    mn,
                    delay_seconds / 60.0,
                )
            else:
                logger.info(
                    "⏰ Triggering scheduled %s shift inspection at %02d:%02d...",
                    shift_type.value,
                    hr,
                    mn,
                )

            await self._execute_audit(shift_type)
            executed_now.append(shift_type)

        # Prune old days from executed set
        if len(self._executed_shifts) > 10:
            self._executed_shifts = {k for k in self._executed_shifts if k.startswith(today_str)}

        return executed_now

    @staticmethod
    async def _shift_already_recorded(today_date, shift_type: ShiftType, is_catchup: bool) -> bool:
        """Check DB to avoid re-running an audit that already executed before a server restart."""
        async with get_async_session() as db:
            conds = [
                ShiftInspection.inspection_date == today_date,
                ShiftInspection.shift_type == shift_type,
            ]
            if not is_catchup:
                conds.append(ShiftInspection.telegram_sent == True)
            stmt = select(func.count(ShiftInspection.id)).where(and_(*conds))
            count = (await db.execute(stmt)).scalar() or 0
            return count > 0

    async def _execute_audit(self, shift_type: ShiftType) -> None:
        """Refresh live HDD storage & camera states, execute shift audit, and sync Google Sheets."""
        try:
            async with get_async_session() as db:
                try:
                    await poll_all_nvrs_storage(db=db, send_alerts=True)
                except Exception as poll_exc:
                    logger.warning("Pre-audit live storage refresh encountered an issue: %s", poll_exc)

                try:
                    await scan_all_nvrs_cameras(
                        db=db,
                        refresh_meta=False,
                        send_alerts=True,
                        record_history=True,
                        is_background=True,
                    )
                except Exception as cam_exc:
                    logger.warning("Pre-audit live camera scan encountered an issue: %s", cam_exc)

                result = await ShiftService.perform_shift_inspection(
                    db=db,
                    shift_type=shift_type,
                    send_telegram=True,
                )
                logger.info(
                    "Shift audit complete: %s - Safe: %d, Warning: %d, Critical: %d, Telegram: %s",
                    result["shift_label"],
                    result["safe_count"],
                    result["warning_count"],
                    result["critical_count"],
                    result["telegram_sent"],
                )

                try:
                    gsheet_res = await GoogleSheetsService.sync_shift(
                        db=db,
                        shift_type=shift_type,
                        force=False,
                    )
                    if not gsheet_res.get("skipped"):
                        logger.info(
                            "Google Sheets shift sync (%s): success=%s — %s",
                            shift_type.value,
                            gsheet_res.get("success"),
                            gsheet_res.get("message"),
                        )
                except Exception as gs_exc:
                    logger.error("Google Sheets shift sync error for %s: %s", shift_type, gs_exc, exc_info=True)
        except Exception as exc:
            logger.error("Failed to execute scheduled shift audit for %s: %s", shift_type, exc, exc_info=True)


# Global singleton instance
shift_scheduler = ShiftScheduler()
