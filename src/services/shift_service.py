import calendar
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.time_utils import to_utc_iso

from src.integrations.telegram_client import telegram_client
from src.models.nvr import NVR
from src.models.shift_inspection import ShiftInspection, ShiftStorageStatus, ShiftType
from src.services.shift_import_parser import (
    build_shift_template_xlsx,
    parse_inspection_date,
    parse_log_sheet_file,
    parse_shift_type,
)
from src.services.system_settings_service import SystemSettingsService

logger = logging.getLogger(__name__)

# Default shift duration constants
MORNING_DURATION_HOURS = 7.0      # 07:00 - 14:00 (7 hours)
AFTERNOON_DURATION_HOURS = 17.0   # 14:00 - 07:00 next day (17 hours)


class ShiftService:
    """Manages operational shift storage audits, burn rate calculations, and Telegram alerts."""

    @staticmethod
    def _parse_hhmm(value: Optional[str], default_hour: int, default_minute: int = 0) -> Tuple[int, int]:
        """Parse an 'HH:MM' shift boundary string with safe fallback."""
        if value and isinstance(value, str) and ":" in value:
            parts = value.strip().split(":", 1)
            try:
                hour = int(parts[0])
                minute = int(parts[1])
                if 0 <= hour <= 23 and 0 <= minute <= 59:
                    return (hour, minute)
            except ValueError:
                pass
        return (default_hour, default_minute)

    @staticmethod
    def _format_shift_hour(hour: int, minute: int) -> str:
        return f"{hour:02d}h" if minute == 0 else f"{hour:02d}:{minute:02d}"

    @classmethod
    def _resolve_shift_schedule(
        cls,
        morning_start: str = "07:00",
        afternoon_start: str = "14:00",
    ) -> Tuple[float, float, str, float, str, float]:
        """Compute morning/afternoon boundary hours, labels, and exact durations."""
        mh, mm = cls._parse_hhmm(morning_start, 7, 0)
        ah, am = cls._parse_hhmm(afternoon_start, 14, 0)
        m_hr = mh + mm / 60.0
        a_hr = ah + am / 60.0
        if a_hr <= m_hr:
            mh, mm, ah, am = 7, 0, 14, 0
            m_hr, a_hr = 7.0, 14.0

        m_lbl = cls._format_shift_hour(mh, mm)
        a_lbl = cls._format_shift_hour(ah, am)
        morning_dur = round(a_hr - m_hr, 2)
        afternoon_dur = round(24.0 - morning_dur, 2)
        return (
            m_hr,
            a_hr,
            f"Ca Sáng ({m_lbl} - {a_lbl})",
            morning_dur,
            f"Ca Chiều ({a_lbl} - {m_lbl})",
            afternoon_dur,
        )

    @classmethod
    def get_current_shift_type(
        cls,
        current_time: Optional[datetime] = None,
        morning_start: str = "07:00",
        afternoon_start: str = "14:00",
    ) -> Tuple[ShiftType, str, float]:
        """Determine shift type, human label, and duration from current local time & configured shift hours."""
        now = current_time or datetime.now()
        time_hour = now.hour + now.minute / 60.0
        m_hr, a_hr, m_label, m_dur, a_label, a_dur = cls._resolve_shift_schedule(
            morning_start=morning_start,
            afternoon_start=afternoon_start,
        )
        if m_hr <= time_hour < a_hr:
            return (ShiftType.MORNING, m_label, m_dur)
        return (ShiftType.AFTERNOON, a_label, a_dur)

    @staticmethod
    def calculate_nvr_burn_rate(nvr: NVR, custom_rates: Optional[Dict[str, float]] = None) -> float:
        """Calculate storage burn rate (GB/hour) from calibrated real history or active channel count."""
        custom_rates = custom_rates or {}
        nvr_key = str(nvr.id)
        if nvr_key in custom_rates and float(custom_rates[nvr_key]) > 0:
            return float(custom_rates[nvr_key])

        # Fallback before real history is imported: ~0.95 GB/active channel/hour
        total_channels = nvr.channel_count if nvr.channel_count and nvr.channel_count > 0 else 16
        offline_count = len(nvr.offline_channels or [])
        active_channels = max(1, total_channels - offline_count)
        rate = round(active_channels * 0.95, 2)
        return max(5.0, rate)

    @classmethod
    async def perform_shift_inspection(
        cls,
        db: AsyncSession,
        shift_type: Optional[ShiftType] = None,
        inspection_date: Optional[date] = None,
        send_telegram: bool = True,
        inspector_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute a full shift storage inspection across all NVRs and dispatch Telegram notifications."""
        now = datetime.now()
        today = inspection_date or now.date()

        # Fetch dynamic shift boundaries, custom burn rates & telegram settings in a single query
        tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
        morning_start = tele_cfg.get("morning_start") or "07:00"
        afternoon_start = tele_cfg.get("afternoon_start") or "14:00"
        custom_burn_rates = tele_cfg.get("burn_rates", {})

        if shift_type is None:
            detected_type, shift_label, shift_duration = cls.get_current_shift_type(
                now,
                morning_start=morning_start,
                afternoon_start=afternoon_start,
            )
        else:
            detected_type = shift_type
            shift_label, shift_duration = cls._resolve_shift_metadata(
                shift_type,
                morning_start=morning_start,
                afternoon_start=afternoon_start,
            )

        logger.info("Executing shift inspection for %s (%s, duration: %.1fh)", today, shift_label, shift_duration)

        # Fetch only NVRs with storage monitoring enabled (exclude camera-only NVRs)
        stmt = select(NVR).where(NVR.check_storage == True).order_by(NVR.id)
        res = await db.execute(stmt)
        nvrs = res.scalars().all()

        inspections: List[ShiftInspection] = []
        nvr_reports: List[Dict[str, Any]] = []
        critical_alerts_to_send: List[Dict[str, Any]] = []

        safe_count = 0
        warning_count = 0

        for nvr in nvrs:
            # Aggregate HDD storage
            total_bytes = 0
            used_bytes = 0
            if isinstance(nvr.hdd_status, list):
                for d in nvr.hdd_status:
                    if isinstance(d, dict):
                        total_bytes += int(d.get("total_bytes") or 0)
                        used_bytes += int(d.get("used_bytes") or 0)

            free_bytes = max(0, total_bytes - used_bytes)
            free_gb = round(free_bytes / (1024 ** 3), 2)
            total_gb = round(total_bytes / (1024 ** 3), 2)
            pct_free = round((free_gb / total_gb * 100.0), 1) if total_gb > 0 else 0.0

            burn_rate = cls.calculate_nvr_burn_rate(nvr, custom_burn_rates)
            required_gb = round(burn_rate * shift_duration, 2)
            is_sufficient = free_gb >= required_gb
            shortfall_gb = round(max(0.0, required_gb - free_gb), 2)
            hours_remaining = round(free_gb / burn_rate, 1) if burn_rate > 0 else 9999.0

            # Determine storage status
            if not is_sufficient:
                status = ShiftStorageStatus.CRITICAL_INSUFFICIENT
                warning_count += 1
            elif free_gb < (required_gb * 1.5):
                status = ShiftStorageStatus.WARNING_LOW
                warning_count += 1
            else:
                status = ShiftStorageStatus.SAFE
                safe_count += 1

            # Check if an inspection already exists for today + shift + nvr
            find_stmt = select(ShiftInspection).where(
                and_(
                    ShiftInspection.inspection_date == today,
                    ShiftInspection.shift_type == detected_type,
                    ShiftInspection.nvr_id == nvr.id,
                )
            )
            find_res = await db.execute(find_stmt)
            existing_insp = find_res.scalar_one_or_none()

            actual_inspector = inspector_name or "Trực ban SOC"

            if existing_insp:
                insp = existing_insp
                insp.shift_label = shift_label
                insp.shift_duration_hours = shift_duration
                insp.nvr_name = nvr.name
                insp.nvr_ip = nvr.ip
                insp.inspector_name = actual_inspector
                insp.total_bytes = total_bytes
                insp.used_bytes = used_bytes
                insp.free_bytes = free_bytes
                insp.burn_rate_gb_per_hour = burn_rate
                insp.required_gb_for_shift = required_gb
                insp.is_sufficient = is_sufficient
                insp.shortfall_gb = shortfall_gb
                insp.estimated_hours_remaining = hours_remaining
                insp.status = status
            else:
                insp = ShiftInspection(
                    inspection_date=today,
                    shift_type=detected_type,
                    shift_label=shift_label,
                    shift_duration_hours=shift_duration,
                    nvr_id=nvr.id,
                    nvr_name=nvr.name,
                    nvr_ip=nvr.ip,
                    inspector_name=actual_inspector,
                    total_bytes=total_bytes,
                    used_bytes=used_bytes,
                    free_bytes=free_bytes,
                    burn_rate_gb_per_hour=burn_rate,
                    required_gb_for_shift=required_gb,
                    is_sufficient=is_sufficient,
                    shortfall_gb=shortfall_gb,
                    estimated_hours_remaining=hours_remaining,
                    status=status,
                    telegram_sent=False,
                )
                db.add(insp)

            inspections.append(insp)

            report_item = {
                "nvr_id": nvr.id,
                "name": nvr.name,
                "ip": nvr.ip,
                "port": nvr.port,
                "location": nvr.location,
                "inspector": actual_inspector,
                "total_gb": total_gb,
                "free_gb": free_gb,
                "pct_free": pct_free,
                "burn_rate_gb_h": burn_rate,
                "required_gb": required_gb,
                "is_sufficient": is_sufficient,
                "shortfall_gb": shortfall_gb,
                "hours_remaining": hours_remaining,
                "status": status.value,
            }
            nvr_reports.append(report_item)

            if not is_sufficient:
                critical_alerts_to_send.append(report_item)

        await db.commit()

        # Dispatch Telegram Notifications (skip if no NVRs have storage monitoring enabled)
        telegram_success = False
        if nvrs and send_telegram and tele_cfg.get("enabled", False):
            date_str = today.strftime("%d/%m/%Y")
            overview_sent = await telegram_client.send_shift_overview_report(
                shift_label=shift_label,
                shift_duration_hours=shift_duration,
                date_str=date_str,
                nvr_reports=nvr_reports,
                total_nvrs=len(nvrs),
                safe_count=safe_count,
                warning_count=warning_count,
            )

            alert_sent_count = 0
            for crit in critical_alerts_to_send:
                crit_sent = await telegram_client.send_shift_insufficient_alert(
                    shift_label=shift_label,
                    shift_duration_hours=shift_duration,
                    date_str=date_str,
                    nvr_name=crit["name"],
                    ip=crit["ip"],
                    port=crit["port"],
                    location=crit["location"],
                    free_gb=crit["free_gb"],
                    total_gb=crit["total_gb"],
                    burn_rate_gb_h=crit["burn_rate_gb_h"],
                    required_gb=crit["required_gb"],
                    shortfall_gb=crit["shortfall_gb"],
                    hours_remaining=crit["hours_remaining"],
                )
                if crit_sent:
                    alert_sent_count += 1

            telegram_success = overview_sent or (alert_sent_count > 0)
            if telegram_success:
                now_ts = datetime.now(timezone.utc)
                for insp in inspections:
                    insp.telegram_sent = True
                    insp.telegram_sent_at = now_ts
                await db.commit()

        return {
            "inspection_date": today.isoformat(),
            "shift_type": detected_type.value,
            "shift_label": shift_label,
            "shift_duration_hours": shift_duration,
            "total_nvrs": len(nvrs),
            "safe_count": safe_count,
            "warning_count": warning_count,
            "critical_count": len(critical_alerts_to_send),
            "telegram_sent": telegram_success,
            "reports": nvr_reports,
        }

    @classmethod
    def compute_nvr_burn_metrics(
        cls,
        nvr: NVR,
        free_gb: float,
        custom_rates: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        """Compute hourly burn rate, remaining recording time, and shift sufficiency for an NVR."""
        burn_rate = cls.calculate_nvr_burn_rate(nvr, custom_rates)
        free_gb_clean = max(0.0, round(float(free_gb), 2))
        hours_remaining = round(free_gb_clean / burn_rate, 1) if burn_rate > 0 else 9999.0
        days_remaining = round(hours_remaining / 24.0, 1)

        morning_req = round(burn_rate * MORNING_DURATION_HOURS, 1)
        afternoon_req = round(burn_rate * AFTERNOON_DURATION_HOURS, 1)

        return {
            "burn_rate_gb_h": burn_rate,
            "hours_remaining": hours_remaining,
            "days_remaining": days_remaining,
            "morning_required_gb": morning_req,
            "afternoon_required_gb": afternoon_req,
            "can_last_morning": free_gb_clean >= morning_req,
            "can_last_afternoon": free_gb_clean >= afternoon_req,
        }

    @classmethod
    async def get_hourly_burn_rates(cls, db: AsyncSession) -> List[Dict[str, Any]]:
        """Get per-NVR hourly burn rates and estimated time to full for Dashboard (storage-monitored NVRs only)."""
        stmt = select(NVR).where(NVR.check_storage == True).order_by(NVR.id)
        res = await db.execute(stmt)
        nvrs = res.scalars().all()

        tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
        custom_rates = tele_cfg.get("burn_rates", {})

        result = []
        for nvr in nvrs:
            total_bytes, _, free_bytes = cls._get_nvr_hdd_bytes(nvr)
            free_gb = round(free_bytes / (1024 ** 3), 2)
            total_gb = round(total_bytes / (1024 ** 3), 2)
            metrics = cls.compute_nvr_burn_metrics(nvr, free_gb, custom_rates)

            result.append({
                "nvr_id": nvr.id,
                "name": nvr.name,
                "ip": nvr.ip,
                "port": nvr.port,
                "location": nvr.location,
                "status": nvr.status.value,
                "channel_count": nvr.channel_count,
                "total_gb": total_gb,
                "free_gb": free_gb,
                **metrics,
                "storage_error": nvr.storage_error,
            })

        return result

    @classmethod
    def _resolve_shift_metadata(
        cls,
        shift_type: ShiftType,
        morning_start: str = "07:00",
        afternoon_start: str = "14:00",
    ) -> Tuple[str, float]:
        _, _, m_label, m_dur, a_label, a_dur = cls._resolve_shift_schedule(
            morning_start=morning_start,
            afternoon_start=afternoon_start,
        )
        if shift_type == ShiftType.MORNING:
            return (m_label, m_dur)
        return (a_label, a_dur)

    @staticmethod
    def _get_nvr_hdd_bytes(nvr: NVR) -> Tuple[int, int, int]:
        total_bytes = 0
        used_bytes = 0
        if isinstance(nvr.hdd_status, list):
            for d in nvr.hdd_status:
                if isinstance(d, dict):
                    total_bytes += int(d.get("total_bytes") or 0)
                    used_bytes += int(d.get("used_bytes") or 0)
        free_bytes = max(0, total_bytes - used_bytes)
        return total_bytes, used_bytes, free_bytes

    @classmethod
    def _compute_shift_metrics(
        cls,
        free_gb: float,
        total_gb: Optional[float],
        nvr: NVR,
        burn_rate: float,
        duration_hours: float,
    ) -> Dict[str, Any]:
        free_gb_clean = max(0.0, round(float(free_gb), 2))
        free_bytes = int(round(free_gb_clean * (1024 ** 3)))

        if total_gb is not None and float(total_gb) > 0:
            total_bytes = int(round(float(total_gb) * (1024 ** 3)))
        else:
            live_total_bytes, _, _ = cls._get_nvr_hdd_bytes(nvr)
            total_bytes = live_total_bytes if live_total_bytes > 0 else free_bytes

        if total_bytes < free_bytes:
            total_bytes = free_bytes
        used_bytes = max(0, total_bytes - free_bytes)

        required_gb = round(burn_rate * duration_hours, 2)
        is_sufficient = free_gb_clean >= required_gb
        shortfall_gb = round(max(0.0, required_gb - free_gb_clean), 2)
        hours_remaining = round(free_gb_clean / burn_rate, 1) if burn_rate > 0 else 9999.0

        if not is_sufficient:
            status_val = ShiftStorageStatus.CRITICAL_INSUFFICIENT
        elif free_gb_clean < (required_gb * 1.5):
            status_val = ShiftStorageStatus.WARNING_LOW
        else:
            status_val = ShiftStorageStatus.SAFE

        return {
            "total_bytes": total_bytes,
            "used_bytes": used_bytes,
            "free_bytes": free_bytes,
            "burn_rate": burn_rate,
            "required_gb": required_gb,
            "is_sufficient": is_sufficient,
            "shortfall_gb": shortfall_gb,
            "estimated_hours_remaining": hours_remaining,
            "status": status_val,
        }

    @staticmethod
    async def _upsert_shift_record(
        db: AsyncSession,
        inspection_date: date,
        shift_type: ShiftType,
        nvr: NVR,
        inspector_name: Optional[str],
        metrics: Dict[str, Any],
        shift_label: str,
        shift_duration: float,
    ) -> Tuple[ShiftInspection, bool]:
        """Insert or update a shift inspection uniquely keyed by (date, shift_type, nvr_id)."""
        find_stmt = select(ShiftInspection).where(
            and_(
                ShiftInspection.inspection_date == inspection_date,
                ShiftInspection.shift_type == shift_type,
                ShiftInspection.nvr_id == nvr.id,
            )
        )
        matches = (await db.execute(find_stmt)).scalars().all()
        clean_inspector = (inspector_name or "").strip() or None

        if matches:
            insp = matches[0]
            for duplicate in matches[1:]:
                await db.delete(duplicate)
            insp.shift_label = shift_label
            insp.shift_duration_hours = shift_duration
            insp.nvr_name = nvr.name
            insp.nvr_ip = nvr.ip
            if clean_inspector is not None:
                insp.inspector_name = clean_inspector
            insp.total_bytes = metrics["total_bytes"]
            insp.used_bytes = metrics["used_bytes"]
            insp.free_bytes = metrics["free_bytes"]
            insp.burn_rate_gb_per_hour = metrics["burn_rate"]
            insp.required_gb_for_shift = metrics["required_gb"]
            insp.is_sufficient = metrics["is_sufficient"]
            insp.shortfall_gb = metrics["shortfall_gb"]
            insp.estimated_hours_remaining = metrics["estimated_hours_remaining"]
            insp.status = metrics["status"]
            return insp, False

        insp = ShiftInspection(
            inspection_date=inspection_date,
            shift_type=shift_type,
            shift_label=shift_label,
            shift_duration_hours=shift_duration,
            nvr_id=nvr.id,
            nvr_name=nvr.name,
            nvr_ip=nvr.ip,
            inspector_name=clean_inspector,
            total_bytes=metrics["total_bytes"],
            used_bytes=metrics["used_bytes"],
            free_bytes=metrics["free_bytes"],
            burn_rate_gb_per_hour=metrics["burn_rate"],
            required_gb_for_shift=metrics["required_gb"],
            is_sufficient=metrics["is_sufficient"],
            shortfall_gb=metrics["shortfall_gb"],
            estimated_hours_remaining=metrics["estimated_hours_remaining"],
            status=metrics["status"],
            telegram_sent=False,
        )
        db.add(insp)
        return insp, True

    @classmethod
    async def auto_calculate_burn_rates_from_history(
        cls,
        db: AsyncSession,
        nvr_id: Optional[int] = None,
        nvr_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Automatically learn and calibrate accurate hourly burn rates from historical shift inspections."""
        stmt = select(NVR).order_by(NVR.id)
        if nvr_ids:
            stmt = stmt.where(NVR.id.in_(nvr_ids))
        elif nvr_id:
            stmt = stmt.where(NVR.id == nvr_id)
        else:
            stmt = stmt.where(NVR.check_storage == True)
        res = await db.execute(stmt)
        nvrs = res.scalars().all()

        tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
        burn_rates: Dict[str, float] = tele_cfg.get("burn_rates", {})

        summary = []

        for nvr in nvrs:
            insp_stmt = select(ShiftInspection).where(ShiftInspection.nvr_id == nvr.id)
            insp_res = await db.execute(insp_stmt)
            inspections = list(insp_res.scalars().all())

            # Sort strictly chronologically: Morning (07:00) ALWAYS before Afternoon (14:00) on the same date
            inspections.sort(
                key=lambda r: (
                    r.inspection_date,
                    0 if r.shift_type == ShiftType.MORNING else 1,
                )
            )

            calculated_samples: List[float] = []

            for i in range(len(inspections) - 1):
                cur = inspections[i]
                nxt = inspections[i + 1]

                cur_dt = datetime.combine(
                    cur.inspection_date,
                    datetime.min.time().replace(hour=7 if cur.shift_type == ShiftType.MORNING else 14),
                )
                nxt_dt = datetime.combine(
                    nxt.inspection_date,
                    datetime.min.time().replace(hour=7 if nxt.shift_type == ShiftType.MORNING else 14),
                )
                hours_diff = (nxt_dt - cur_dt).total_seconds() / 3600.0

                if hours_diff <= 0 or hours_diff > 72.0:
                    continue

                cur_free_gb = cur.free_bytes / (1024 ** 3)
                nxt_free_gb = nxt.free_bytes / (1024 ** 3)
                delta_free_gb = cur_free_gb - nxt_free_gb

                # Normal consumption (filter out HDD overwrite resets where free space increases)
                if 1.0 <= delta_free_gb <= 3500.0:
                    hourly_burn = delta_free_gb / hours_diff
                    if 0.5 <= hourly_burn <= 150.0:
                        calculated_samples.append(hourly_burn)

            old_rate = cls.calculate_nvr_burn_rate(nvr, burn_rates)

            if calculated_samples:
                computed_rate = round(sum(calculated_samples) / len(calculated_samples), 2)
                used_fallback = False
            else:
                computed_rate = old_rate
                used_fallback = True

            burn_rates[str(nvr.id)] = computed_rate

            # Update existing shift inspection records for this NVR to use calibrated rate
            for record in inspections:
                record.burn_rate_gb_per_hour = computed_rate
                record.required_gb_for_shift = round(computed_rate * record.shift_duration_hours, 2)
                free_gb = round(record.free_bytes / (1024 ** 3), 2)
                record.is_sufficient = free_gb >= record.required_gb_for_shift
                record.shortfall_gb = round(max(0.0, record.required_gb_for_shift - free_gb), 2)
                record.estimated_hours_remaining = round(free_gb / computed_rate, 1) if computed_rate > 0 else 9999.0
                if not record.is_sufficient:
                    record.status = ShiftStorageStatus.CRITICAL_INSUFFICIENT
                elif free_gb < (record.required_gb_for_shift * 1.5):
                    record.status = ShiftStorageStatus.WARNING_LOW
                else:
                    record.status = ShiftStorageStatus.SAFE

            summary.append({
                "nvr_id": nvr.id,
                "nvr_name": nvr.name,
                "samples_analyzed": len(calculated_samples),
                "used_fallback": used_fallback,
                "old_rate": old_rate,
                "computed_rate": computed_rate,
                "morning_shift_req_gb": round(computed_rate * MORNING_DURATION_HOURS, 1),
                "afternoon_shift_req_gb": round(computed_rate * AFTERNOON_DURATION_HOURS, 1),
            })

        # Save calibrated burn rates to system settings
        await SystemSettingsService.update_telegram_config(burn_rates=burn_rates, db=db)
        await db.commit()

        details = [
            {
                "nvr_id": s["nvr_id"],
                "nvr_name": s["nvr_name"],
                "calibrated_gb_per_hour": s["computed_rate"],
                "sample_count": s["samples_analyzed"],
                "used_fallback": s["used_fallback"],
                "morning_shift_req_gb": s["morning_shift_req_gb"],
                "afternoon_shift_req_gb": s["afternoon_shift_req_gb"],
            }
            for s in summary
        ]

        return {
            "success": True,
            "message": f"Đã tự động tính toán và hiệu chuẩn tốc độ tiêu hao cho {len(summary)} đầu ghi!",
            "calibrated_rates": burn_rates,
            "summary": summary,
            "details": details,
        }

    @classmethod
    async def get_monthly_shift_summary(
        cls,
        db: AsyncSession,
        month: int,
        year: int,
        shift_type: Optional[str] = None,
        nvr_id: Optional[int] = None,
        status: Optional[str] = None,
        page: Optional[int] = None,
        page_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Query aggregated shift audit records for the specified month and year with optional pagination."""
        _, num_days = calendar.monthrange(year, month)
        start_date = date(year, month, 1)
        end_date = date(year, month, num_days)

        conditions = [
            ShiftInspection.inspection_date >= start_date,
            ShiftInspection.inspection_date <= end_date,
        ]

        if shift_type:
            shift_upper = shift_type.strip().upper()
            if shift_upper not in ("MORNING", "AFTERNOON"):
                raise ValueError(f"Invalid shift_type '{shift_type}'. Allowed: MORNING, AFTERNOON.")
            conditions.append(ShiftInspection.shift_type == ShiftType(shift_upper))
        if nvr_id:
            conditions.append(ShiftInspection.nvr_id == nvr_id)
        if status:
            status_upper = status.strip().upper()
            valid_statuses = {s.value for s in ShiftStorageStatus}
            if status_upper not in valid_statuses:
                raise ValueError(
                    f"Invalid status '{status}'. Allowed: {', '.join(sorted(valid_statuses))}."
                )
            conditions.append(ShiftInspection.status == ShiftStorageStatus(status_upper))

        stmt = select(ShiftInspection).where(and_(*conditions))
        res = await db.execute(stmt)
        records = list(res.scalars().all())
        records.sort(
            key=lambda r: (
                -r.inspection_date.toordinal(),
                0 if r.shift_type == ShiftType.AFTERNOON else 1,
                r.nvr_id,
            )
        )

        safe_count = 0
        warning_count = 0
        critical_count = 0
        for r in records:
            if r.status == ShiftStorageStatus.SAFE:
                safe_count += 1
            elif r.status == ShiftStorageStatus.WARNING_LOW:
                warning_count += 1
            else:
                critical_count += 1

        total_inspections = len(records)
        compliance_rate = round((safe_count / total_inspections * 100.0), 1) if total_inspections > 0 else 100.0

        if page is not None and page_size is not None and page_size > 0:
            total_pages = max(1, (total_inspections + page_size - 1) // page_size)
            current_page = min(max(1, page), total_pages)
            start_idx = (current_page - 1) * page_size
            paged_records = records[start_idx : start_idx + page_size]
            effective_page_size = page_size
        else:
            current_page = 1
            total_pages = 1
            paged_records = records
            effective_page_size = total_inspections or 20

        items = []
        for r in paged_records:
            free_gb = round(r.free_bytes / (1024 ** 3), 2)
            total_gb = round(r.total_bytes / (1024 ** 3), 2)
            used_gb = round(r.used_bytes / (1024 ** 3), 2)
            pct_used = round(used_gb / total_gb * 100.0, 1) if total_gb > 0 else 0.0

            items.append({
                "id": r.id,
                "inspection_date": r.inspection_date.isoformat(),
                "shift_type": r.shift_type.value,
                "shift_label": r.shift_label,
                "shift_duration_hours": r.shift_duration_hours,
                "inspector_name": r.inspector_name or "—",
                "nvr_id": r.nvr_id,
                "nvr_name": r.nvr_name,
                "nvr_ip": r.nvr_ip,
                "total_gb": total_gb,
                "used_gb": used_gb,
                "free_gb": free_gb,
                "pct_used": pct_used,
                "burn_rate_gb_per_hour": r.burn_rate_gb_per_hour,
                "required_gb_for_shift": r.required_gb_for_shift,
                "is_sufficient": r.is_sufficient,
                "shortfall_gb": r.shortfall_gb,
                "estimated_hours_remaining": r.estimated_hours_remaining,
                "status": r.status.value,
                "telegram_sent": r.telegram_sent,
                "telegram_sent_at": to_utc_iso(r.telegram_sent_at),
                "created_at": to_utc_iso(r.created_at),
            })

        return {
            "month": month,
            "year": year,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "total_records": total_inspections,
            "safe_count": safe_count,
            "warning_count": warning_count,
            "critical_count": critical_count,
            "compliance_rate": compliance_rate,
            "page": current_page,
            "page_size": effective_page_size,
            "total_pages": total_pages,
            "items": items,
        }

    @classmethod
    async def clear_shift_history(
        cls,
        db: AsyncSession,
        nvr_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Clear shift inspection history records (optionally for a specific NVR)."""
        stmt = select(ShiftInspection)
        if nvr_id:
            stmt = stmt.where(ShiftInspection.nvr_id == nvr_id)
        records = (await db.execute(stmt)).scalars().all()
        count = len(records)
        for r in records:
            await db.delete(r)
        await db.commit()
        return {"success": True, "message": f"Đã xóa {count} bản ghi lịch sử ca trực.", "deleted_count": count}

    @classmethod
    async def preview_log_sheet_file(
        cls,
        db: AsyncSession,
        file_bytes: bytes,
        filename: str,
        sheet_name: Optional[str] = None,
        default_year: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Parse an uploaded Excel/CSV shift log sheet and return preview rows + NVR column suggestions."""
        nvrs = (await db.execute(select(NVR).order_by(NVR.id))).scalars().all()
        parsed = parse_log_sheet_file(
            file_bytes=file_bytes,
            filename=filename,
            nvrs=nvrs,
            sheet_name=sheet_name,
            default_year=default_year,
        )

        nvr_options = []
        for nvr in nvrs:
            tot_bytes, _, _ = cls._get_nvr_hdd_bytes(nvr)
            nvr_options.append({
                "id": nvr.id,
                "name": nvr.name,
                "ip": nvr.ip,
                "total_gb": round(tot_bytes / (1024 ** 3), 2) if tot_bytes > 0 else 0.0,
            })

        return {
            "success": True,
            "filename": parsed["filename"],
            "sheet_names": parsed["sheet_names"],
            "active_sheet": parsed["active_sheet"],
            "detected_columns": parsed["detected_columns"],
            "nvrs": nvr_options,
            "total_rows": len(parsed["rows"]),
            "preview_rows": parsed["rows"][:25],
            "warnings": parsed["warnings"],
        }

    @classmethod
    async def build_excel_template(
        cls,
        db: AsyncSession,
        nvr_id: Optional[int] = None,
    ) -> Tuple[bytes, str]:
        """Generate an .xlsx log-sheet template matching current NVR names."""
        nvrs = (await db.execute(select(NVR).order_by(NVR.id))).scalars().all()
        if not nvrs:
            raise ValueError("Chưa có thiết bị NVR nào trong hệ thống.")
        content = build_shift_template_xlsx(nvrs, target_nvr_id=nvr_id)
        suffix = f"nvr_{nvr_id}" if nvr_id else "tat_ca_dau_ghi"
        return content, f"mau_so_truc_{suffix}.xlsx"

    @classmethod
    async def import_real_shift_rows(
        cls,
        db: AsyncSession,
        rows: List[Dict[str, Any]],
        target_nvr_ids: Optional[List[int]] = None,
        replace_existing: bool = False,
        clear_month: Optional[int] = None,
        clear_year: Optional[int] = None,
        default_inspector: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Validate, upsert (or replace), and recalibrate hourly burn rates from real shift rows."""
        if not rows:
            raise ValueError("Không có dòng dữ liệu hợp lệ nào để nạp.")

        all_nvrs = (await db.execute(select(NVR).order_by(NVR.id))).scalars().all()
        nvr_map: Dict[int, NVR] = {n.id: n for n in all_nvrs}

        # Normalize & deduplicate rows by (date, shift_type, nvr_id) — latest entry wins
        normalized: Dict[Tuple[date, ShiftType, int], Dict[str, Any]] = {}
        affected_set: set = set(target_nvr_ids or [])

        for idx, raw in enumerate(rows, start=1):
            nid = raw.get("nvr_id")
            if nid is None or int(nid) not in nvr_map:
                raise ValueError(f"Dòng {idx}: không tìm thấy đầu ghi NVR ID={nid}.")
            nid_int = int(nid)
            if target_nvr_ids and nid_int not in target_nvr_ids:
                continue

            d_val = parse_inspection_date(raw.get("inspection_date"))
            if d_val is None:
                raise ValueError(f"Dòng {idx}: ngày kiểm tra không hợp lệ ({raw.get('inspection_date')}).")

            s_raw = raw.get("shift_type")
            if isinstance(s_raw, ShiftType):
                s_type = s_raw
            else:
                s_type = parse_shift_type(s_raw)
            if s_type is None:
                raise ValueError(f"Dòng {idx}: ca trực không hợp lệ ({s_raw}).")

            try:
                free_gb = float(raw["free_gb"])
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"Dòng {idx}: dung lượng trống (GB) không hợp lệ.")
            if free_gb < 0:
                raise ValueError(f"Dòng {idx}: dung lượng trống không thể nhỏ hơn 0 GB.")

            total_gb_raw = raw.get("total_gb")
            total_gb = float(total_gb_raw) if total_gb_raw is not None and float(total_gb_raw) > 0 else None

            insp_name = str(raw.get("inspector_name") or default_inspector or "").strip() or None
            normalized[(d_val, s_type, nid_int)] = {
                "date": d_val,
                "shift_type": s_type,
                "nvr_id": nid_int,
                "free_gb": free_gb,
                "total_gb": total_gb,
                "inspector_name": insp_name,
            }
            affected_set.add(nid_int)

        if not normalized:
            raise ValueError("Không có bản ghi nào khớp với đầu ghi / bộ lọc đã chọn.")

        affected_nvr_ids = sorted(affected_set)

        deleted_count = 0
        if replace_existing and affected_nvr_ids:
            del_conds = [ShiftInspection.nvr_id.in_(affected_nvr_ids)]
            if clear_month and clear_year:
                _, num_days = calendar.monthrange(clear_year, clear_month)
                del_conds.append(ShiftInspection.inspection_date >= date(clear_year, clear_month, 1))
                del_conds.append(ShiftInspection.inspection_date <= date(clear_year, clear_month, num_days))
            old_rows = (await db.execute(select(ShiftInspection).where(and_(*del_conds)))).scalars().all()
            deleted_count = len(old_rows)
            for r in old_rows:
                await db.delete(r)
            await db.flush()

        tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
        custom_rates = tele_cfg.get("burn_rates", {})

        created_count = 0
        updated_count = 0
        sorted_keys = sorted(normalized.keys(), key=lambda k: (k[0], 0 if k[1] == ShiftType.MORNING else 1, k[2]))

        for key in sorted_keys:
            item = normalized[key]
            nvr = nvr_map[item["nvr_id"]]
            shift_label, shift_duration = cls._resolve_shift_metadata(item["shift_type"])
            burn_rate = cls.calculate_nvr_burn_rate(nvr, custom_rates)
            metrics = cls._compute_shift_metrics(
                free_gb=item["free_gb"],
                total_gb=item["total_gb"],
                nvr=nvr,
                burn_rate=burn_rate,
                duration_hours=shift_duration,
            )
            _, is_created = await cls._upsert_shift_record(
                db=db,
                inspection_date=item["date"],
                shift_type=item["shift_type"],
                nvr=nvr,
                inspector_name=item["inspector_name"],
                metrics=metrics,
                shift_label=shift_label,
                shift_duration=shift_duration,
            )
            if is_created:
                created_count += 1
            else:
                updated_count += 1

        await db.commit()

        calibration = await cls.auto_calculate_burn_rates_from_history(
            db=db,
            nvr_ids=affected_nvr_ids,
        )

        target_desc = (
            f"đầu ghi '{nvr_map[affected_nvr_ids[0]].name}'"
            if len(affected_nvr_ids) == 1
            else f"{len(affected_nvr_ids)} đầu ghi"
        )
        msg_parts = [f"Đã nạp dữ liệu thật cho {target_desc}: +{created_count} ca mới"]
        if updated_count:
            msg_parts.append(f"cập nhật {updated_count} ca trùng")
        if deleted_count:
            msg_parts.append(f"đã xóa {deleted_count} ca cũ")

        return {
            "success": True,
            "message": ", ".join(msg_parts) + " và đã tự động tính lại tốc độ tiêu hao (GB/h)!",
            "created_count": created_count,
            "updated_count": updated_count,
            "deleted_count": deleted_count,
            "affected_nvr_ids": affected_nvr_ids,
            "nvrs_count": len(affected_nvr_ids),
            "calibration": calibration,
        }

    @classmethod
    async def import_log_sheet_file(
        cls,
        db: AsyncSession,
        file_bytes: bytes,
        filename: str,
        column_mapping: Dict[str, Optional[int]],
        sheet_name: Optional[str] = None,
        only_nvr_id: Optional[int] = None,
        filter_month: Optional[int] = None,
        filter_year: Optional[int] = None,
        replace_existing: bool = False,
    ) -> Dict[str, Any]:
        """Import real shift rows from an uploaded Excel/CSV file using confirmed column-to-NVR mapping."""
        nvrs = (await db.execute(select(NVR).order_by(NVR.id))).scalars().all()
        valid_nvr_ids = {n.id for n in nvrs}

        parsed = parse_log_sheet_file(
            file_bytes=file_bytes,
            filename=filename,
            nvrs=nvrs,
            sheet_name=sheet_name,
            default_year=filter_year,
        )

        active_col_to_nvr: Dict[str, int] = {}
        for col_key, mapped_id in (column_mapping or {}).items():
            if mapped_id is None or mapped_id == "":
                continue
            nid = int(mapped_id)
            if nid not in valid_nvr_ids:
                continue
            if only_nvr_id and nid != only_nvr_id:
                continue
            active_col_to_nvr[str(col_key)] = nid

        if not active_col_to_nvr:
            raise ValueError("Chưa có cột dữ liệu nào được ghép vào đầu ghi mục tiêu.")

        entries: List[Dict[str, Any]] = []
        for row in parsed["rows"]:
            row_date = date.fromisoformat(row["inspection_date"])
            if filter_month and row_date.month != filter_month:
                continue
            if filter_year and row_date.year != filter_year:
                continue
            for col_key, cell in row["cells"].items():
                if col_key not in active_col_to_nvr:
                    continue
                entries.append({
                    "nvr_id": active_col_to_nvr[col_key],
                    "inspection_date": row["inspection_date"],
                    "shift_type": row["shift_type"],
                    "inspector_name": row.get("inspector_name") or None,
                    "free_gb": cell["free_gb"],
                    "total_gb": cell.get("total_gb"),
                })

        if not entries:
            raise ValueError("Không tìm thấy dữ liệu hợp lệ trong file theo bộ lọc / cột đầu ghi đã chọn.")

        target_ids = sorted(set(active_col_to_nvr.values()))
        result = await cls.import_real_shift_rows(
            db=db,
            rows=entries,
            target_nvr_ids=target_ids,
            replace_existing=replace_existing,
            clear_month=filter_month,
            clear_year=filter_year,
        )
        result["warnings"] = parsed["warnings"]
        return result

    @classmethod
    async def capture_live_nvr_shift(
        cls,
        db: AsyncSession,
        nvr_id: Optional[int] = None,
        shift_type: Optional[ShiftType] = None,
        inspection_date: Optional[date] = None,
        inspector_name: Optional[str] = None,
        replace_existing: bool = False,
        send_telegram: bool = False,
    ) -> Dict[str, Any]:
        """Poll real live HDD capacities from Dahua NVR(s), save as shift inspection(s), and recalibrate."""
        from src.services.nvr_poller import poll_all_nvrs_storage, poll_single_nvr

        now = datetime.now()
        target_date = inspection_date or now.date()
        detected_shift = shift_type or cls.get_current_shift_type(now)[0]

        if nvr_id:
            nvrs = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalars().all()
            if not nvrs:
                raise ValueError(f"Không tìm thấy đầu ghi ID={nvr_id}.")
            if not getattr(nvrs[0], "check_storage", True):
                raise ValueError(f"Đầu ghi '{nvrs[0].name}' đang tắt kiểm tra dung lượng ổ cứng (chỉ giám sát Camera).")
            await poll_single_nvr(nvr_id, db=db, storage_only=True)
            nvrs = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalars().all()
        else:
            await poll_all_nvrs_storage(db=db, send_alerts=False)
            nvrs = (await db.execute(select(NVR).where(NVR.check_storage == True).order_by(NVR.id))).scalars().all()

        entries: List[Dict[str, Any]] = []
        skipped_nvrs: List[str] = []

        for nvr in nvrs:
            total_bytes, _, free_bytes = cls._get_nvr_hdd_bytes(nvr)
            if total_bytes <= 0:
                reason = nvr.storage_error or "chưa đọc được dung lượng HDD"
                skipped_nvrs.append(f"{nvr.name}: {reason}")
                continue
            entries.append({
                "nvr_id": nvr.id,
                "inspection_date": target_date.isoformat(),
                "shift_type": detected_shift.value,
                "inspector_name": inspector_name or "Trực ban SOC (Live NVR)",
                "free_gb": round(free_bytes / (1024 ** 3), 2),
                "total_gb": round(total_bytes / (1024 ** 3), 2),
            })

        if not entries:
            detail_msg = f" Chi tiết: {'; '.join(skipped_nvrs)}." if skipped_nvrs else ""
            raise ValueError(
                "Không đọc được dung lượng ổ cứng thực tế từ đầu ghi (kiểm tra kết nối mạng, HDD hoặc quyền Storage trên đầu ghi)." + detail_msg
            )

        result = await cls.import_real_shift_rows(
            db=db,
            rows=entries,
            target_nvr_ids=[e["nvr_id"] for e in entries],
            replace_existing=replace_existing,
            clear_month=None,
            clear_year=None,
        )
        result["skipped_nvrs"] = skipped_nvrs
        if skipped_nvrs:
            result["message"] += f" (Bỏ qua {len(skipped_nvrs)} đầu ghi chưa đọc được ổ cứng: {', '.join(skipped_nvrs)})"

        if send_telegram:
            tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
            if tele_cfg.get("enabled"):
                shift_label, shift_duration = cls._resolve_shift_metadata(detected_shift)
                custom_rates = tele_cfg.get("burn_rates", {})
                nvr_by_id = {n.id: n for n in nvrs}
                reports = []
                safe_c = 0
                warn_c = 0
                for e in entries:
                    nvr = nvr_by_id[e["nvr_id"]]
                    rate = cls.calculate_nvr_burn_rate(nvr, custom_rates)
                    req_gb = round(rate * shift_duration, 2)
                    free_gb = float(e["free_gb"])
                    tot_gb = float(e["total_gb"])
                    is_ok = free_gb >= req_gb
                    if is_ok and free_gb >= req_gb * 1.5:
                        safe_c += 1
                    else:
                        warn_c += 1
                    reports.append({
                        "nvr_id": nvr.id,
                        "name": nvr.name,
                        "ip": nvr.ip,
                        "port": nvr.port,
                        "location": nvr.location,
                        "inspector": e["inspector_name"],
                        "total_gb": tot_gb,
                        "free_gb": free_gb,
                        "pct_free": round(free_gb / tot_gb * 100.0, 1) if tot_gb > 0 else 0.0,
                        "burn_rate_gb_h": rate,
                        "required_gb": req_gb,
                        "is_sufficient": is_ok,
                        "shortfall_gb": round(max(0.0, req_gb - free_gb), 2),
                        "hours_remaining": round(free_gb / rate, 1) if rate > 0 else 9999.0,
                    })
                await telegram_client.send_shift_overview_report(
                    shift_label=shift_label,
                    shift_duration_hours=shift_duration,
                    date_str=target_date.strftime("%d/%m/%Y"),
                    nvr_reports=reports,
                    total_nvrs=len(entries),
                    safe_count=safe_c,
                    warning_count=warn_c,
                )

        return result
