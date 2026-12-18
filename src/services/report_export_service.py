import calendar
import io
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.time_utils import ensure_utc
from src.models.camera import Camera
from src.models.camera_scan_history import CameraScanHistory
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR
from src.models.shift_inspection import ShiftInspection, ShiftStorageStatus, ShiftType
from src.services.google_sheets_service import suggest_sheet_column_name
from src.services.system_settings_service import SystemSettingsService

# Vietnam local timezone (GMT+7) used for accurate shift & date-range bucketing
VN_TZ = timezone(timedelta(hours=7))

MAX_EXPORT_RANGE_DAYS = 366

CAMERA_INCIDENT_TYPES = (
    EventType.VIDEO_LOSS,
    EventType.VIDEO_RESTORED,
)

CAMERA_FAULT_ONLY_TYPES = (
    EventType.VIDEO_LOSS,
)

_EVENT_TYPE_LABELS: Dict[str, str] = {
    EventType.VIDEO_LOSS.value: "Mất tín hiệu Camera",
    EventType.VIDEO_RESTORED.value: "Khôi phục Camera",
}

_SEVERITY_LABELS: Dict[str, str] = {
    EventSeverity.CRITICAL.value: "Nghiêm trọng",
    EventSeverity.WARNING.value: "Cảnh báo",
    EventSeverity.INFO.value: "Thông tin",
}

_SHIFT_STATUS_LABELS: Dict[str, str] = {
    ShiftStorageStatus.SAFE.value: "An toàn",
    ShiftStorageStatus.WARNING_LOW.value: "Cảnh báo thấp",
    ShiftStorageStatus.CRITICAL_INSUFFICIENT.value: "Thiếu dung lượng",
}

# Reusable Excel styles (Enterprise palette)
_THIN_SIDE = Side(border_style="thin", color="CBD5E1")
_DARK_SIDE = Side(border_style="thin", color="475569")
_GRID_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)
_HEADER_BORDER = Border(left=_DARK_SIDE, right=_DARK_SIDE, top=_DARK_SIDE, bottom=_DARK_SIDE)

_FILL_BANNER_STORAGE = PatternFill("solid", fgColor="1E3A5F")
_FILL_BANNER_CAMERA = PatternFill("solid", fgColor="1E4620")
_FILL_SUBHEADER = PatternFill("solid", fgColor="E2E8F0")
_FILL_TABLE_HDR_BLUE = PatternFill("solid", fgColor="2563EB")
_FILL_TABLE_HDR_GREEN = PatternFill("solid", fgColor="2E7D32")
_FILL_SHEET_GREEN = PatternFill("solid", fgColor="93C47D")
_FILL_ZEBRA = PatternFill("solid", fgColor="F8FAFC")
_FILL_OK = PatternFill("solid", fgColor="DCFCE7")
_FILL_WARN = PatternFill("solid", fgColor="FEF3C7")
_FILL_CRIT = PatternFill("solid", fgColor="FEE2E2")
_FILL_INFO = PatternFill("solid", fgColor="E0F2FE")

_FONT_BANNER = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
_FONT_META = Font(name="Calibri", size=10, italic=True, color="334155")
_FONT_HDR_WHITE = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
_FONT_HDR_DARK = Font(name="Calibri", size=10, bold=True, color="0F172A")
_FONT_BODY = Font(name="Calibri", size=10, color="0F172A")
_FONT_BODY_BOLD = Font(name="Calibri", size=10, bold=True, color="0F172A")
_FONT_OK = Font(name="Calibri", size=10, bold=True, color="166534")
_FONT_WARN = Font(name="Calibri", size=10, bold=True, color="92400E")
_FONT_CRIT = Font(name="Calibri", size=10, bold=True, color="991B1B")

_ALIGN_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_ALIGN_LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)
_ALIGN_RIGHT = Alignment(horizontal="right", vertical="center", wrap_text=True)


