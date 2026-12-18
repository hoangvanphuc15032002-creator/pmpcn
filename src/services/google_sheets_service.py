import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.camera import Camera
from src.models.nvr import NVR, NVRStatus
from src.models.shift_inspection import ShiftType
from src.services.shift_service import ShiftService
from src.services.system_settings_service import SystemSettingsService

logger = logging.getLogger(__name__)

# Friendly default header suggestions matching the operations Google Sheet layout
DEFAULT_NVR_COLUMN_ALIASES: Dict[str, str] = {
    "bl": "Bảo Lâm",
    "bl2": "Bảo Lâm 2",
    "bl 2": "Bảo Lâm 2",
    "kho": "Kho",
    "bxt 1": "Bến xe tải 1",
    "bxt1": "Bến xe tải 1",
    "bxt": "Bến xe tải",
    "xe nang": "Xe nâng",
    "xe nâng": "Xe nâng",
    "bai 83ha": "B6",
    "bai83ha": "B6",
    "b6": "B6",
    "chima": "Chi Ma",
    "chi ma": "Chi Ma",
    "cfs": "CFS",
}

_GENERIC_CAM_NAME_RE = re.compile(
    r"^(?:cam(?:era)?|kênh|kenh|ch|channel|ip\s*cam(?:era)?)\s*0*\d+$",
    re.IGNORECASE,
)


def suggest_sheet_column_name(nvr_name: str) -> str:
    """Suggest the Google Sheet column header corresponding to an NVR display name."""
    raw = (nvr_name or "").strip()
    if not raw:
        return ""
    norm = re.sub(r"\s+", " ", raw.lower()).strip()
    return DEFAULT_NVR_COLUMN_ALIASES.get(norm, raw)


def format_month_sheet_name(target_date: date) -> str:
    """Format monthly sheet tab name without leading zero: e.g. T12.2026, T1.2027."""
    return f"T{target_date.month}.{target_date.year}"


def format_nvr_storage_cell(nvr: NVR, per_drive_multiline: bool = True) -> str:
    """Format an NVR's live HDD capacity into Google Sheet 'free/total' integer GB notation.

    Examples:
        - Single 11TB drive:  '4219/11161'
        - Dual 5.5TB drives:  '1052/5516\\n5516/5516'
        - Offline NVR (no data): 'OFFLINE'
    """
    valid_drives: List[Tuple[int, int]] = []
    if isinstance(nvr.hdd_status, list):
        for d in nvr.hdd_status:
            if not isinstance(d, dict) or d.get("permission_denied"):
                continue
            tot_b = int(d.get("total_bytes") or 0)
            used_b = int(d.get("used_bytes") or 0)
            if tot_b <= 0:
                continue
            free_b = max(0, tot_b - used_b)
            valid_drives.append((free_b, tot_b))

    if not valid_drives:
        if nvr.status == NVRStatus.OFFLINE:
            return "OFFLINE"
        if nvr.storage_error:
            return "403"
        return ""

    if per_drive_multiline:
        lines = [
            f"{int(round(free_b / (1024 ** 3)))}/{int(round(tot_b / (1024 ** 3)))}"
            for free_b, tot_b in valid_drives
        ]
        return "\n".join(lines)

    tot_sum = sum(t for _, t in valid_drives)
    free_sum = sum(f for f, _ in valid_drives)
    return f"{int(round(free_sum / (1024 ** 3)))}/{int(round(tot_sum / (1024 ** 3)))}"


def _format_camera_outage_note_for_nvr(nvr: NVR, nvr_cams: List[Camera]) -> Tuple[int, Optional[str]]:
    """Return (offline_count, formatted_note_line) for one NVR on the daily camera sheet."""
    if nvr.status == NVRStatus.OFFLINE:
        # Entire NVR unreachable: count configured channels if available, note clearly
        configured = [c for c in nvr_cams if c.status not in ("UNASSIGNED", "DISABLED")]
        off_cnt = len(configured) if configured else int(nvr.channel_count or 0)
        return off_cnt, f"Đầu thu {nvr.name} off"

    if nvr_cams:
        offline_cams = [c for c in nvr_cams if c.status in ("OFFLINE", "WARNING")]
        if not offline_cams:
            return 0, None

        named_labels: List[str] = []
        generic_channels: List[str] = []
        for cam in offline_cams:
            nm = (cam.name or "").strip()
            if nm and not _GENERIC_CAM_NAME_RE.match(nm):
                named_labels.append(nm)
            else:
                generic_channels.append(str(cam.channel_no))

        parts: List[str] = []
        if named_labels:
            shown = named_labels[:5]
            extra = len(named_labels) - len(shown)
            txt = ", ".join(shown) + (f" (+{extra})" if extra > 0 else "")
            parts.append(txt)
        if generic_channels:
            shown_ch = generic_channels[:8]
            extra_ch = len(generic_channels) - len(shown_ch)
            ch_txt = "kênh " + ",".join(shown_ch) + (f" (+{extra_ch})" if extra_ch > 0 else "")
            parts.append(ch_txt)

        detail = "; ".join(parts)
        cnt = len(offline_cams)
        if named_labels:
            return cnt, f"{nvr.name}: {cnt} cam ({detail})"
        return cnt, f"{nvr.name}: {cnt} cam ({detail})"

    # Fallback when no Camera rows are persisted yet: use NVR.offline_channels
    off_chs = sorted({
        int(ch) for ch in (nvr.offline_channels or [])
        if isinstance(ch, int) or (isinstance(ch, str) and ch.isdigit())
    })
    if not off_chs:
        return 0, None
    ch_str = ",".join(str(c) for c in off_chs[:8])
    extra = len(off_chs) - 8
    suffix = f" (+{extra})" if extra > 0 else ""
    return len(off_chs), f"{nvr.name}: {len(off_chs)} cam (kênh {ch_str}{suffix})"


