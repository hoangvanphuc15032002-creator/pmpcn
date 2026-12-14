"""Parsers and template builders for importing real NVR shift capacity logs."""

import csv
import io
import re
import unicodedata
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from src.models.shift_inspection import ShiftType

DATE_HEADER_TOKENS = ("ngay thang", "ngay", "date")
SHIFT_HEADER_TOKENS = ("buoi", "ca truc", "ca", "shift")
TIME_HEADER_TOKENS = ("thoi gian", "gio", "time")
INSPECTOR_HEADER_TOKENS = ("nguoi kiem tra", "nguoi truc", "nhan vien", "inspector")
GROUP_HEADER_TOKENS = ("dau thu", "dau ghi", "nvr", "thiet bi")


def strip_accents_lower(text: Any) -> str:
    """Normalize Vietnamese text into lowercase ASCII without accents."""
    if text is None:
        return ""
    s = str(text).strip().replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _initials(norm_text: str) -> str:
    words = [w for w in re.split(r"[^a-z0-9]+", norm_text) if w]
    return "".join(w if w.isdigit() else w[0] for w in words)


def parse_vn_float(token: str) -> Optional[float]:
    """Parse localized number tokens such as '7184', '7184.5', '7184,5', or '11,159'."""
    cleaned = re.sub(r"[^\d.,-]", "", (token or "").strip())
    if not cleaned or cleaned in ("-", ".", ","):
        return None

    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        # Treat exact 3-digit grouping (e.g. '11,159') as thousands separator, else decimal
        if len(parts) > 1 and all(len(p) == 3 for p in parts[1:]) and len(parts[0]) <= 3:
            cleaned = "".join(parts)
        else:
            cleaned = cleaned.replace(",", ".")
    elif cleaned.count(".") > 1:
        cleaned = cleaned.replace(".", "")

    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_capacity_cell(
    raw_value: Any,
    fallback_total_gb: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Parse single or multi-disk '<free>/<total>' strings or plain free-GB values.

    Examples supported:
    - '7184/11159' -> free=7184.0, total=11159.0
    - '0/5572\\n1597/5572' -> free=1597.0, total=11144.0
    - '5532/7360\\n7358/7360' -> free=12890.0, total=14720.0
    - '7184.5' -> free=7184.5, total=fallback_total_gb
    """
    if raw_value is None:
        return None

    if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
        free_gb = float(raw_value)
        if free_gb < 0:
            return None
        total_gb = float(fallback_total_gb) if fallback_total_gb and fallback_total_gb > 0 else None
        return {"free_gb": round(free_gb, 2), "total_gb": round(total_gb, 2) if total_gb else None, "raw": str(raw_value)}

    text = str(raw_value).strip()
    if not text or strip_accents_lower(text) in ("-", "--", "n/a", "na", "null", "none", "trong"):
        return None

    multiplier = 1024.0 if re.search(r"\btb\b", text, re.IGNORECASE) else 1.0
    pair_pattern = re.compile(r"(\d[\d.,]*)\s*/\s*(\d[\d.,]*)")
    pairs = pair_pattern.findall(text)

    if pairs:
        total_free = 0.0
        total_cap = 0.0
        valid_pairs = 0
        for f_tok, t_tok in pairs:
            f_val = parse_vn_float(f_tok)
            t_val = parse_vn_float(t_tok)
            if f_val is None or t_val is None or f_val < 0 or t_val <= 0:
                continue
            total_free += f_val * multiplier
            total_cap += t_val * multiplier
            valid_pairs += 1
        if valid_pairs == 0:
            return None
        return {
            "free_gb": round(total_free, 2),
            "total_gb": round(total_cap, 2),
            "raw": text,
        }

    # Single number fallback (e.g. '7184' or '7184 GB')
    num_match = re.search(r"(\d[\d.,]*)", text)
    if not num_match:
        return None
    free_val = parse_vn_float(num_match.group(1))
    if free_val is None or free_val < 0:
        return None
    free_gb = round(free_val * multiplier, 2)
    total_gb = round(float(fallback_total_gb), 2) if fallback_total_gb and fallback_total_gb > 0 else None
    return {"free_gb": free_gb, "total_gb": total_gb, "raw": text}


def parse_inspection_date(raw_value: Any, default_year: Optional[int] = None) -> Optional[date]:
    """Parse Excel date objects, serial numbers, or DD/MM/YYYY / YYYY-MM-DD strings."""
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        return raw_value.date()
    if isinstance(raw_value, date):
        return raw_value
    if isinstance(raw_value, (int, float)) and 30000 <= raw_value <= 70000:
        return (datetime(1899, 12, 30) + timedelta(days=int(raw_value))).date()

    text = str(raw_value).strip()
    if not text:
        return None
    text = text.split()[0] if " " in text and ("/" in text.split()[0] or "-" in text.split()[0]) else text

    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%Y/%m/%d", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    short_match = re.match(r"^(\d{1,2})[/-](\d{1,2})$", text)
    if short_match:
        day_val, month_val = int(short_match.group(1)), int(short_match.group(2))
        yr = default_year or datetime.now().year
        try:
            return date(yr, month_val, day_val)
        except ValueError:
            return None

    return None


def parse_shift_type(buoi_value: Any = None, time_value: Any = None) -> Optional[ShiftType]:
    """Detect MORNING vs AFTERNOON from Vietnamese/English shift label or hour text."""
    combined = f"{strip_accents_lower(buoi_value)} {strip_accents_lower(time_value)}".strip()
    if not combined:
        return None

    if any(tok in combined for tok in ("sang", "morning", "ca 1", "07h", "7h", "07:00", "7:00")):
        return ShiftType.MORNING
    if any(tok in combined for tok in ("chieu", "toi", "afternoon", "evening", "ca 2", "14h", "14:00")):
        return ShiftType.AFTERNOON

    hour_match = re.search(r"\b(\d{1,2})(?::\d{2}|h)?\b", combined)
    if hour_match:
        hr = int(hour_match.group(1))
        if 4 <= hr < 13:
            return ShiftType.MORNING
        if 13 <= hr <= 23 or hr < 4:
            return ShiftType.AFTERNOON
    return None


def _nvr_total_gb(nvr: Any) -> Optional[float]:
    if isinstance(nvr, dict):
        if nvr.get("total_gb"):
            return float(nvr["total_gb"])
        hdd_status = nvr.get("hdd_status")
    else:
        hdd_status = getattr(nvr, "hdd_status", None)

    if isinstance(hdd_status, list):
        tot = sum(int(d.get("total_bytes") or 0) for d in hdd_status if isinstance(d, dict))
        if tot > 0:
            return round(tot / (1024 ** 3), 2)
    return None


def _nvr_field(nvr: Any, field: str) -> Any:
    return nvr.get(field) if isinstance(nvr, dict) else getattr(nvr, field, None)


def match_nvr_header(
    header: str,
    nvrs: Sequence[Any],
    already_used_ids: Optional[set] = None,
) -> Tuple[Optional[int], str]:
    """Match a spreadsheet column header to a known NVR using exact, initialism, or alias checks."""
    norm_h = strip_accents_lower(header)
    if not norm_h:
        return None, "unmatched"

    used = already_used_ids or set()
    compact_h = re.sub(r"[^a-z0-9]", "", norm_h)

    # Pass 1: Exact normalized match
    for nvr in nvrs:
        nid = _nvr_field(nvr, "id")
        if nid in used:
            continue
        norm_n = strip_accents_lower(_nvr_field(nvr, "name") or "")
        compact_n = re.sub(r"[^a-z0-9]", "", norm_n)
        if norm_h == norm_n or compact_h == compact_n:
            return nid, "exact"

    # Pass 2: Generic Vietnamese acronym matching (e.g. 'Bao Lam 2' -> 'BL2', 'Ben xe tai' -> 'BXT')
    h_init = _initials(norm_h)
    for nvr in nvrs:
        nid = _nvr_field(nvr, "id")
        if nid in used:
            continue
        norm_n = strip_accents_lower(_nvr_field(nvr, "name") or "")
        compact_n = re.sub(r"[^a-z0-9]", "", norm_n)
        n_init = _initials(norm_n)

        if (h_init and h_init == compact_n) or (n_init and n_init == compact_h):
            return nid, "alias"

    return None, "unmatched"


def _extract_xlsx_rows(ws: Any) -> List[List[Any]]:
    """Read openpyxl worksheet into 2D grid resolving merged cells to their top-left values."""
    merged_values: Dict[Tuple[int, int], Any] = {}
    for m_range in ws.merged_cells.ranges:
        top_val = ws.cell(m_range.min_row, m_range.min_col).value
        for r in range(m_range.min_row, m_range.max_row + 1):
            for c in range(m_range.min_col, m_range.max_col + 1):
                merged_values[(r, c)] = top_val

    grid: List[List[Any]] = []
    max_col = ws.max_column or 0
    max_row = ws.max_row or 0
    for r in range(1, max_row + 1):
        row_vals = []
        for c in range(1, max_col + 1):
            val = merged_values[(r, c)] if (r, c) in merged_values else ws.cell(r, c).value
            row_vals.append(val)
        if any(v is not None and str(v).strip() != "" for v in row_vals):
            grid.append(row_vals)
    return grid


def _read_csv_rows(file_bytes: bytes) -> List[List[Any]]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1258", "latin1"):
        try:
            text = file_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = file_bytes.decode("utf-8", errors="replace")

    sample = text[:4096]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        if sample.count(";") > sample.count(","):
            delimiter = ";"
        elif sample.count("\t") > sample.count(","):
            delimiter = "\t"

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [row for row in reader if any(str(c).strip() != "" for c in row)]


def _classify_meta_col(header_text: str) -> Optional[str]:
    norm = strip_accents_lower(header_text)
    if not norm:
        return None
    if any(tok in norm for tok in DATE_HEADER_TOKENS):
        return "date"
    if any(norm == tok or tok in norm for tok in SHIFT_HEADER_TOKENS):
        return "shift"
    if any(tok in norm for tok in TIME_HEADER_TOKENS):
        return "time"
    if any(tok in norm for tok in INSPECTOR_HEADER_TOKENS):
        return "inspector"
    return None


def _detect_header_and_data_start(grid: List[List[Any]]) -> Tuple[int, int, Dict[str, int], List[Tuple[int, str]]]:
    """Identify header row(s), metadata columns, and per-NVR data columns."""
    scan_limit = min(10, len(grid))
    best_idx = 0
    best_score = -1

    for idx in range(scan_limit):
        row = grid[idx]
        roles = [_classify_meta_col(str(c or "")) for c in row]
        score = sum(1 for r in roles if r is not None)
        if "date" in roles:
            score += 2
        if score > best_score:
            best_score = score
            best_idx = idx

    # Check if next row holds subheaders under a grouped title like 'ĐẦU THU'
    data_start = best_idx + 1
    header_row = grid[best_idx]
    next_row = grid[best_idx + 1] if best_idx + 1 < len(grid) else None

    date_col_idx: Optional[int] = None
    for idx, val in enumerate(header_row):
        if _classify_meta_col(str(val or "")) == "date":
            date_col_idx = idx
            break

    has_subheader = False
    if next_row is not None:
        date_val_in_next = next_row[date_col_idx] if date_col_idx is not None and date_col_idx < len(next_row) else None
        if parse_inspection_date(date_val_in_next) is None:
            non_empty_next = [strip_accents_lower(c) for c in next_row if c is not None and str(c).strip()]
            first_non_empty = [strip_accents_lower(c) for c in header_row if c is not None and str(c).strip()]
            if non_empty_next and non_empty_next != first_non_empty:
                has_subheader = True
                data_start = best_idx + 2

    max_cols = max(len(header_row), len(next_row) if next_row else 0)
    meta_cols: Dict[str, int] = {}
    nvr_cols: List[Tuple[int, str]] = []

    for c in range(max_cols):
        top_val = str(header_row[c]).strip() if c < len(header_row) and header_row[c] is not None else ""
        sub_val = str(next_row[c]).strip() if (has_subheader and next_row and c < len(next_row) and next_row[c] is not None) else ""
        label = sub_val if (sub_val and sub_val != top_val) else top_val

        role = _classify_meta_col(top_val) or _classify_meta_col(sub_val)
        if role and role not in meta_cols:
            meta_cols[role] = c
            continue

        norm_label = strip_accents_lower(label)
        if not norm_label or norm_label in GROUP_HEADER_TOKENS:
            continue
        nvr_cols.append((c, label))

    return best_idx, data_start, meta_cols, nvr_cols


def parse_log_sheet_file(
    file_bytes: bytes,
    filename: str,
    nvrs: Sequence[Any],
    sheet_name: Optional[str] = None,
    default_year: Optional[int] = None,
) -> Dict[str, Any]:
    """Parse an uploaded .xlsx or .csv operational log sheet into structured rows + column suggestions."""
    lower_name = (filename or "").lower()
    sheet_names: List[str] = []
    active_sheet = ""

    if lower_name.endswith((".xlsx", ".xlsm")):
        wb = load_workbook(filename=io.BytesIO(file_bytes), data_only=True)
        sheet_names = list(wb.sheetnames)
        if not sheet_names:
            raise ValueError("File Excel không có trang tính (sheet) nào.")
        active_sheet = sheet_name if sheet_name in sheet_names else sheet_names[0]
        grid = _extract_xlsx_rows(wb[active_sheet])
    elif lower_name.endswith((".csv", ".txt", ".tsv")):
        grid = _read_csv_rows(file_bytes)
        sheet_names = ["CSV"]
        active_sheet = "CSV"
    else:
        raise ValueError("Định dạng file không hỗ trợ. Vui lòng chọn file .xlsx hoặc .csv.")

    if not grid:
        raise ValueError("File tải lên không có dữ liệu.")

    _, data_start, meta_cols, nvr_cols = _detect_header_and_data_start(grid)
    if "date" not in meta_cols:
        raise ValueError("Không tìm thấy cột 'NGÀY THÁNG' (hoặc 'Ngày' / 'Date') trong file.")
    if "shift" not in meta_cols and "time" not in meta_cols:
        raise ValueError("Không tìm thấy cột 'BUỔI' / 'Ca' hoặc 'THỜI GIAN' trong file.")
    if not nvr_cols:
        raise ValueError("Không tìm thấy cột dữ liệu dung lượng của đầu ghi nào trong file.")

    # Auto-suggest NVR mappings cleanly without double-assigning one NVR ID
    nvr_by_id = {_nvr_field(n, "id"): n for n in nvrs}
    used_ids: set = set()
    # Match exact names first, then aliases so specific names like 'Bảo Lâm 2' don't lose to prefix aliases
    exact_suggestions: Dict[int, Tuple[Optional[int], str]] = {}
    for col_idx, col_name in nvr_cols:
        nid, conf = match_nvr_header(col_name, nvrs, used_ids)
        if conf == "exact" and nid is not None:
            exact_suggestions[col_idx] = (nid, conf)
            used_ids.add(nid)

    col_suggestions: Dict[int, Tuple[Optional[int], str]] = {}
    for col_idx, col_name in nvr_cols:
        if col_idx in exact_suggestions:
            col_suggestions[col_idx] = exact_suggestions[col_idx]
        else:
            nid, conf = match_nvr_header(col_name, nvrs, used_ids)
            col_suggestions[col_idx] = (nid, conf)
            if nid is not None:
                used_ids.add(nid)

    parsed_rows: List[Dict[str, Any]] = []
    warnings: List[str] = []
    col_stats: Dict[int, Dict[str, Any]] = {
        col_idx: {"non_empty": 0, "samples": []} for col_idx, _ in nvr_cols
    }
    last_date: Optional[date] = None

    for row_idx in range(data_start, len(grid)):
        row = grid[row_idx]
        raw_date = row[meta_cols["date"]] if meta_cols["date"] < len(row) else None
        parsed_date = parse_inspection_date(raw_date, default_year=default_year)

        buoi_val = row[meta_cols["shift"]] if "shift" in meta_cols and meta_cols["shift"] < len(row) else None
        time_val = row[meta_cols["time"]] if "time" in meta_cols and meta_cols["time"] < len(row) else None
        shift_type = parse_shift_type(buoi_val, time_val)

        if parsed_date is not None:
            last_date = parsed_date
        elif shift_type is not None and last_date is not None and (raw_date is None or str(raw_date).strip() == ""):
            parsed_date = last_date

        if parsed_date is None or shift_type is None:
            if any(c < len(row) and row[c] is not None and str(row[c]).strip() for c, _ in nvr_cols):
                warnings.append(f"Dòng {row_idx + 1}: không đọc được Ngày hoặc Ca trực ({raw_date} / {buoi_val}).")
            continue

        inspector_val = (
            str(row[meta_cols["inspector"]]).strip()
            if "inspector" in meta_cols and meta_cols["inspector"] < len(row) and row[meta_cols["inspector"]] is not None
            else ""
        )

        cells: Dict[str, Dict[str, Any]] = {}
        for col_idx, _ in nvr_cols:
            if col_idx >= len(row):
                continue
            suggested_id, _ = col_suggestions[col_idx]
            fallback_tot = _nvr_total_gb(nvr_by_id[suggested_id]) if suggested_id in nvr_by_id else None
            cap = parse_capacity_cell(row[col_idx], fallback_total_gb=fallback_tot)
            if cap is not None:
                key = str(col_idx)
                cells[key] = cap
                col_stats[col_idx]["non_empty"] += 1
                if len(col_stats[col_idx]["samples"]) < 3:
                    tot_txt = f"{cap['total_gb']:g}" if cap["total_gb"] else "?"
                    col_stats[col_idx]["samples"].append(f"{cap['free_gb']:g}/{tot_txt} GB")

        if not cells:
            continue

        parsed_rows.append({
            "row_number": row_idx + 1,
            "inspection_date": parsed_date.isoformat(),
            "shift_type": shift_type.value,
            "shift_label": "Ca Sáng (07h - 14h)" if shift_type == ShiftType.MORNING else "Ca Chiều (14h - 07h)",
            "inspector_name": inspector_val,
            "cells": cells,
        })

    detected_columns = [
        {
            "col_index": col_idx,
            "header_name": col_name,
            "suggested_nvr_id": col_suggestions[col_idx][0],
            "match_confidence": col_suggestions[col_idx][1],
            "non_empty_count": col_stats[col_idx]["non_empty"],
            "sample_values": col_stats[col_idx]["samples"],
        }
        for col_idx, col_name in nvr_cols
    ]

    return {
        "filename": filename,
        "sheet_names": sheet_names,
        "active_sheet": active_sheet,
        "detected_columns": detected_columns,
        "rows": parsed_rows,
        "warnings": warnings[:25],
    }


def build_shift_template_xlsx(
    nvrs: Sequence[Any],
    target_nvr_id: Optional[int] = None,
) -> bytes:
    """Create a downloadable Excel template formatted identically to the control room's log sheet."""
    wb = Workbook()
    ws = wb.active
    ws.title = "SoTruc_DungLuong"

    selected_nvrs = [n for n in nvrs if not target_nvr_id or _nvr_field(n, "id") == target_nvr_id]
    if not selected_nvrs:
        selected_nvrs = list(nvrs)

    header_fill = PatternFill(start_color="70AD47", end_color="70AD47", fill_type="solid")
    sub_fill = PatternFill(start_color="A9D08E", end_color="A9D08E", fill_type="solid")
    bold_font = Font(bold=True, size=11)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    meta_headers = ["NGÀY THÁNG", "BUỔI", "THỜI GIAN", "NGƯỜI KIỂM TRA"]
    for idx, title in enumerate(meta_headers, start=1):
        ws.merge_cells(start_row=1, start_column=idx, end_row=2, end_column=idx)
        cell = ws.cell(1, idx, title)
        cell.font = bold_font
        cell.fill = header_fill
        cell.alignment = center
        ws.cell(2, idx).fill = header_fill

    start_nvr_col = 5
    end_nvr_col = start_nvr_col + max(1, len(selected_nvrs)) - 1
    if end_nvr_col > start_nvr_col:
        ws.merge_cells(start_row=1, start_column=start_nvr_col, end_row=1, end_column=end_nvr_col)
    grp_cell = ws.cell(1, start_nvr_col, "ĐẦU THU (Nhập: Trống/Tổng GB)")
    grp_cell.font = bold_font
    grp_cell.fill = header_fill
    grp_cell.alignment = center

    for offset, nvr in enumerate(selected_nvrs):
        c_idx = start_nvr_col + offset
        ws.cell(1, c_idx).fill = header_fill
        c_sub = ws.cell(2, c_idx, str(_nvr_field(nvr, "name")))
        c_sub.font = bold_font
        c_sub.fill = sub_fill
        c_sub.alignment = center
        ws.column_dimensions[c_sub.column_letter].width = 18

    today = datetime.now().date()
    template_rows = [
        (today.strftime("%d/%m/%Y"), "Sáng", "7h", ""),
        (today.strftime("%d/%m/%Y"), "Chiều", "14h", ""),
    ]
    for r_offset, (d_str, buoi, gio, insp) in enumerate(template_rows, start=3):
        ws.cell(r_offset, 1, d_str).alignment = center
        ws.cell(r_offset, 2, buoi).alignment = center
        ws.cell(r_offset, 3, gio).alignment = center
        ws.cell(r_offset, 4, insp).alignment = center
        for offset, _ in enumerate(selected_nvrs):
            val_cell = ws.cell(r_offset, start_nvr_col + offset, "")
            val_cell.alignment = center

    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 10
    ws.column_dimensions["C"].width = 12
    ws.column_dimensions["D"].width = 20

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