def resolve_report_period(
    mode: str = "month",
    month: Optional[int] = None,
    year: Optional[int] = None,
    start_date_str: Optional[str] = None,
    end_date_str: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate and resolve a month or custom date range into dates, labels, and filename suffix."""
    now_vn = datetime.now(VN_TZ)
    eff_mode = (mode or "month").strip().lower()

    if eff_mode == "range" or (start_date_str and end_date_str):
        if not start_date_str or not end_date_str:
            raise ValueError("Vui lòng chọn đầy đủ 'Từ ngày' và 'Đến ngày'.")
        try:
            start_d = date.fromisoformat(start_date_str.strip())
            end_d = date.fromisoformat(end_date_str.strip())
        except ValueError as exc:
            raise ValueError("Định dạng ngày không hợp lệ (cần YYYY-MM-DD).") from exc

        if start_d > end_d:
            raise ValueError("'Từ ngày' không được lớn hơn 'Đến ngày'.")
        span_days = (end_d - start_d).days + 1
        if span_days > MAX_EXPORT_RANGE_DAYS:
            raise ValueError(f"Khoảng thời gian xuất báo cáo tối đa {MAX_EXPORT_RANGE_DAYS} ngày.")

        period_label = f"Từ {start_d.strftime('%d/%m/%Y')} đến {end_d.strftime('%d/%m/%Y')}"
        file_suffix = f"{start_d.strftime('%Y%m%d')}_{end_d.strftime('%Y%m%d')}"
        tab_suffix = f"{start_d.strftime('%d.%m')}-{end_d.strftime('%d.%m')}"
        eff_mode = "range"
    else:
        eff_month = month if month is not None else now_vn.month
        eff_year = year if year is not None else now_vn.year
        if not (1 <= eff_month <= 12):
            raise ValueError("Tháng phải nằm trong khoảng từ 1 đến 12.")
        if not (2020 <= eff_year <= 2035):
            raise ValueError("Năm phải nằm trong khoảng từ 2020 đến 2035.")

        _, last_day = calendar.monthrange(eff_year, eff_month)
        start_d = date(eff_year, eff_month, 1)
        end_d = date(eff_year, eff_month, last_day)
        period_label = f"Tháng {eff_month:02d}/{eff_year} ({start_d.strftime('%d/%m/%Y')} - {end_d.strftime('%d/%m/%Y')})"
        file_suffix = f"T{eff_month}_{eff_year}"
        tab_suffix = f"T{eff_month}.{eff_year}"
        eff_mode = "month"

    # Compute both aware UTC (PostgreSQL TIMESTAMPTZ) and naive UTC (SQLite) bounds matching VN_TZ local days
    start_vn_dt = datetime.combine(start_d, time.min, tzinfo=VN_TZ)
    end_vn_exclusive_dt = datetime.combine(end_d + timedelta(days=1), time.min, tzinfo=VN_TZ)
    utc_start_aware = start_vn_dt.astimezone(timezone.utc)
    utc_end_aware = end_vn_exclusive_dt.astimezone(timezone.utc)
    utc_start_naive = utc_start_aware.replace(tzinfo=None)
    utc_end_naive = utc_end_aware.replace(tzinfo=None)

    return {
        "mode": eff_mode,
        "start_date": start_d,
        "end_date": end_d,
        "days_count": (end_d - start_d).days + 1,
        "period_label": period_label,
        "file_suffix": file_suffix,
        "tab_suffix": tab_suffix,
        "utc_start_aware": utc_start_aware,
        "utc_end_aware": utc_end_aware,
        "utc_start_naive": utc_start_naive,
        "utc_end_naive": utc_end_naive,
    }


def _resolve_utc_bounds(db: AsyncSession, period: Dict[str, Any]) -> Tuple[datetime, datetime]:
    """Select timezone-aware UTC bounds on PostgreSQL (asyncpg TIMESTAMPTZ) and naive UTC on SQLite."""
    dialect_name = ""
    try:
        bind = db.get_bind()
        dialect_name = (getattr(getattr(bind, "dialect", None), "name", "") or "").lower()
    except Exception:
        dialect_name = ""

    if dialect_name == "postgresql":
        utc_start = period.get("utc_start_aware") or period["utc_start_naive"].replace(tzinfo=timezone.utc)
        utc_end = period.get("utc_end_aware") or period["utc_end_naive"].replace(tzinfo=timezone.utc)
        return utc_start, utc_end
    return period["utc_start_naive"], period["utc_end_naive"]


def _to_vn_dt(dt: Optional[datetime]) -> Optional[datetime]:
    utc_dt = ensure_utc(dt)
    if utc_dt is None:
        return None
    return utc_dt.astimezone(VN_TZ)


def _iter_dates(start_d: date, end_d: date) -> List[date]:
    days = (end_d - start_d).days + 1
    return [start_d + timedelta(days=i) for i in range(days)]


def _set_col_widths(ws, widths: Dict[int, float]) -> None:
    for col_idx, width in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width


class ReportExportService:
    """Generate separate enterprise Excel (.xlsx) reports for NVR HDD storage and Camera incidents."""

    @classmethod
    async def get_preview_summary(
        cls,
        db: AsyncSession,
        period: Dict[str, Any],
        nvr_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Return fast record counts for Storage and Camera Incidents within the selected period."""
        start_d: date = period["start_date"]
        end_d: date = period["end_date"]
        utc_start, utc_end = _resolve_utc_bounds(db, period)

        # 1. Storage shift records count (strictly NVRs with check_storage enabled)
        all_nvrs = list((await db.execute(select(NVR).order_by(NVR.id.asc()))).scalars().all())
        monitored_nvr_ids = {n.id for n in all_nvrs if getattr(n, "check_storage", True)}
        storage_monitoring_enabled = True
        if nvr_id and nvr_id not in monitored_nvr_ids:
            storage_monitoring_enabled = False
            shift_rows = []
        else:
            shift_conds = [
                ShiftInspection.inspection_date >= start_d,
                ShiftInspection.inspection_date <= end_d,
            ]
            if nvr_id:
                shift_conds.append(ShiftInspection.nvr_id == nvr_id)
            elif monitored_nvr_ids:
                shift_conds.append(ShiftInspection.nvr_id.in_(monitored_nvr_ids))
            else:
                shift_conds.append(ShiftInspection.id < 0)
            shift_rows = list((await db.execute(select(ShiftInspection).where(and_(*shift_conds)))).scalars().all())

        safe_cnt = sum(1 for r in shift_rows if r.status == ShiftStorageStatus.SAFE)
        warn_cnt = sum(1 for r in shift_rows if r.status == ShiftStorageStatus.WARNING_LOW)
        crit_cnt = sum(1 for r in shift_rows if r.status == ShiftStorageStatus.CRITICAL_INSUFFICIENT)

        # 2. Camera-only incident events in VN date window (exclude NVR_OFFLINE / NVR_ONLINE)
        ev_conds = [
            EventLog.event_type.in_(CAMERA_INCIDENT_TYPES),
            EventLog.created_at >= utc_start - timedelta(hours=14),
            EventLog.created_at <= utc_end + timedelta(hours=14),
        ]
        if nvr_id:
            ev_conds.append(EventLog.nvr_id == nvr_id)
        raw_events = list((await db.execute(select(EventLog).where(and_(*ev_conds)))).scalars().all())
        events = [
            ev for ev in raw_events
            if (vn_dt := _to_vn_dt(ev.created_at)) is not None and start_d <= vn_dt.date() <= end_d
        ]

        video_loss_cnt = sum(1 for e in events if e.event_type == EventType.VIDEO_LOSS)
        video_restored_cnt = sum(1 for e in events if e.event_type == EventType.VIDEO_RESTORED)
        unresolved_cnt = sum(
            1 for e in events if e.event_type in CAMERA_FAULT_ONLY_TYPES and not e.is_resolved
        )

        # 3. Camera scan history snapshots in VN date window
        scan_stmt = select(CameraScanHistory).where(
            and_(
                CameraScanHistory.scanned_at >= utc_start - timedelta(hours=14),
                CameraScanHistory.scanned_at <= utc_end + timedelta(hours=14),
            )
        )
        raw_scans = list((await db.execute(scan_stmt)).scalars().all())
        scans_in_range = [
            sc for sc in raw_scans
            if (vn_dt := _to_vn_dt(sc.scanned_at)) is not None and start_d <= vn_dt.date() <= end_d
        ]

        return {
            "mode": period["mode"],
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "days_count": period["days_count"],
            "period_label": period["period_label"],
            "nvr_id": nvr_id,
            "storage": {
                "monitored_nvrs_count": len(monitored_nvr_ids),
                "storage_monitoring_enabled": storage_monitoring_enabled,
                "total_records": len(shift_rows),
                "safe_count": safe_cnt,
                "warning_count": warn_cnt,
                "critical_count": crit_cnt,
                "compliance_rate": round((safe_cnt / len(shift_rows) * 100.0), 1) if shift_rows else 100.0,
            },
            "camera": {
                "total_events": len(events),
                "video_loss_count": video_loss_cnt,
                "video_restored_count": video_restored_cnt,
                "unresolved_count": unresolved_cnt,
                "scan_snapshots": len(scans_in_range),
            },
        }

    @classmethod
    async def build_storage_report_xlsx(
        cls,
        db: AsyncSession,
        period: Dict[str, Any],
        nvr_id: Optional[int] = None,
    ) -> Tuple[bytes, str]:
        """Build a 3-sheet Excel workbook strictly for NVR HDD storage shift monitoring."""
        start_d: date = period["start_date"]
        end_d: date = period["end_date"]
        generated_at = datetime.now(VN_TZ).strftime("%H:%M:%S %d/%m/%Y")

        all_nvrs = list((await db.execute(select(NVR).order_by(NVR.id.asc()))).scalars().all())
        nvr_by_id = {n.id: n for n in all_nvrs}
        monitored_nvrs = [n for n in all_nvrs if getattr(n, "check_storage", True)]
        monitored_nvr_ids = {n.id for n in monitored_nvrs}

        # Strictly export ONLY NVRs with check_storage enabled
        if nvr_id:
            chosen = nvr_by_id.get(nvr_id)
            if not chosen:
                raise ValueError(f"Không tìm thấy đầu ghi ID={nvr_id}.")
            if not getattr(chosen, "check_storage", True):
                raise ValueError(
                    f"Đầu ghi '{chosen.name}' đang tắt kiểm tra dung lượng ổ cứng (chế độ chỉ giám sát Camera)."
                )
            target_nvrs = [chosen]
            nvr_scope_label = chosen.name
        else:
            target_nvrs = monitored_nvrs
            nvr_scope_label = f"Các đầu ghi bật kiểm tra ổ cứng ({len(target_nvrs)} đầu ghi)"

        target_nvr_ids = {n.id for n in target_nvrs}

        gs_cfg = await SystemSettingsService.get_google_sheets_config(db=db)
        saved_col_map: Dict[str, str] = gs_cfg.get("column_map") or {}

        # Query shift inspections strictly for target storage-monitored NVRs
        if not target_nvr_ids:
            records = []
        else:
            conds = [
                ShiftInspection.inspection_date >= start_d,
                ShiftInspection.inspection_date <= end_d,
                ShiftInspection.nvr_id.in_(target_nvr_ids),
            ]
            records = list(
                (
                    await db.execute(
                        select(ShiftInspection)
                        .where(and_(*conds))
                        .order_by(ShiftInspection.inspection_date.asc(), ShiftInspection.nvr_id.asc())
                    )
                ).scalars().all()
            )
            # Sort chronologically: date asc, MORNING before AFTERNOON, nvr_id asc
            records.sort(
                key=lambda r: (
                    r.inspection_date,
                    0 if r.shift_type == ShiftType.MORNING else 1,
                    r.nvr_id,
                )
            )

        def _col_label(n: NVR) -> str:
            mapped = (saved_col_map.get(str(n.id)) or "").strip()
            return mapped or suggest_sheet_column_name(n.name) or n.name

        total_rec = len(records)
        safe_cnt = sum(1 for r in records if r.status == ShiftStorageStatus.SAFE)
        warn_cnt = sum(1 for r in records if r.status == ShiftStorageStatus.WARNING_LOW)
        crit_cnt = sum(1 for r in records if r.status == ShiftStorageStatus.CRITICAL_INSUFFICIENT)
        compliance = round((safe_cnt / total_rec * 100.0), 1) if total_rec > 0 else 100.0

        # Lookup map: (date, shift_type, nvr_id) -> ShiftInspection
        cell_lookup: Dict[Tuple[date, ShiftType, int], ShiftInspection] = {}
        inspector_lookup: Dict[Tuple[date, ShiftType], str] = {}
        for rec in records:
            cell_lookup[(rec.inspection_date, rec.shift_type, rec.nvr_id)] = rec
            if rec.inspector_name and (rec.inspection_date, rec.shift_type) not in inspector_lookup:
                inspector_lookup[(rec.inspection_date, rec.shift_type)] = rec.inspector_name

        wb = Workbook()

        # =====================================================================
        # SHEET 1: Bảng Ca Trực (Matrix format matching daily operations sheet)
        # =====================================================================
        ws1 = wb.active
        ws1.title = f"Bang Ca {period['tab_suffix']}"[:31]
        n_nvr_cols = max(1, len(target_nvrs))
        total_cols_1 = 4 + n_nvr_cols

        ws1.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols_1)
        ws1.cell(1, 1, "BÁO CÁO TỔNG HỢP DUNG LƯỢNG Ổ CỨNG ĐẦU GHI NVR").font = _FONT_BANNER
        ws1.cell(1, 1).fill = _FILL_BANNER_STORAGE
        ws1.cell(1, 1).alignment = _ALIGN_CENTER
        ws1.row_dimensions[1].height = 28

        ws1.merge_cells(start_row=2, start_column=1, end_row=2, end_column=total_cols_1)
        ws1.cell(
            2,
            1,
            f"Kỳ báo cáo: {period['period_label']}  |  Phạm vi: {nvr_scope_label}  |  "
            f"Tổng lượt: {total_rec} (An toàn: {safe_cnt} · Cảnh báo: {warn_cnt} · Thiếu: {crit_cnt} · Đạt: {compliance}%)  |  "
            f"Xuất lúc: {generated_at}",
        ).font = _FONT_META
        ws1.cell(2, 1).fill = _FILL_SUBHEADER
        ws1.cell(2, 1).alignment = _ALIGN_LEFT
        ws1.row_dimensions[2].height = 22

        # Row 3 & Row 4: Two-tier green table header matching Google Sheet
        ws1.merge_cells("A3:A4")
        ws1.merge_cells("B3:B4")
        ws1.merge_cells("C3:C4")
        ws1.merge_cells("D3:D4")
        ws1.cell(3, 1, "NGÀY THÁNG")
        ws1.cell(3, 2, "BUỔI")
        ws1.cell(3, 3, "THỜI GIAN")
        ws1.cell(3, 4, "NGƯỜI KIỂM TRA")
        ws1.merge_cells(start_row=3, start_column=5, end_row=3, end_column=total_cols_1)
        ws1.cell(3, 5, "ĐẦU THU (TRỐNG / TỔNG GB)")

        if target_nvrs:
            for idx, nvr in enumerate(target_nvrs):
                ws1.cell(4, 5 + idx, _col_label(nvr))
        else:
            ws1.cell(4, 5, "(Chưa có đầu ghi)")

        for r in (3, 4):
            ws1.row_dimensions[r].height = 22
            for c in range(1, total_cols_1 + 1):
                cell = ws1.cell(r, c)
                cell.fill = _FILL_SHEET_GREEN
                cell.font = _FONT_HDR_DARK
                cell.alignment = _ALIGN_CENTER
                cell.border = _HEADER_BORDER

        dates_list = _iter_dates(start_d, end_d)
        cur_row = 5
        for d in dates_list:
            r_morning = cur_row
            r_afternoon = cur_row + 1
            ws1.merge_cells(start_row=r_morning, start_column=1, end_row=r_afternoon, end_column=1)
            ws1.cell(r_morning, 1, d.strftime("%d/%m/%Y"))

            for offset, (sh_type, buoi, tg) in enumerate(
                ((ShiftType.MORNING, "Sáng", "7h"), (ShiftType.AFTERNOON, "Chiều", "14h"))
            ):
                rr = cur_row + offset
                ws1.row_dimensions[rr].height = 22
                ws1.cell(rr, 2, buoi)
                ws1.cell(rr, 3, tg)
                ws1.cell(rr, 4, inspector_lookup.get((d, sh_type), ""))

                for idx, nvr in enumerate(target_nvrs):
                    rec = cell_lookup.get((d, sh_type, nvr.id))
                    c_cell = ws1.cell(rr, 5 + idx)
                    if rec:
                        free_gb = round(rec.free_bytes / (1024 ** 3))
                        tot_gb = round(rec.total_bytes / (1024 ** 3))
                        c_cell.value = f"{free_gb}/{tot_gb}"
                        c_cell.number_format = "@"
                        if rec.status == ShiftStorageStatus.CRITICAL_INSUFFICIENT:
                            c_cell.fill = _FILL_CRIT
                            c_cell.font = _FONT_CRIT
                        elif rec.status == ShiftStorageStatus.WARNING_LOW:
                            c_cell.fill = _FILL_WARN
                            c_cell.font = _FONT_WARN
                        else:
                            c_cell.font = _FONT_BODY
                    else:
                        c_cell.value = ""
                        c_cell.font = _FONT_BODY

                for c in range(1, total_cols_1 + 1):
                    cell = ws1.cell(rr, c)
                    if cell.font == Font() or cell.font.name != "Calibri":
                        cell.font = _FONT_BODY_BOLD if c == 1 else _FONT_BODY
                    cell.alignment = _ALIGN_CENTER
                    cell.border = _GRID_BORDER
            cur_row += 2

        ws1.freeze_panes = "E5"
        widths_1 = {1: 14, 2: 10, 3: 11, 4: 19}
        for idx in range(n_nvr_cols):
            widths_1[5 + idx] = 17
        _set_col_widths(ws1, widths_1)

        # =====================================================================
        # SHEET 2: Chi Tiết Theo Ca (Full tabular audit records)
        # =====================================================================
        ws2 = wb.create_sheet(title="Chi Tiet Theo Ca")
        headers_2 = [
            "STT", "Ngày", "Ca trực", "Đầu ghi NVR", "Địa chỉ IP", "Người kiểm tra",
            "Tổng (GB)", "Đã dùng (GB)", "Còn trống (GB)", "% Trống",
            "Tiêu hao (GB/h)", "Yêu cầu ca (GB)", "Còn ghi (giờ)", "Trạng thái", "Telegram",
        ]
        ws2.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers_2))
        ws2.cell(1, 1, f"CHI TIẾT KIỂM TRA DUNG LƯỢNG Ổ CỨNG — {period['period_label']}").font = _FONT_BANNER
        ws2.cell(1, 1).fill = _FILL_BANNER_STORAGE
        ws2.cell(1, 1).alignment = _ALIGN_CENTER
        ws2.row_dimensions[1].height = 26

        ws2.row_dimensions[2].height = 24
        for c_idx, h in enumerate(headers_2, start=1):
            cell = ws2.cell(2, c_idx, h)
            cell.fill = _FILL_TABLE_HDR_BLUE
            cell.font = _FONT_HDR_WHITE
            cell.alignment = _ALIGN_CENTER
            cell.border = _HEADER_BORDER

        if not records:
            ws2.merge_cells(start_row=3, start_column=1, end_row=3, end_column=len(headers_2))
            ws2.cell(3, 1, "Không có dữ liệu kiểm tra dung lượng ổ cứng trong khoảng thời gian đã chọn.").alignment = _ALIGN_CENTER
            ws2.cell(3, 1).font = _FONT_META
        else:
            for idx, rec in enumerate(records, start=1):
                rr = 2 + idx
                ws2.row_dimensions[rr].height = 20
                tot_gb = round(rec.total_bytes / (1024 ** 3), 2)
                used_gb = round(rec.used_bytes / (1024 ** 3), 2)
                free_gb = round(rec.free_bytes / (1024 ** 3), 2)
                pct_free = round((free_gb / tot_gb * 100.0), 1) if tot_gb > 0 else 0.0
                st_label = _SHIFT_STATUS_LABELS.get(rec.status.value, rec.status.value)

                vals = [
                    idx,
                    rec.inspection_date.strftime("%d/%m/%Y"),
                    "Ca Sáng (07h)" if rec.shift_type == ShiftType.MORNING else "Ca Chiều (14h)",
                    rec.nvr_name,
                    rec.nvr_ip,
                    rec.inspector_name or "—",
                    tot_gb,
                    used_gb,
                    free_gb,
                    pct_free,
                    round(rec.burn_rate_gb_per_hour, 2),
                    round(rec.required_gb_for_shift, 1),
                    round(rec.estimated_hours_remaining, 1),
                    st_label,
                    "Đã gửi" if rec.telegram_sent else "Chưa gửi",
                ]
                for c_idx, val in enumerate(vals, start=1):
                    cell = ws2.cell(rr, c_idx, val)
                    cell.font = _FONT_BODY
                    cell.border = _GRID_BORDER
                    if idx % 2 == 0:
                        cell.fill = _FILL_ZEBRA
                    if c_idx in (7, 8, 9, 10, 11, 12, 13):
                        cell.alignment = _ALIGN_RIGHT
                        cell.number_format = "#,##0.00" if c_idx in (7, 8, 9) else "#,##0.0"
                    elif c_idx in (4, 6):
                        cell.alignment = _ALIGN_LEFT
                    else:
                        cell.alignment = _ALIGN_CENTER

                st_cell = ws2.cell(rr, 14)
                if rec.status == ShiftStorageStatus.CRITICAL_INSUFFICIENT:
                    st_cell.fill = _FILL_CRIT
                    st_cell.font = _FONT_CRIT
                elif rec.status == ShiftStorageStatus.WARNING_LOW:
                    st_cell.fill = _FILL_WARN
                    st_cell.font = _FONT_WARN
                else:
                    st_cell.fill = _FILL_OK
                    st_cell.font = _FONT_OK

            ws2.auto_filter.ref = f"A2:{get_column_letter(len(headers_2))}{2 + len(records)}"

        ws2.freeze_panes = "A3"
        _set_col_widths(ws2, {
            1: 6, 2: 13, 3: 16, 4: 18, 5: 16, 6: 18,
            7: 13, 8: 13, 9: 14, 10: 10, 11: 14, 12: 14, 13: 13, 14: 18, 15: 12,
        })

        # =====================================================================
        # SHEET 3: Tổng Hợp Đầu Ghi (Per-NVR executive summary)
        # =====================================================================
        ws3 = wb.create_sheet(title="Tong Hop Dau Ghi")
        headers_3 = [
            "STT", "Đầu ghi NVR", "Cột Sheet", "Địa chỉ IP", "Vị trí",
            "Số ca kiểm tra", "An toàn", "Cảnh báo thấp", "Thiếu dung lượng",
            "Tỷ lệ đạt (%)", "Trống TB (GB)", "Trống thấp nhất (GB)", "Tiêu hao TB (GB/h)",
        ]
        ws3.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers_3))
        ws3.cell(1, 1, f"TỔNG HỢP TÌNH TRẠNG LƯU TRỮ THEO ĐẦU GHI — {period['period_label']}").font = _FONT_BANNER
        ws3.cell(1, 1).fill = _FILL_BANNER_STORAGE
        ws3.cell(1, 1).alignment = _ALIGN_CENTER
        ws3.row_dimensions[1].height = 26

        ws3.row_dimensions[2].height = 24
        for c_idx, h in enumerate(headers_3, start=1):
            cell = ws3.cell(2, c_idx, h)
            cell.fill = _FILL_TABLE_HDR_BLUE
            cell.font = _FONT_HDR_WHITE
            cell.alignment = _ALIGN_CENTER
            cell.border = _HEADER_BORDER

        records_by_nvr: Dict[int, List[ShiftInspection]] = {}
        for rec in records:
            records_by_nvr.setdefault(rec.nvr_id, []).append(rec)

        for idx, nvr in enumerate(target_nvrs, start=1):
            rr = 2 + idx
            ws3.row_dimensions[rr].height = 21
            n_recs = records_by_nvr.get(nvr.id, [])
            cnt = len(n_recs)
            s_ok = sum(1 for r in n_recs if r.status == ShiftStorageStatus.SAFE)
            s_warn = sum(1 for r in n_recs if r.status == ShiftStorageStatus.WARNING_LOW)
            s_crit = sum(1 for r in n_recs if r.status == ShiftStorageStatus.CRITICAL_INSUFFICIENT)
            pct_ok = round((s_ok / cnt * 100.0), 1) if cnt > 0 else 100.0
            free_vals = [r.free_bytes / (1024 ** 3) for r in n_recs]
            avg_free = round(sum(free_vals) / cnt, 1) if cnt > 0 else 0.0
            min_free = round(min(free_vals), 1) if cnt > 0 else 0.0
            avg_burn = round(sum(r.burn_rate_gb_per_hour for r in n_recs) / cnt, 2) if cnt > 0 else 0.0

            vals = [
                idx, nvr.name, _col_label(nvr), f"{nvr.ip}:{nvr.port}", nvr.location or "—",
                cnt, s_ok, s_warn, s_crit, pct_ok, avg_free, min_free, avg_burn,
            ]
            for c_idx, val in enumerate(vals, start=1):
                cell = ws3.cell(rr, c_idx, val)
                cell.font = _FONT_BODY_BOLD if c_idx == 2 else _FONT_BODY
                cell.border = _GRID_BORDER
                if idx % 2 == 0:
                    cell.fill = _FILL_ZEBRA
                if c_idx in (10, 11, 12, 13):
                    cell.alignment = _ALIGN_RIGHT
                    cell.number_format = "#,##0.0"
                elif c_idx in (2, 3, 5):
                    cell.alignment = _ALIGN_LEFT
                else:
                    cell.alignment = _ALIGN_CENTER

            if s_crit > 0:
                ws3.cell(rr, 9).fill = _FILL_CRIT
                ws3.cell(rr, 9).font = _FONT_CRIT
            if s_warn > 0:
                ws3.cell(rr, 8).fill = _FILL_WARN
                ws3.cell(rr, 8).font = _FONT_WARN

        ws3.freeze_panes = "A3"
        _set_col_widths(ws3, {
            1: 6, 2: 16, 3: 16, 4: 20, 5: 22,
            6: 13, 7: 10, 8: 13, 9: 15, 10: 13, 11: 14, 12: 16, 13: 16,
        })

        buf = io.BytesIO()
        wb.save(buf)
        filename = f"Bao_cao_dung_luong_o_ghi_{period['file_suffix']}.xlsx"
        return buf.getvalue(), filename

    @classmethod
    async def build_camera_incidents_report_xlsx(
        cls,
        db: AsyncSession,
        period: Dict[str, Any],
        nvr_id: Optional[int] = None,
        include_restored: bool = True,
    ) -> Tuple[bytes, str]:
        """Build a 3-sheet Excel workbook strictly for Camera & NVR connectivity incidents."""
        start_d: date = period["start_date"]
        end_d: date = period["end_date"]
        utc_start, utc_end = _resolve_utc_bounds(db, period)
        generated_at = datetime.now(VN_TZ).strftime("%H:%M:%S %d/%m/%Y")

        all_nvrs = list((await db.execute(select(NVR).order_by(NVR.id.asc()))).scalars().all())
        nvr_by_id = {n.id: n for n in all_nvrs}
        target_nvrs = [nvr_by_id[nvr_id]] if (nvr_id and nvr_id in nvr_by_id) else all_nvrs
        nvr_scope_label = (
            target_nvrs[0].name if (nvr_id and target_nvrs) else f"Tất cả ({len(target_nvrs)} đầu ghi)"
        )

        # Load cameras to enrich channel names/IPs and reliability summary
        cam_stmt = select(Camera).order_by(Camera.nvr_id.asc(), Camera.channel_no.asc())
        if nvr_id:
            cam_stmt = cam_stmt.where(Camera.nvr_id == nvr_id)
        all_cams = list((await db.execute(cam_stmt)).scalars().all())
        cam_lookup: Dict[Tuple[int, int], Camera] = {(c.nvr_id, c.channel_no): c for c in all_cams}
        cams_count_by_nvr: Counter = Counter(
            c.nvr_id for c in all_cams if c.status not in ("UNASSIGNED", "DISABLED")
        )

        # Query EventLog for camera & NVR outage/recovery events
        ev_types = CAMERA_INCIDENT_TYPES if include_restored else CAMERA_FAULT_ONLY_TYPES
        ev_conds = [
            EventLog.event_type.in_(ev_types),
            EventLog.created_at >= utc_start - timedelta(hours=14),
            EventLog.created_at <= utc_end + timedelta(hours=14),
        ]
        if nvr_id:
            ev_conds.append(EventLog.nvr_id == nvr_id)
        raw_events = list(
            (await db.execute(select(EventLog).where(and_(*ev_conds)).order_by(EventLog.created_at.asc()))).scalars().all()
        )
        events_with_vn: List[Tuple[EventLog, datetime]] = []
        for ev in raw_events:
            vn_dt = _to_vn_dt(ev.created_at)
            if vn_dt is not None and start_d <= vn_dt.date() <= end_d:
                events_with_vn.append((ev, vn_dt))

        # Query CameraScanHistory snapshots in period for shift-level offline peak counts
        raw_scans = list(
            (
                await db.execute(
                    select(CameraScanHistory)
                    .where(
                        and_(
                            CameraScanHistory.scanned_at >= utc_start - timedelta(hours=14),
                            CameraScanHistory.scanned_at <= utc_end + timedelta(hours=14),
                        )
                    )
                    .order_by(CameraScanHistory.scanned_at.asc())
                )
            ).scalars().all()
        )
        scans_with_vn: List[Tuple[CameraScanHistory, datetime]] = []
        for sc in raw_scans:
            vn_dt = _to_vn_dt(sc.scanned_at)
            if vn_dt is not None and start_d <= vn_dt.date() <= end_d:
                scans_with_vn.append((sc, vn_dt))

        total_video_loss = sum(1 for ev, _ in events_with_vn if ev.event_type == EventType.VIDEO_LOSS)
        total_video_restored = sum(1 for ev, _ in events_with_vn if ev.event_type == EventType.VIDEO_RESTORED)
        total_unresolved = sum(
            1 for ev, _ in events_with_vn
            if ev.event_type in CAMERA_FAULT_ONLY_TYPES and not ev.is_resolved
        )

        # Bucket shift incidents by (date, 'MORNING'|'AFTERNOON')
        shift_events: Dict[Tuple[date, str], List[Tuple[EventLog, datetime]]] = {}
        for ev, vn_dt in events_with_vn:
            sh_key = "MORNING" if vn_dt.hour < 14 else "AFTERNOON"
            shift_events.setdefault((vn_dt.date(), sh_key), []).append((ev, vn_dt))

        shift_scans: Dict[Tuple[date, str], List[CameraScanHistory]] = {}
        for sc, vn_dt in scans_with_vn:
            sh_key = "MORNING" if vn_dt.hour < 14 else "AFTERNOON"
            shift_scans.setdefault((vn_dt.date(), sh_key), []).append(sc)

        wb = Workbook()

        # =====================================================================
        # SHEET 1: Theo Ca Trực (Daily Camera-Only Outage Summary matching Sheet 2)
        # =====================================================================
        ws1 = wb.active
        ws1.title = f"Su Co Camera {period['tab_suffix']}"[:31]
        headers_1 = [
            "NGÀY THÁNG", "BUỔI", "THỜI GIAN",
            "CAMERA MẤT", "CHI TIẾT SỰ CỐ / GHI CHÚ",
        ]

        ws1.merge_cells("A1:E1")
        ws1.cell(1, 1, "BÁO CÁO THEO DÕI SỰ CỐ CAMERA HÀNG NGÀY THEO CA TRỰC").font = _FONT_BANNER
        ws1.cell(1, 1).fill = _FILL_BANNER_CAMERA
        ws1.cell(1, 1).alignment = _ALIGN_CENTER
        ws1.row_dimensions[1].height = 28

        ws1.merge_cells("A2:E2")
        ws1.cell(
            2,
            1,
            f"Kỳ báo cáo: {period['period_label']}  |  Phạm vi: {nvr_scope_label}  |  "
            f"Mất tín hiệu Camera: {total_video_loss} lượt · Khôi phục: {total_video_restored} lượt · "
            f"Chưa xử lý: {total_unresolved}  |  Xuất lúc: {generated_at}",
        ).font = _FONT_META
        ws1.cell(2, 1).fill = _FILL_SUBHEADER
        ws1.cell(2, 1).alignment = _ALIGN_LEFT
        ws1.row_dimensions[2].height = 22

        ws1.row_dimensions[3].height = 24
        for c_idx, h in enumerate(headers_1, start=1):
            cell = ws1.cell(3, c_idx, h)
            cell.fill = _FILL_SHEET_GREEN
            cell.font = _FONT_HDR_DARK
            cell.alignment = _ALIGN_CENTER
            cell.border = _HEADER_BORDER

        dates_list = _iter_dates(start_d, end_d)
        cur_row = 4
        for d in dates_list:
            r_morning = cur_row
            r_afternoon = cur_row + 1
            ws1.merge_cells(start_row=r_morning, start_column=1, end_row=r_afternoon, end_column=1)
            ws1.cell(r_morning, 1, d.strftime("%d/%m/%Y"))

            for offset, (sh_key, buoi, tg) in enumerate((("MORNING", "Sáng", "7h"), ("AFTERNOON", "Chiều", "14h"))):
                rr = cur_row + offset
                ev_list = shift_events.get((d, sh_key), [])
                sc_list = shift_scans.get((d, sh_key), [])

                # Collect unique faulty camera channels per NVR (strictly camera faults; ignore NVR offline)
                lost_by_nvr: Dict[str, List[str]] = {}
                restored_set: set = set()

                for ev, _ in ev_list:
                    nvr_obj = nvr_by_id.get(ev.nvr_id) if ev.nvr_id else None
                    n_name = nvr_obj.name if nvr_obj else f"NVR #{ev.nvr_id or '?'}"
                    det = ev.details or {}
                    if ev.event_type == EventType.VIDEO_RESTORED:
                        chs = det.get("channels") or ([det.get("channel_no")] if det.get("channel_no") else [])
                        for ch in chs:
                            restored_set.add((n_name, int(ch)))
                    elif ev.event_type == EventType.VIDEO_LOSS:
                        chs = det.get("channels") or ([det.get("channel_no")] if det.get("channel_no") else [])
                        cam_name = (det.get("camera_name") or "").strip()
                        for ch in chs:
                            ch_i = int(ch)
                            label = f"CH{ch_i:02d}" + (f" {cam_name}" if cam_name and cam_name.lower() != f"camera {ch_i:02d}" else "")
                            if (n_name, ch_i) in restored_set or ev.is_resolved:
                                label += " (đã lên)"
                            lst = lost_by_nvr.setdefault(n_name, [])
                            if label not in lst:
                                lst.append(label)

                # Also consider peak camera offline from scan snapshots (skipping offline NVRs)
                peak_scan_offline = 0
                for sc in sc_list:
                    snap_items = sc.snapshot or []
                    if nvr_id:
                        snap_items = [x for x in snap_items if x.get("nvr_id") == nvr_id]
                    sc_off_sum = 0
                    for item in snap_items:
                        if item.get("nvr_status") == "OFFLINE":
                            continue
                        n_name = item.get("name") or f"NVR #{item.get('nvr_id')}"
                        off_cams = item.get("offline_cameras") or []
                        sc_off_sum += len(off_cams)
                        for oc in off_cams:
                            ch_i = int(oc.get("channel") or 0)
                            c_nm = (oc.get("name") or "").strip()
                            lbl = f"CH{ch_i:02d}" + (f" {c_nm}" if c_nm and c_nm.lower() != f"camera {ch_i:02d}" else "")
                            lst = lost_by_nvr.setdefault(n_name, [])
                            if not any(x.startswith(f"CH{ch_i:02d}") for x in lst):
                                lst.append(lbl)
                    peak_scan_offline = max(peak_scan_offline, sc_off_sum)

                unique_event_cam_cnt = sum(len(v) for v in lost_by_nvr.values())
                cam_lost_val = max(unique_event_cam_cnt, peak_scan_offline)

                note_lines: List[str] = []
                for n_name, ch_labels in lost_by_nvr.items():
                    shown = ch_labels[:6]
                    extra = len(ch_labels) - len(shown)
                    tail = f", ... (+{extra})" if extra > 0 else ""
                    note_lines.append(f"{n_name}: {len(ch_labels)} cam ({', '.join(shown)}{tail})")

                note_text = "\n".join(note_lines)
                ws1.row_dimensions[rr].height = max(21, 16 * max(1, len(note_lines)))

                ws1.cell(rr, 2, buoi)
                ws1.cell(rr, 3, tg)
                ws1.cell(rr, 4, cam_lost_val)
                ws1.cell(rr, 5, note_text)

                for c_idx in range(1, 6):
                    cell = ws1.cell(rr, c_idx)
                    cell.font = _FONT_BODY_BOLD if c_idx == 1 else _FONT_BODY
                    cell.alignment = _ALIGN_LEFT if c_idx == 5 else _ALIGN_CENTER
                    cell.border = _GRID_BORDER

                if cam_lost_val > 0:
                    ws1.cell(rr, 4).fill = _FILL_CRIT
                    ws1.cell(rr, 4).font = _FONT_CRIT

            cur_row += 2

        ws1.freeze_panes = "A4"
        _set_col_widths(ws1, {1: 14, 2: 10, 3: 11, 4: 14, 5: 68})

        # =====================================================================
        # SHEET 2: Chi Tiết Sự Cố (Granular Camera-Only Event Log Timeline)
        # =====================================================================
        ws2 = wb.create_sheet(title="Chi Tiet Su Co")
        headers_2 = [
            "STT", "Thời gian (GMT+7)", "Ngày", "Ca", "Đầu ghi NVR",
            "Kênh", "Tên Camera", "IP Camera", "Loại sự cố", "Mức độ",
            "Nội dung chi tiết", "Trạng thái xử lý", "Nguồn phát hiện",
        ]
        ws2.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers_2))
        ws2.cell(1, 1, f"NHẬT KÝ CHI TIẾT SỰ CỐ MẤT TÍN HIỆU CAMERA — {period['period_label']}").font = _FONT_BANNER
        ws2.cell(1, 1).fill = _FILL_BANNER_CAMERA
        ws2.cell(1, 1).alignment = _ALIGN_CENTER
        ws2.row_dimensions[1].height = 26

        ws2.row_dimensions[2].height = 24
        for c_idx, h in enumerate(headers_2, start=1):
            cell = ws2.cell(2, c_idx, h)
            cell.fill = _FILL_TABLE_HDR_GREEN
            cell.font = _FONT_HDR_WHITE
            cell.alignment = _ALIGN_CENTER
            cell.border = _HEADER_BORDER

        if not events_with_vn:
            ws2.merge_cells(start_row=3, start_column=1, end_row=3, end_column=len(headers_2))
            ws2.cell(3, 1, "Không ghi nhận sự cố mất tín hiệu camera nào trong khoảng thời gian đã chọn.").alignment = _ALIGN_CENTER
            ws2.cell(3, 1).font = _FONT_META
        else:
            for idx, (ev, vn_dt) in enumerate(events_with_vn, start=1):
                rr = 2 + idx
                ws2.row_dimensions[rr].height = 21
                det = ev.details or {}
                nvr_obj = nvr_by_id.get(ev.nvr_id) if ev.nvr_id else None
                n_name = nvr_obj.name if nvr_obj else "Hệ thống"

                ch_no = det.get("channel_no")
                if ch_no is None and isinstance(det.get("channels"), list) and det["channels"]:
                    ch_no = det["channels"][0]
                ch_str = f"CH{int(ch_no):02d}" if ch_no is not None else "—"

                cam_obj = cam_lookup.get((ev.nvr_id, int(ch_no))) if (ev.nvr_id and ch_no is not None) else None
                cam_name = (det.get("camera_name") or (cam_obj.name if cam_obj else "") or "—").strip()
                cam_ip = (det.get("ip") or (cam_obj.ip if cam_obj else "") or "—").strip()

                vals = [
                    idx,
                    vn_dt.strftime("%H:%M:%S %d/%m/%Y"),
                    vn_dt.strftime("%d/%m/%Y"),
                    "Sáng (7h)" if vn_dt.hour < 14 else "Chiều (14h)",
                    n_name,
                    ch_str,
                    cam_name,
                    cam_ip,
                    _EVENT_TYPE_LABELS.get(ev.event_type.value, ev.event_type.value),
                    _SEVERITY_LABELS.get(ev.severity.value, ev.severity.value),
                    ev.message,
                    "Đã xử lý" if ev.is_resolved else "Chưa xử lý",
                    str(det.get("source") or "—"),
                ]
                for c_idx, val in enumerate(vals, start=1):
                    cell = ws2.cell(rr, c_idx, val)
                    cell.font = _FONT_BODY
                    cell.border = _GRID_BORDER
                    if idx % 2 == 0:
                        cell.fill = _FILL_ZEBRA
                    cell.alignment = _ALIGN_LEFT if c_idx in (5, 7, 11) else _ALIGN_CENTER

                ev_cell = ws2.cell(rr, 9)
                if ev.event_type == EventType.VIDEO_LOSS:
                    ev_cell.fill = _FILL_WARN
                    ev_cell.font = _FONT_WARN
                else:
                    ev_cell.fill = _FILL_OK
                    ev_cell.font = _FONT_OK

                res_cell = ws2.cell(rr, 12)
                if ev.is_resolved:
                    res_cell.fill = _FILL_OK
                    res_cell.font = _FONT_OK
                else:
                    res_cell.fill = _FILL_CRIT
                    res_cell.font = _FONT_CRIT

            ws2.auto_filter.ref = f"A2:{get_column_letter(len(headers_2))}{2 + len(events_with_vn)}"

        ws2.freeze_panes = "A3"
        _set_col_widths(ws2, {
            1: 6, 2: 20, 3: 13, 4: 13, 5: 16,
            6: 9, 7: 22, 8: 16, 9: 21, 10: 14, 11: 48, 12: 14, 13: 18,
        })

        # =====================================================================
        # SHEET 3: Thống Kê Đầu Ghi & Kênh Hay Lỗi (Camera-Only Reliability)
        # =====================================================================
        ws3 = wb.create_sheet(title="Thong Ke Do On Dinh")
        headers_3 = [
            "STT", "Đầu ghi NVR", "Địa chỉ IP", "Vị trí", "Camera cấu hình",
            "Lượt mất tín hiệu Cam", "Lượt khôi phục Cam",
            "Sự cố chưa xử lý", "Kênh hay mất nhất",
        ]
        ws3.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers_3))
        ws3.cell(1, 1, f"THỐNG KÊ SỰ CỐ CAMERA THEO ĐẦU GHI — {period['period_label']}").font = _FONT_BANNER
        ws3.cell(1, 1).fill = _FILL_BANNER_CAMERA
        ws3.cell(1, 1).alignment = _ALIGN_CENTER
        ws3.row_dimensions[1].height = 26

        ws3.row_dimensions[2].height = 24
        for c_idx, h in enumerate(headers_3, start=1):
            cell = ws3.cell(2, c_idx, h)
            cell.fill = _FILL_TABLE_HDR_GREEN
            cell.font = _FONT_HDR_WHITE
            cell.alignment = _ALIGN_CENTER
            cell.border = _HEADER_BORDER

        loss_by_nvr_id: Counter = Counter()
        restore_by_nvr_id: Counter = Counter()
        unres_by_nvr_id: Counter = Counter()
        channel_loss_counter: Dict[Tuple[int, int], int] = Counter()
        channel_last_loss: Dict[Tuple[int, int], datetime] = {}

        for ev, vn_dt in events_with_vn:
            nid = ev.nvr_id
            if not nid:
                continue
            if ev.event_type == EventType.VIDEO_LOSS:
                loss_by_nvr_id[nid] += 1
                det = ev.details or {}
                chs = det.get("channels") or ([det.get("channel_no")] if det.get("channel_no") else [])
                for ch in chs:
                    key = (nid, int(ch))
                    channel_loss_counter[key] += 1
                    if key not in channel_last_loss or vn_dt > channel_last_loss[key]:
                        channel_last_loss[key] = vn_dt
            elif ev.event_type == EventType.VIDEO_RESTORED:
                restore_by_nvr_id[nid] += 1

            if ev.event_type in CAMERA_FAULT_ONLY_TYPES and not ev.is_resolved:
                unres_by_nvr_id[nid] += 1

        for idx, nvr in enumerate(target_nvrs, start=1):
            rr = 2 + idx
            ws3.row_dimensions[rr].height = 21
            # Find top faulty channel for this NVR
            nvr_ch_counts = [(ch, cnt) for (nid, ch), cnt in channel_loss_counter.items() if nid == nvr.id]
            nvr_ch_counts.sort(key=lambda x: (-x[1], x[0]))
            if nvr_ch_counts:
                top_ch, top_cnt = nvr_ch_counts[0]
                cam_obj = cam_lookup.get((nvr.id, top_ch))
                top_desc = f"CH{top_ch:02d}" + (f" ({cam_obj.name})" if cam_obj and cam_obj.name else "") + f" — {top_cnt} lần"
            else:
                top_desc = "Không có"

            cam_cfg_cnt = cams_count_by_nvr.get(nvr.id) or int(nvr.channel_count or 0)
            vals = [
                idx, nvr.name, f"{nvr.ip}:{nvr.port}", nvr.location or "—", cam_cfg_cnt,
                loss_by_nvr_id[nvr.id], restore_by_nvr_id[nvr.id],
                unres_by_nvr_id[nvr.id], top_desc,
            ]
            for c_idx, val in enumerate(vals, start=1):
                cell = ws3.cell(rr, c_idx, val)
                cell.font = _FONT_BODY_BOLD if c_idx == 2 else _FONT_BODY
                cell.border = _GRID_BORDER
                if idx % 2 == 0:
                    cell.fill = _FILL_ZEBRA
                cell.alignment = _ALIGN_LEFT if c_idx in (2, 4, 9) else _ALIGN_CENTER

            if loss_by_nvr_id[nvr.id] > 0:
                ws3.cell(rr, 6).fill = _FILL_WARN
                ws3.cell(rr, 6).font = _FONT_WARN
            if unres_by_nvr_id[nvr.id] > 0:
                ws3.cell(rr, 8).fill = _FILL_CRIT
                ws3.cell(rr, 8).font = _FONT_CRIT

        # Sub-table: Top recurring faulty cameras (for maintenance action)
        sub_start = 4 + len(target_nvrs) + 1
        top_faulty = sorted(channel_loss_counter.items(), key=lambda kv: (-kv[1], kv[0]))[:30]
        ws3.merge_cells(start_row=sub_start, start_column=1, end_row=sub_start, end_column=7)
        ws3.cell(sub_start, 1, "TOP CAMERA MẤT TÍN HIỆU NHIỀU NHẤT TRONG KỲ (ƯU TIÊN BẢO TRÌ)").font = _FONT_HDR_DARK
        ws3.cell(sub_start, 1).fill = _FILL_INFO
        ws3.cell(sub_start, 1).alignment = _ALIGN_LEFT
        ws3.row_dimensions[sub_start].height = 24

        sub_hdrs = ["STT", "Đầu ghi NVR", "Kênh", "Tên Camera", "IP Camera", "Số lần mất", "Lần mất gần nhất"]
        ws3.row_dimensions[sub_start + 1].height = 22
        for c_idx, h in enumerate(sub_hdrs, start=1):
            c = ws3.cell(sub_start + 1, c_idx, h)
            c.fill = _FILL_TABLE_HDR_GREEN
            c.font = _FONT_HDR_WHITE
            c.alignment = _ALIGN_CENTER
            c.border = _HEADER_BORDER

        if not top_faulty:
            ws3.merge_cells(start_row=sub_start + 2, start_column=1, end_row=sub_start + 2, end_column=7)
            ws3.cell(sub_start + 2, 1, "Tất cả camera ổn định, chưa ghi nhận kênh mất tín hiệu trong kỳ.").alignment = _ALIGN_CENTER
            ws3.cell(sub_start + 2, 1).font = _FONT_META
        else:
            for idx, ((nid, ch_no), cnt) in enumerate(top_faulty, start=1):
                rr = sub_start + 1 + idx
                ws3.row_dimensions[rr].height = 20
                nvr_obj = nvr_by_id.get(nid)
                cam_obj = cam_lookup.get((nid, ch_no))
                last_dt = channel_last_loss.get((nid, ch_no))
                row_vals = [
                    idx,
                    nvr_obj.name if nvr_obj else f"NVR #{nid}",
                    f"CH{ch_no:02d}",
                    (cam_obj.name if cam_obj and cam_obj.name else f"Camera {ch_no:02d}"),
                    (cam_obj.ip if cam_obj and cam_obj.ip else "—"),
                    cnt,
                    last_dt.strftime("%H:%M:%S %d/%m/%Y") if last_dt else "—",
                ]
                for c_idx, val in enumerate(row_vals, start=1):
                    c = ws3.cell(rr, c_idx, val)
                    c.font = _FONT_CRIT if (c_idx == 6 and cnt >= 3) else _FONT_BODY
                    c.border = _GRID_BORDER
                    c.alignment = _ALIGN_LEFT if c_idx in (2, 4) else _ALIGN_CENTER
                    if c_idx == 6 and cnt >= 3:
                        c.fill = _FILL_CRIT

        ws3.freeze_panes = "A3"
        _set_col_widths(ws3, {
            1: 6, 2: 18, 3: 20, 4: 22, 5: 15,
            6: 18, 7: 16, 8: 16, 9: 28,
        })

        buf = io.BytesIO()
        wb.save(buf)
        filename = f"Bao_cao_su_co_camera_{period['file_suffix']}.xlsx"
        return buf.getvalue(), filename