class GoogleSheetsService:
    """Sync automated 07h & 14h HDD storage and camera outage reports to Google Sheets via Apps Script Webhooks."""

    @classmethod
    def resolve_shift_labels(cls, shift_type: ShiftType) -> Tuple[str, str]:
        if shift_type == ShiftType.MORNING:
            return ("Sáng", "7h")
        return ("Chiều", "14h")

    @classmethod
    async def build_storage_payload(
        cls,
        db: AsyncSession,
        shift_type: ShiftType,
        target_date: date,
        cfg: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build JSON payload for the HDD Storage Google Sheet."""
        nvrs = list((await db.execute(select(NVR).order_by(NVR.id.asc()))).scalars().all())
        col_map: Dict[str, str] = cfg.get("column_map") or {}
        per_drive = bool(cfg.get("per_drive_multiline", True))

        entries: List[Dict[str, Any]] = []
        for nvr in nvrs:
            # Skip camera-only NVRs that disabled storage monitoring
            if not getattr(nvr, "check_storage", True):
                continue

            mapped_col = col_map.get(str(nvr.id))
            if mapped_col is None:
                mapped_col = suggest_sheet_column_name(nvr.name)
            mapped_col = mapped_col.strip()
            if not mapped_col:
                # User explicitly left this NVR's column blank -> skip
                continue

            cell_value = format_nvr_storage_cell(nvr, per_drive_multiline=per_drive)
            entries.append({
                "nvr_id": nvr.id,
                "nvr_name": nvr.name,
                "column_name": mapped_col,
                "value": cell_value,
            })

        buoi, thoi_gian = cls.resolve_shift_labels(shift_type)
        return {
            "secret": cfg.get("secret_token", ""),
            "action": "sync_storage",
            "sheet_name": format_month_sheet_name(target_date),
            "year": target_date.year,
            "month": target_date.month,
            "day": target_date.day,
            "date_str": target_date.strftime("%d/%m/%Y"),
            "shift_type": shift_type.value,
            "buoi": buoi,
            "thoi_gian": thoi_gian,
            "inspector": "",
            "overwrite_inspector": False,
            "entries": entries,
        }

    @classmethod
    async def build_camera_payload(
        cls,
        db: AsyncSession,
        shift_type: ShiftType,
        target_date: date,
        cfg: Dict[str, Any],
        overwrite_note: bool = False,
    ) -> Dict[str, Any]:
        """Build JSON payload for the Daily Camera Status Google Sheet (includes ALL NVRs)."""
        nvrs = list((await db.execute(select(NVR).order_by(NVR.id.asc()))).scalars().all())
        all_cams = list(
            (await db.execute(select(Camera).order_by(Camera.nvr_id.asc(), Camera.channel_no.asc()))).scalars().all()
        )
        cams_by_nvr: Dict[int, List[Camera]] = {}
        for cam in all_cams:
            cams_by_nvr.setdefault(cam.nvr_id, []).append(cam)

        total_offline = 0
        total_online = 0
        total_configured = 0
        offline_nvrs = 0
        note_lines: List[str] = []

        for nvr in nvrs:
            nvr_cams = cams_by_nvr.get(nvr.id, [])
            if nvr.status == NVRStatus.OFFLINE:
                offline_nvrs += 1

            if nvr_cams:
                cfg_cams = [c for c in nvr_cams if c.status not in ("UNASSIGNED", "DISABLED")]
                total_configured += len(cfg_cams)
                total_online += sum(1 for c in cfg_cams if c.status == "ONLINE")
            else:
                total_configured += int(nvr.channel_count or 0)
                off_len = len(nvr.offline_channels or [])
                total_online += max(0, int(nvr.channel_count or 0) - off_len)

            nvr_off_cnt, note_line = _format_camera_outage_note_for_nvr(nvr, nvr_cams)
            total_offline += nvr_off_cnt
            if note_line:
                note_lines.append(note_line)

        buoi, thoi_gian = cls.resolve_shift_labels(shift_type)
        return {
            "secret": cfg.get("secret_token", ""),
            "action": "sync_camera",
            "sheet_name": format_month_sheet_name(target_date),
            "year": target_date.year,
            "month": target_date.month,
            "day": target_date.day,
            "date_str": target_date.strftime("%d/%m/%Y"),
            "shift_type": shift_type.value,
            "buoi": buoi,
            "thoi_gian": thoi_gian,
            "inspector": "",
            "overwrite_inspector": False,
            "overwrite_note": overwrite_note,
            "offline_cameras": total_offline,
            "online_cameras": total_online,
            "total_cameras": total_configured,
            "offline_nvrs": offline_nvrs,
            "note": "\n".join(note_lines),
        }

    ALLOWED_WEBHOOK_HOSTS = frozenset({"script.google.com", "script.googleusercontent.com"})

    @classmethod
    def _validate_webhook_url(cls, raw_url: str, *, allow_redirect_host: bool = False) -> Optional[str]:
        """Validate Google Apps Script webhook URL against strict HTTPS & host allowlist (SSRF protection)."""
        from urllib.parse import urlparse

        url = (raw_url or "").strip()
        if not url:
            return "Chưa nhập đường dẫn Webhook Google Apps Script."

        parsed = urlparse(url)
        if parsed.scheme.lower() != "https":
            return "URL Webhook bắt buộc sử dụng giao thức HTTPS (https://script.google.com/...)."
        if parsed.username or parsed.password:
            return "URL Webhook không được chứa thông tin xác thực nhúng."
        if parsed.port is not None and parsed.port != 443:
            return "URL Webhook không được dùng cổng tùy chỉnh (chỉ cho phép HTTPS cổng 443)."

        host = (parsed.hostname or "").lower()
        allowed = cls.ALLOWED_WEBHOOK_HOSTS if allow_redirect_host else {"script.google.com"}
        if host not in allowed:
            return (
                "URL Webhook không thuộc tên miền hợp lệ của Google Apps Script "
                "(chỉ chấp nhận https://script.google.com/...)."
            )
        return None

    @classmethod
    async def post_to_webhook(
        cls,
        webhook_url: str,
        payload: Dict[str, Any],
        timeout_seconds: float = 25.0,
    ) -> Dict[str, Any]:
        """POST JSON to a Google Apps Script Web App URL with strict SSRF host/redirect validation."""
        from urllib.parse import urljoin

        url = (webhook_url or "").strip()
        validation_err = cls._validate_webhook_url(url, allow_redirect_host=False)
        if validation_err:
            return {"success": False, "message": validation_err}

        try:
            async with httpx.AsyncClient(
                timeout=timeout_seconds,
                follow_redirects=False,
                headers={"Content-Type": "application/json"},
            ) as client:
                resp = await client.post(url, json=payload)

                # Safely follow Google Apps Script's 302 redirect ONLY to validated Google script hosts
                hops = 0
                while resp.status_code in (301, 302, 303, 307, 308) and hops < 3:
                    loc = resp.headers.get("location")
                    if not loc:
                        break
                    next_url = urljoin(str(resp.url), loc)
                    if "accounts.google.com" in next_url:
                        return {
                            "success": False,
                            "status_code": resp.status_code,
                            "message": (
                                "Google Apps Script yêu cầu đăng nhập hoặc URL không đúng dạng /exec. "
                                "Hãy kiểm tra khi Deploy Web App mục 'Who has access' phải chọn 'Anyone (Bất kỳ ai)'!"
                            ),
                        }
                    redir_err = cls._validate_webhook_url(next_url, allow_redirect_host=True)
                    if redir_err:
                        return {
                            "success": False,
                            "status_code": 400,
                            "message": f"Chặn chuyển hướng Webhook tới đích không hợp lệ: {redir_err}",
                        }
                    hops += 1
                    if resp.status_code in (307, 308):
                        resp = await client.post(next_url, json=payload)
                    else:
                        resp = await client.get(next_url)

            body_text = (resp.text or "").strip()
            # Detect Google Sign-In redirect (Apps Script deployed with wrong access level)
            if "accounts.google.com" in str(resp.url) or body_text.startswith("<!DOCTYPE html") or body_text.startswith("<html"):
                return {
                    "success": False,
                    "status_code": resp.status_code,
                    "message": (
                        "Google Apps Script yêu cầu đăng nhập hoặc URL không đúng dạng /exec. "
                        "Hãy kiểm tra khi Deploy Web App mục 'Who has access' phải chọn 'Anyone (Bất kỳ ai)'!"
                    ),
                }

            try:
                data = resp.json()
            except Exception:
                return {
                    "success": False,
                    "status_code": resp.status_code,
                    "message": f"Phản hồi từ Google Apps Script không phải JSON (HTTP {resp.status_code}): {body_text[:180]}",
                }

            if isinstance(data, dict) and data.get("ok") is True:
                return {
                    "success": True,
                    "status_code": resp.status_code,
                    "message": data.get("message") or "Đồng bộ Google Sheet thành công!",
                    "data": data,
                }

            err_msg = (data.get("error") or data.get("message")) if isinstance(data, dict) else str(data)
            return {
                "success": False,
                "status_code": resp.status_code,
                "message": err_msg or f"Google Apps Script báo lỗi (HTTP {resp.status_code}).",
                "data": data if isinstance(data, dict) else {},
            }
        except httpx.TimeoutException:
            return {
                "success": False,
                "message": "Quá thời gian phản hồi từ Google Apps Script (timeout 25s). Vui lòng thử lại.",
            }
        except Exception as exc:
            logger.error("Google Sheets webhook POST failed: %s", exc, exc_info=True)
            return {
                "success": False,
                "message": f"Lỗi kết nối tới Google Sheets: {exc}",
            }

    @classmethod
    async def test_webhook(
        cls,
        webhook_url: str,
        secret_token: str,
        sheet_kind: str = "storage",
    ) -> Dict[str, Any]:
        """Send a lightweight ping action to verify Apps Script deployment & secret token."""
        payload = {
            "secret": (secret_token or "").strip(),
            "action": "ping",
            "expected_kind": sheet_kind,
        }
        return await cls.post_to_webhook(webhook_url, payload, timeout_seconds=15.0)

    @classmethod
    async def sync_shift(
        cls,
        db: AsyncSession,
        shift_type: Optional[ShiftType] = None,
        target_date: Optional[date] = None,
        force: bool = False,
        overwrite_note: bool = False,
        sync_storage: bool = True,
        sync_camera: bool = True,
    ) -> Dict[str, Any]:
        """Sync HDD storage and/or camera outages for the specified shift to Google Sheets."""
        cfg = await SystemSettingsService.get_google_sheets_config(db=db)
        now = datetime.now()
        eff_date = target_date or now.date()
        eff_shift = shift_type or ShiftService.get_current_shift_type(now)[0]
        sheet_tab = format_month_sheet_name(eff_date)

        if not force and not cfg.get("enabled"):
            return {
                "success": False,
                "skipped": True,
                "message": "Tích hợp Google Sheets đang tắt.",
                "sheet_name": sheet_tab,
                "shift_type": eff_shift.value,
                "date": eff_date.isoformat(),
            }

        storage_res: Optional[Dict[str, Any]] = None
        camera_res: Optional[Dict[str, Any]] = None
        attempted = 0
        succeeded = 0

        if sync_storage and cfg.get("storage_enabled") and cfg.get("storage_webhook_url"):
            attempted += 1
            storage_payload = await cls.build_storage_payload(db, eff_shift, eff_date, cfg)
            storage_res = await cls.post_to_webhook(cfg["storage_webhook_url"], storage_payload)
            if storage_res.get("success"):
                succeeded += 1

        if sync_camera and cfg.get("camera_enabled") and cfg.get("camera_webhook_url"):
            attempted += 1
            camera_payload = await cls.build_camera_payload(
                db, eff_shift, eff_date, cfg, overwrite_note=overwrite_note
            )
            camera_res = await cls.post_to_webhook(cfg["camera_webhook_url"], camera_payload)
            if camera_res.get("success"):
                succeeded += 1

        if attempted == 0:
            return {
                "success": False,
                "skipped": True,
                "message": "Chưa cấu hình URL Webhook cho file Google Sheet Ổ cứng hoặc Camera.",
                "sheet_name": sheet_tab,
                "shift_type": eff_shift.value,
                "date": eff_date.isoformat(),
            }

        overall_ok = succeeded == attempted
        parts: List[str] = []
        if storage_res is not None:
            parts.append(f"Ổ cứng: {'OK' if storage_res.get('success') else storage_res.get('message')}")
        if camera_res is not None:
            parts.append(f"Camera: {'OK' if camera_res.get('success') else camera_res.get('message')}")

        buoi, thoi_gian = cls.resolve_shift_labels(eff_shift)
        summary_msg = (
            f"Đã ghi Google Sheet ({sheet_tab} · {eff_date.strftime('%d/%m/%Y')} {buoi} {thoi_gian}): "
            + " | ".join(parts)
        )

        last_sync_record = {
            "synced_at": datetime.now(timezone.utc).isoformat(),
            "date": eff_date.isoformat(),
            "date_str": eff_date.strftime("%d/%m/%Y"),
            "sheet_name": sheet_tab,
            "shift_type": eff_shift.value,
            "shift_label": f"{buoi} ({thoi_gian})",
            "success": overall_ok,
            "storage_ok": storage_res.get("success") if storage_res is not None else None,
            "storage_message": storage_res.get("message") if storage_res is not None else None,
            "camera_ok": camera_res.get("success") if camera_res is not None else None,
            "camera_message": camera_res.get("message") if camera_res is not None else None,
            "message": summary_msg,
        }
        try:
            await SystemSettingsService.update_google_sheets_config(last_sync=last_sync_record, db=db)
        except Exception as exc:
            logger.warning("Could not persist gsheet last_sync metadata: %s", exc)

        return {
            "success": overall_ok,
            "skipped": False,
            "message": summary_msg,
            "sheet_name": sheet_tab,
            "shift_type": eff_shift.value,
            "date": eff_date.isoformat(),
            "storage": storage_res,
            "camera": camera_res,
            "last_sync": last_sync_record,
        }

    @staticmethod
    def generate_storage_apps_script(secret_token: str) -> str:
        """Return ready-to-paste Google Apps Script for File 1: HDD Storage Monthly Log."""
        safe_secret = (secret_token or "").replace("\\", "\\\\").replace("'", "\\'")
        return f"""/**
 * ============================================================================
 * NVR SOC CENTER — GOOGLE APPS SCRIPT CHO FILE 1: DUNG LƯỢNG Ổ CỨNG ĐẦU THU
 * ============================================================================
 * Cách cài đặt (1 lần duy nhất):
 *   1. Mở file Google Sheet theo dõi dung lượng ổ cứng của bạn.
 *   2. Chọn menu: Tiện ích mở rộng (Extensions) -> Apps Script.
 *   3. Xóa mã mặc định, dán toàn bộ đoạn mã này vào rồi nhấn Ctrl + S để lưu.
 *   4. Bấm Triển khai (Deploy) -> Tùy chọn triển khai mới (New deployment):
 *        - Loại (Type): Ứng dụng web (Web app)
 *        - Thực thi dưới dạng (Execute as): Tôi (Me)
 *        - Ai có quyền truy cập (Who has access): Bất kỳ ai (Anyone)
 *      -> Bấm Deploy -> Cấp quyền -> Copy link Web App URL (.../exec) dán vào NVR SOC Center.
 */

const SECRET_TOKEN = '{safe_secret}';
const SHEET_KIND = 'storage';
const HEADER_GREEN = '#93c47d';

function doPost(e) {{
  const lock = LockService.getScriptLock();
  try {{
    lock.waitLock(15000);
    const payload = JSON.parse((e && e.postData && e.postData.contents) || '{{}}');

    if (SECRET_TOKEN && payload.secret !== SECRET_TOKEN) {{
      return _jsonResponse({{ ok: false, error: 'Sai mã bảo mật (Secret Token không khớp).' }});
    }}

    const ss = SpreadsheetApp.getActiveSpreadsheet();

    if (payload.action === 'ping') {{
      return _jsonResponse({{
        ok: true,
        kind: SHEET_KIND,
        spreadsheet_name: ss.getName(),
        sheets: ss.getSheets().map(function(s) {{ return s.getName(); }}).slice(0, 12),
        message: 'Kết nối thành công tới file ổ cứng: ' + ss.getName()
      }});
    }}

    if (payload.action === 'sync_storage') {{
      const res = _handleSyncStorage(ss, payload);
      return _jsonResponse(res);
    }}

    return _jsonResponse({{ ok: false, error: 'Action không được hỗ trợ: ' + payload.action }});
  }} catch (err) {{
    return _jsonResponse({{ ok: false, error: String(err) }});
  }} finally {{
    try {{ lock.releaseLock(); }} catch (_) {{}}
  }}
}}

function _handleSyncStorage(ss, payload) {{
  const year = Number(payload.year);
  const month = Number(payload.month);
  const sheetName = payload.sheet_name || ('T' + month + '.' + year);
  const entries = Array.isArray(payload.entries) ? payload.entries : [];

  const ensured = _ensureMonthlyStorageSheet(ss, sheetName, year, month, entries);
  const sheet = ensured.sheet;
  const tz = ss.getSpreadsheetTimeZone() || 'Asia/Ho_Chi_Minh';

  const rowInfo = _findOrAppendShiftRow(sheet, payload.date_str, payload.shift_type, tz, 4);
  const targetRow = rowInfo.row;

  // Map header columns from Row 3 (fallback Row 2) starting at Column E (col 5)
  const lastCol = Math.max(sheet.getLastColumn(), 5);
  const row2Headers = sheet.getRange(2, 1, 1, lastCol).getDisplayValues()[0];
  const row3Headers = sheet.getRange(3, 1, 1, lastCol).getDisplayValues()[0];

  const colIndexByNorm = {{}};
  for (let c = 4; c < lastCol; c++) {{
    const h = String(row3Headers[c] || row2Headers[c] || '').trim();
    if (!h) continue;
    colIndexByNorm[_normKey(h)] = c + 1;
    colIndexByNorm[_normAscii(h)] = c + 1;
  }}

  const updatedCols = [];
  const unmatchedCols = [];

  for (let i = 0; i < entries.length; i++) {{
    const item = entries[i];
    const colLabel = String(item.column_name || item.nvr_name || '').trim();
    if (!colLabel) continue;

    const colIdx = colIndexByNorm[_normKey(colLabel)] || colIndexByNorm[_normAscii(colLabel)];
    if (!colIdx) {{
      unmatchedCols.push(colLabel);
      continue;
    }}

    const cell = sheet.getRange(targetRow, colIdx);
    cell.setNumberFormat('@');
    cell.setValue(String(item.value || ''));
    cell.setHorizontalAlignment('center');
    cell.setVerticalAlignment('middle');
    cell.setWrap(true);
    updatedCols.push(colLabel);
  }}

  // Chỉ điền Người kiểm tra (Cột D) khi được truyền và ô đang trống
  if (payload.inspector) {{
    const inspCell = sheet.getRange(targetRow, 4);
    if (payload.overwrite_inspector || !String(inspCell.getDisplayValue() || '').trim()) {{
      inspCell.setValue(String(payload.inspector));
    }}
  }}

  return {{
    ok: true,
    sheet_name: sheetName,
    created_new_sheet: ensured.created,
    row: targetRow,
    updated_count: updatedCols.length,
    updated_columns: updatedCols,
    unmatched_columns: unmatchedCols,
    message:
      (ensured.created ? 'Đã tự tạo tab mới ' + sheetName + ' · ' : '') +
      'Cập nhật ' + updatedCols.length + ' đầu thu tại dòng ' + targetRow +
      (unmatchedCols.length ? ' (chưa khớp cột: ' + unmatchedCols.join(', ') + ')' : '')
  }};
}}

function _ensureMonthlyStorageSheet(ss, sheetName, year, month, entries) {{
  let sheet = ss.getSheetByName(sheetName);
  if (sheet) {{
    return {{ sheet: sheet, created: false }};
  }}

  // Tìm tab tháng gần nhất (T12.2026, T11.2026...) để nhân bản giữ nguyên màu, độ rộng & tiêu đề cột đầu thu
  const allSheets = ss.getSheets();
  let templateSheet = null;
  let insertPos = 1;
  for (let i = 0; i < allSheets.length; i++) {{
    if (/^T\\d{{1,2}}\\.\\d{{4}}$/i.test(allSheets[i].getName().trim())) {{
      templateSheet = allSheets[i];
      insertPos = i + 1; // Đặt tab tháng mới ngay bên trái tab tháng trước (giữ 'Thay ổ cứng' bên trái cùng)
      break;
    }}
  }}

  let totalCols = Math.max(4 + entries.length, 11);
  if (templateSheet) {{
    sheet = templateSheet.copyTo(ss);
    sheet.setName(sheetName);
    ss.setActiveSheet(sheet);
    ss.moveActiveSheet(insertPos);
    totalCols = Math.max(sheet.getLastColumn(), 5);

    const maxRows = sheet.getMaxRows();
    if (maxRows >= 4) {{
      const clearRange = sheet.getRange(4, 1, maxRows - 3, totalCols);
      clearRange.breakApart();
      clearRange.clearContent();
      clearRange.setBackground(null);
      clearRange.setBorder(false, false, false, false, false, false);
    }}
  }} else {{
    sheet = ss.insertSheet(sheetName, 0);
    const colNames = entries.length
      ? entries.map(function(e) {{ return e.column_name || e.nvr_name; }})
      : ['Bảo Lâm', 'Bảo Lâm 2', 'Kho', 'Bến xe tải 1', 'Bến xe tải', 'Xe nâng', 'B6'];
    totalCols = 4 + colNames.length;

    sheet.getRange(1, 1, 1, totalCols).merge().setBackground(HEADER_GREEN);
    sheet.getRange(2, 1, 2, 1).merge().setValue('NGÀY THÁNG');
    sheet.getRange(2, 2, 2, 1).merge().setValue('BUỔI');
    sheet.getRange(2, 3, 2, 1).merge().setValue('THỜI GIAN');
    sheet.getRange(2, 4, 2, 1).merge().setValue('NGƯỜI KIỂM TRA');
    sheet.getRange(2, 5, 1, colNames.length).merge().setValue('ĐẦU THU');
    for (let i = 0; i < colNames.length; i++) {{
      sheet.getRange(3, 5 + i).setValue(colNames[i]);
    }}

    const hdr = sheet.getRange(2, 1, 2, totalCols);
    hdr.setBackground(HEADER_GREEN)
      .setFontWeight('bold')
      .setHorizontalAlignment('center')
      .setVerticalAlignment('middle')
      .setWrap(true)
      .setBorder(true, true, true, true, true, true, '#000000', SpreadsheetApp.BorderStyle.SOLID);
    sheet.setFrozenRows(3);
  }}

  _populateMonthCalendarRows(sheet, year, month, 4, totalCols);
  return {{ sheet: sheet, created: true }};
}}

function _populateMonthCalendarRows(sheet, year, month, startRow, totalCols) {{
  const daysInMonth = new Date(year, month, 0).getDate();
  const totalRows = daysInMonth * 2;
  const neededLastRow = startRow + totalRows - 1;
  if (sheet.getMaxRows() < neededLastRow) {{
    sheet.insertRowsAfter(sheet.getMaxRows(), neededLastRow - sheet.getMaxRows());
  }}

  const values = [];
  for (let d = 1; d <= daysInMonth; d++) {{
    const dateStr = _pad2(d) + '/' + _pad2(month) + '/' + year;
    values.push([dateStr, 'Sáng', '7h']);
    values.push(['', 'Chiều', '14h']);
  }}

  const abcRange = sheet.getRange(startRow, 1, totalRows, 3);
  sheet.getRange(startRow, 1, totalRows, 1).setNumberFormat('@');
  abcRange.setValues(values);

  for (let d = 0; d < daysInMonth; d++) {{
    const r = startRow + d * 2;
    sheet.getRange(r, 1, 2, 1).merge();
  }}

  const bodyRange = sheet.getRange(startRow, 1, totalRows, totalCols);
  bodyRange
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle')
    .setWrap(true)
    .setBorder(true, true, true, true, true, true, '#000000', SpreadsheetApp.BorderStyle.SOLID);
}}

function _findOrAppendShiftRow(sheet, dateStr, shiftType, tz, startRow) {{
  const lastRow = Math.max(sheet.getLastRow(), startRow);
  const colA = sheet.getRange(startRow, 1, lastRow - startRow + 1, 1).getValues();
  const colADisp = sheet.getRange(startRow, 1, lastRow - startRow + 1, 1).getDisplayValues();
  const colBDisp = sheet.getRange(startRow, 2, lastRow - startRow + 1, 1).getDisplayValues();
  const colCDisp = sheet.getRange(startRow, 3, lastRow - startRow + 1, 1).getDisplayValues();

  const isMorning = String(shiftType || '').toUpperCase() === 'MORNING';

  for (let i = 0; i < colA.length; i++) {{
    const normalized = _formatCellDate(colA[i][0], colADisp[i][0], tz);
    if (normalized === dateStr) {{
      const baseRow = startRow + i;
      for (let offset = 0; offset <= 1; offset++) {{
        const idx = i + offset;
        if (idx >= colBDisp.length) break;
        const bTxt = _normAscii(colBDisp[idx][0]);
        const cTxt = _normAscii(colCDisp[idx][0]);
        if (isMorning && (bTxt.indexOf('sang') >= 0 || cTxt.indexOf('7') >= 0)) {{
          return {{ row: baseRow + offset, appended: false }};
        }}
        if (!isMorning && (bTxt.indexOf('chieu') >= 0 || cTxt.indexOf('14') >= 0)) {{
          return {{ row: baseRow + offset, appended: false }};
        }}
      }}
      return {{ row: isMorning ? baseRow : baseRow + 1, appended: false }};
    }}
  }}

  // Không tìm thấy ngày -> tự chèn cặp dòng Sáng/Chiều ở cuối bảng
  const appendRow = sheet.getLastRow() + 1;
  const totalCols = Math.max(sheet.getLastColumn(), 5);
  sheet.getRange(appendRow, 1, 2, 1).setNumberFormat('@');
  sheet.getRange(appendRow, 1, 2, 3).setValues([
    [dateStr, 'Sáng', '7h'],
    ['', 'Chiều', '14h']
  ]);
  sheet.getRange(appendRow, 1, 2, 1).merge();
  sheet.getRange(appendRow, 1, 2, totalCols)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle')
    .setWrap(true)
    .setBorder(true, true, true, true, true, true, '#000000', SpreadsheetApp.BorderStyle.SOLID);

  return {{ row: isMorning ? appendRow : appendRow + 1, appended: true }};
}}

function _formatCellDate(rawVal, dispVal, tz) {{
  if (rawVal instanceof Date && !isNaN(rawVal.getTime())) {{
    return Utilities.formatDate(rawVal, tz, 'dd/MM/yyyy');
  }}
  const s = String(dispVal || rawVal || '').trim();
  const m = s.match(/^(\\d{{1,2}})[\\/\\-.](\\d{{1,2}})[\\/\\-.](\\d{{2,4}})$/);
  if (m) {{
    const yr = m[3].length === 2 ? ('20' + m[3]) : m[3];
    return _pad2(Number(m[1])) + '/' + _pad2(Number(m[2])) + '/' + yr;
  }}
  return s;
}}

function _pad2(n) {{
  return n < 10 ? ('0' + n) : String(n);
}}

function _normKey(s) {{
  return String(s || '').toLowerCase().replace(/\\s+/g, ' ').trim();
}}

function _normAscii(s) {{
  return _normKey(s)
    .normalize('NFD')
    .replace(/[\\u0300-\\u036f]/g, '')
    .replace(/đ/g, 'd');
}}

function _jsonResponse(obj) {{
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}}
"""

    @staticmethod
    def generate_camera_apps_script(secret_token: str) -> str:
        """Return ready-to-paste Google Apps Script for File 2: Daily Camera Outage Log."""
        safe_secret = (secret_token or "").replace("\\", "\\\\").replace("'", "\\'")
        return f"""/**
 * ============================================================================
 * NVR SOC CENTER — GOOGLE APPS SCRIPT CHO FILE 2: THEO DÕI TÌNH TRẠNG CAMERA
 * ============================================================================
 * Cách cài đặt (1 lần duy nhất):
 *   1. Mở file Google Sheet "BẢNG THEO DÕI TÌNH TRẠNG CAMERA HÀNG NGÀY".
 *   2. Chọn menu: Tiện ích mở rộng (Extensions) -> Apps Script.
 *   3. Xóa mã mặc định, dán toàn bộ đoạn mã này vào rồi nhấn Ctrl + S để lưu.
 *   4. Bấm Triển khai (Deploy) -> Tùy chọn triển khai mới (New deployment):
 *        - Loại (Type): Ứng dụng web (Web app)
 *        - Thực thi dưới dạng (Execute as): Tôi (Me)
 *        - Ai có quyền truy cập (Who has access): Bất kỳ ai (Anyone)
 *      -> Bấm Deploy -> Cấp quyền -> Copy link Web App URL (.../exec) dán vào NVR SOC Center.
 */

const SECRET_TOKEN = '{safe_secret}';
const SHEET_KIND = 'camera';
const HEADER_GREEN = '#93c47d';

function doPost(e) {{
  const lock = LockService.getScriptLock();
  try {{
    lock.waitLock(15000);
    const payload = JSON.parse((e && e.postData && e.postData.contents) || '{{}}');

    if (SECRET_TOKEN && payload.secret !== SECRET_TOKEN) {{
      return _jsonResponse({{ ok: false, error: 'Sai mã bảo mật (Secret Token không khớp).' }});
    }}

    const ss = SpreadsheetApp.getActiveSpreadsheet();

    if (payload.action === 'ping') {{
      return _jsonResponse({{
        ok: true,
        kind: SHEET_KIND,
        spreadsheet_name: ss.getName(),
        sheets: ss.getSheets().map(function(s) {{ return s.getName(); }}).slice(0, 12),
        message: 'Kết nối thành công tới file camera: ' + ss.getName()
      }});
    }}

    if (payload.action === 'sync_camera') {{
      const res = _handleSyncCamera(ss, payload);
      return _jsonResponse(res);
    }}

    return _jsonResponse({{ ok: false, error: 'Action không được hỗ trợ: ' + payload.action }});
  }} catch (err) {{
    return _jsonResponse({{ ok: false, error: String(err) }});
  }} finally {{
    try {{ lock.releaseLock(); }} catch (_) {{}}
  }}
}}

function _handleSyncCamera(ss, payload) {{
  const year = Number(payload.year);
  const month = Number(payload.month);
  const sheetName = payload.sheet_name || ('T' + month + '.' + year);

  const ensured = _ensureMonthlyCameraSheet(ss, sheetName, year, month);
  const sheet = ensured.sheet;
  const tz = ss.getSpreadsheetTimeZone() || 'Asia/Ho_Chi_Minh';

  const rowInfo = _findOrAppendShiftRow(sheet, payload.date_str, payload.shift_type, tz, 3);
  const targetRow = rowInfo.row;

  // Cột D (4): NGƯỜI KIỂM TRA — để trống nếu chưa có, không ghi đè tên trực ban đã nhập
  if (payload.inspector) {{
    const inspCell = sheet.getRange(targetRow, 4);
    if (payload.overwrite_inspector || !String(inspCell.getDisplayValue() || '').trim()) {{
      inspCell.setValue(String(payload.inspector));
    }}
  }}

  // Cột E (5): CAMERA MẤT (số nguyên)
  const lostCell = sheet.getRange(targetRow, 5);
  const lostCount = Number(payload.offline_cameras || 0);
  lostCell.setNumberFormat('0');
  lostCell.setValue(lostCount);
  lostCell.setHorizontalAlignment('center');
  lostCell.setVerticalAlignment('middle');

  // Cột F (6): GHI CHÚ — chỉ ghi khi ô đang trống hoặc có cờ overwrite_note (tránh đè ghi chú tay như '(đã lên)')
  const noteCell = sheet.getRange(targetRow, 6);
  const existingNote = String(noteCell.getDisplayValue() || '').trim();
  const newNote = String(payload.note || '').trim();
  if (payload.overwrite_note || !existingNote) {{
    noteCell.setValue(newNote);
    noteCell.setHorizontalAlignment('left');
    noteCell.setVerticalAlignment('middle');
    noteCell.setWrap(true);
  }}

  return {{
    ok: true,
    sheet_name: sheetName,
    created_new_sheet: ensured.created,
    row: targetRow,
    offline_cameras: lostCount,
    message:
      (ensured.created ? 'Đã tự tạo tab mới ' + sheetName + ' · ' : '') +
      'Ghi nhận ' + lostCount + ' camera mất tại dòng ' + targetRow
  }};
}}

function _ensureMonthlyCameraSheet(ss, sheetName, year, month) {{
  let sheet = ss.getSheetByName(sheetName);
  if (sheet) {{
    return {{ sheet: sheet, created: false }};
  }}

  const allSheets = ss.getSheets();
  let templateSheet = null;
  let insertPos = 1;
  for (let i = 0; i < allSheets.length; i++) {{
    if (/^T\\d{{1,2}}\\.\\d{{4}}$/i.test(allSheets[i].getName().trim())) {{
      templateSheet = allSheets[i];
      insertPos = i + 1;
      break;
    }}
  }}

  const totalCols = 6;
  if (templateSheet) {{
    sheet = templateSheet.copyTo(ss);
    sheet.setName(sheetName);
    ss.setActiveSheet(sheet);
    ss.moveActiveSheet(insertPos);

    const maxRows = sheet.getMaxRows();
    if (maxRows >= 3) {{
      const clearRange = sheet.getRange(3, 1, maxRows - 2, totalCols);
      clearRange.breakApart();
      clearRange.clearContent();
      clearRange.setBackground(null);
      clearRange.setBorder(false, false, false, false, false, false);
    }}
  }} else {{
    sheet = ss.insertSheet(sheetName, 0);
    sheet.getRange(1, 1, 1, totalCols)
      .merge()
      .setValue('BẢNG THEO DÕI TÌNH TRẠNG CAMERA HÀNG NGÀY')
      .setBackground(HEADER_GREEN)
      .setFontWeight('bold')
      .setHorizontalAlignment('center')
      .setVerticalAlignment('middle');

    sheet.getRange(2, 1, 1, totalCols)
      .setValues([['NGÀY THÁNG', 'BUỔI', 'THỜI GIAN', 'NGƯỜI KIỂM TRA', 'CAMERA MẤT', 'GHI CHÚ']])
      .setBackground(HEADER_GREEN)
      .setFontWeight('bold')
      .setHorizontalAlignment('center')
      .setVerticalAlignment('middle')
      .setBorder(true, true, true, true, true, true, '#000000', SpreadsheetApp.BorderStyle.SOLID);

    sheet.setColumnWidth(1, 115);
    sheet.setColumnWidth(2, 85);
    sheet.setColumnWidth(3, 95);
    sheet.setColumnWidth(4, 155);
    sheet.setColumnWidth(5, 115);
    sheet.setColumnWidth(6, 460);
    sheet.setFrozenRows(2);
  }}

  _populateCameraCalendarRows(sheet, year, month, 3, totalCols);
  return {{ sheet: sheet, created: true }};
}}

function _populateCameraCalendarRows(sheet, year, month, startRow, totalCols) {{
  const daysInMonth = new Date(year, month, 0).getDate();
  const totalRows = daysInMonth * 2;
  const neededLastRow = startRow + totalRows - 1;
  if (sheet.getMaxRows() < neededLastRow) {{
    sheet.insertRowsAfter(sheet.getMaxRows(), neededLastRow - sheet.getMaxRows());
  }}

  const values = [];
  for (let d = 1; d <= daysInMonth; d++) {{
    const dateStr = _pad2(d) + '/' + _pad2(month) + '/' + year;
    values.push([dateStr, 'Sáng', '7h']);
    values.push(['', 'Chiều', '14h']);
  }}

  sheet.getRange(startRow, 1, totalRows, 1).setNumberFormat('@');
  sheet.getRange(startRow, 1, totalRows, 3).setValues(values);

  for (let d = 0; d < daysInMonth; d++) {{
    const r = startRow + d * 2;
    sheet.getRange(r, 1, 2, 1).merge();
  }}

  const bodyRange = sheet.getRange(startRow, 1, totalRows, totalCols);
  bodyRange
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle')
    .setWrap(true)
    .setBorder(true, true, true, true, true, true, '#000000', SpreadsheetApp.BorderStyle.SOLID);

  // Cột F (GHI CHÚ) căn trái cho dễ đọc nhiều dòng
  sheet.getRange(startRow, 6, totalRows, 1).setHorizontalAlignment('left');
}}

function _findOrAppendShiftRow(sheet, dateStr, shiftType, tz, startRow) {{
  const lastRow = Math.max(sheet.getLastRow(), startRow);
  const colA = sheet.getRange(startRow, 1, lastRow - startRow + 1, 1).getValues();
  const colADisp = sheet.getRange(startRow, 1, lastRow - startRow + 1, 1).getDisplayValues();
  const colBDisp = sheet.getRange(startRow, 2, lastRow - startRow + 1, 1).getDisplayValues();
  const colCDisp = sheet.getRange(startRow, 3, lastRow - startRow + 1, 1).getDisplayValues();

  const isMorning = String(shiftType || '').toUpperCase() === 'MORNING';

  for (let i = 0; i < colA.length; i++) {{
    const normalized = _formatCellDate(colA[i][0], colADisp[i][0], tz);
    if (normalized === dateStr) {{
      const baseRow = startRow + i;
      for (let offset = 0; offset <= 1; offset++) {{
        const idx = i + offset;
        if (idx >= colBDisp.length) break;
        const bTxt = _normAscii(colBDisp[idx][0]);
        const cTxt = _normAscii(colCDisp[idx][0]);
        if (isMorning && (bTxt.indexOf('sang') >= 0 || cTxt.indexOf('7') >= 0)) {{
          return {{ row: baseRow + offset, appended: false }};
        }}
        if (!isMorning && (bTxt.indexOf('chieu') >= 0 || cTxt.indexOf('14') >= 0)) {{
          return {{ row: baseRow + offset, appended: false }};
        }}
      }}
      return {{ row: isMorning ? baseRow : baseRow + 1, appended: false }};
    }}
  }}

  const appendRow = sheet.getLastRow() + 1;
  sheet.getRange(appendRow, 1, 2, 1).setNumberFormat('@');
  sheet.getRange(appendRow, 1, 2, 3).setValues([
    [dateStr, 'Sáng', '7h'],
    ['', 'Chiều', '14h']
  ]);
  sheet.getRange(appendRow, 1, 2, 1).merge();
  sheet.getRange(appendRow, 1, 2, 6)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle')
    .setWrap(true)
    .setBorder(true, true, true, true, true, true, '#000000', SpreadsheetApp.BorderStyle.SOLID);
  sheet.getRange(appendRow, 6, 2, 1).setHorizontalAlignment('left');

  return {{ row: isMorning ? appendRow : appendRow + 1, appended: true }};
}}

function _formatCellDate(rawVal, dispVal, tz) {{
  if (rawVal instanceof Date && !isNaN(rawVal.getTime())) {{
    return Utilities.formatDate(rawVal, tz, 'dd/MM/yyyy');
  }}
  const s = String(dispVal || rawVal || '').trim();
  const m = s.match(/^(\\d{{1,2}})[\\/\\-.](\\d{{1,2}})[\\/\\-.](\\d{{2,4}})$/);
  if (m) {{
    const yr = m[3].length === 2 ? ('20' + m[3]) : m[3];
    return _pad2(Number(m[1])) + '/' + _pad2(Number(m[2])) + '/' + yr;
  }}
  return s;
}}

function _pad2(n) {{
  return n < 10 ? ('0' + n) : String(n);
}}

function _normKey(s) {{
  return String(s || '').toLowerCase().replace(/\\s+/g, ' ').trim();
}}

function _normAscii(s) {{
  return _normKey(s)
    .normalize('NFD')
    .replace(/[\\u0300-\\u036f]/g, '')
    .replace(/đ/g, 'd');
}}

function _jsonResponse(obj) {{
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}}
"""
