import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import get_db, require_admin_or_super, require_manager_or_above
from src.models.shift_inspection import ShiftType
from src.services.shift_import_parser import parse_capacity_cell, parse_inspection_date, parse_shift_type
from src.services.shift_service import ShiftService

MAX_IMPORT_FILE_BYTES = 15 * 1024 * 1024

router = APIRouter(
    prefix="/shifts",
    tags=["Shift Inspections & Storage Audits"],
    dependencies=[Depends(require_manager_or_above)],
)


class InspectNowRequest(BaseModel):
    shift_type: Optional[str] = Field(None, description="MORNING or AFTERNOON; null to auto-detect")
    send_telegram: bool = Field(True, description="Whether to dispatch Telegram report")


class CalibrateBurnRateRequest(BaseModel):
    nvr_id: Optional[int] = Field(None, description="Calibrate for specific NVR ID, or null for all")


class ManualShiftRowRequest(BaseModel):
    nvr_id: Optional[int] = Field(None, description="Target NVR ID (optional if specified at request level)")
    inspection_date: str = Field(..., description="YYYY-MM-DD or DD/MM/YYYY")
    shift_type: str = Field(..., description="MORNING/AFTERNOON or Sáng/Chiều")
    inspector_name: Optional[str] = Field(None, max_length=100)
    free_gb: Optional[float] = Field(None, ge=0.0)
    total_gb: Optional[float] = Field(None, ge=0.0)
    raw_capacity: Optional[str] = Field(None, description="Optional raw string like '7184/11159' or multi-line")


class ManualImportRequest(BaseModel):
    nvr_id: Optional[int] = Field(None, description="Default NVR ID for rows missing nvr_id")
    replace_existing: bool = Field(False, description="Clear prior records for affected NVRs before importing")
    clear_month: Optional[int] = Field(None, ge=1, le=12)
    clear_year: Optional[int] = Field(None, ge=2020, le=2035)
    default_inspector: Optional[str] = Field(None, max_length=100)
    rows: List[ManualShiftRowRequest] = Field(..., min_length=1)


class LiveCaptureRequest(BaseModel):
    nvr_id: Optional[int] = Field(None, description="Specific NVR ID or null for all online NVRs")
    shift_type: Optional[str] = Field(None, description="MORNING/AFTERNOON or null for auto-detect")
    inspection_date: Optional[str] = Field(None, description="YYYY-MM-DD or DD/MM/YYYY; null for today")
    inspector_name: Optional[str] = Field(None, max_length=100)
    replace_existing: bool = Field(False)
    send_telegram: bool = Field(False)


@router.get("/monthly", summary="Get Monthly Shift Inspection Summary and Table Records")
async def get_monthly_shifts(
    month: Optional[int] = Query(None, ge=1, le=12, description="Target month (default: current month)"),
    year: Optional[int] = Query(None, ge=2020, le=2035, description="Target year (default: current year)"),
    shift_type: Optional[str] = Query(None, description="MORNING or AFTERNOON"),
    nvr_id: Optional[int] = Query(None, description="Filter by specific NVR ID"),
    status: Optional[str] = Query(None, description="SAFE, WARNING_LOW, CRITICAL_INSUFFICIENT"),
    page: Optional[int] = Query(None, ge=1, description="Optional 1-indexed page number"),
    page_size: Optional[int] = Query(None, ge=1, le=200, description="Optional page size"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieve all shift inspection logs for a specific month with filter and pagination options."""
    now = datetime.now()
    target_month = month or now.month
    target_year = year or now.year

    try:
        return await ShiftService.get_monthly_shift_summary(
            db=db,
            month=target_month,
            year=target_year,
            shift_type=shift_type,
            nvr_id=nvr_id,
            status=status,
            page=page,
            page_size=page_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/hourly-burn-rates", summary="Get Real-time Storage Burn Rates and Headroom Per NVR")
async def get_hourly_burn_rates(
    db: AsyncSession = Depends(get_db),
) -> List[Dict[str, Any]]:
    """Get per-hour storage consumption rates and shift sufficiency forecasts for Dashboard."""
    return await ShiftService.get_hourly_burn_rates(db=db)


@router.post("/inspect-now", summary="Execute Manual Shift Storage Audit Now")
async def inspect_now(
    req: InspectNowRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Perform immediate storage audit and optionally push reports to Telegram."""
    shift_enum = None
    if req.shift_type:
        shift_upper = req.shift_type.upper()
        if shift_upper in [ShiftType.MORNING.value, ShiftType.AFTERNOON.value]:
            shift_enum = ShiftType(shift_upper)

    return await ShiftService.perform_shift_inspection(
        db=db,
        shift_type=shift_enum,
        send_telegram=req.send_telegram,
    )


@router.post("/auto-calibrate-burn-rates", summary="Auto-calculate and Learn Accurate Storage Burn Rates")
async def auto_calibrate_burn_rates(
    req: Optional[CalibrateBurnRateRequest] = None,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Auto-calculate hourly GB/h burn rate from historical shift inspections and persist to system settings."""
    target_id = req.nvr_id if req else None
    return await ShiftService.auto_calculate_burn_rates_from_history(db=db, nvr_id=target_id)


@router.delete(
    "/clear-history",
    summary="Clear Shift Inspection Records",
    dependencies=[Depends(require_admin_or_super)],
)
async def clear_shift_history(
    nvr_id: Optional[int] = Query(None, description="Target specific NVR ID to clear, or null for all"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Remove shift inspection history records from database (Admin / Super Admin only)."""
    return await ShiftService.clear_shift_history(db=db, nvr_id=nvr_id)


@router.get("/import/template", summary="Download Operational Shift Log Excel Template")
async def download_shift_template(
    nvr_id: Optional[int] = Query(None, description="Optional NVR ID to generate template for a single NVR"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Generate and download a formatted .xlsx template matching active NVR names."""
    try:
        content, filename = await ShiftService.build_excel_template(db=db, nvr_id=nvr_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/import/preview-file", summary="Preview Uploaded Excel/CSV Log Sheet & Column Mapping")
async def preview_shift_import_file(
    file: UploadFile = File(...),
    sheet_name: Optional[str] = Form(None),
    default_year: Optional[int] = Form(None),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Parse an uploaded .xlsx or .csv shift sheet and return preview rows plus NVR column matches."""
    file_bytes = await file.read(MAX_IMPORT_FILE_BYTES + 1)
    if not file_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File tải lên rỗng.")
    if len(file_bytes) > MAX_IMPORT_FILE_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File vượt quá giới hạn 15MB.")

    try:
        return await ShiftService.preview_log_sheet_file(
            db=db,
            file_bytes=file_bytes,
            filename=file.filename or "upload.xlsx",
            sheet_name=sheet_name or None,
            default_year=default_year,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Không thể đọc file Excel/CSV: {exc}",
        )


@router.post("/import/file", summary="Import Real Shift Records From Excel/CSV File")
async def import_shift_file(
    file: UploadFile = File(...),
    column_mapping: str = Form(..., description="JSON object mapping col_index -> nvr_id"),
    sheet_name: Optional[str] = Form(None),
    only_nvr_id: Optional[int] = Form(None),
    filter_month: Optional[int] = Form(None),
    filter_year: Optional[int] = Form(None),
    replace_existing: bool = Form(False),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Commit parsed Excel/CSV log sheet rows to DB using user-confirmed column mapping and recalibrate burn rates."""
    file_bytes = await file.read(MAX_IMPORT_FILE_BYTES + 1)
    if not file_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File tải lên rỗng.")
    if len(file_bytes) > MAX_IMPORT_FILE_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File vượt quá giới hạn 15MB.")

    try:
        parsed_mapping = json.loads(column_mapping)
        if not isinstance(parsed_mapping, dict):
            raise ValueError("Cấu hình ghép cột không hợp lệ.")
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cấu hình ghép cột không hợp lệ: {exc}")

    try:
        return await ShiftService.import_log_sheet_file(
            db=db,
            file_bytes=file_bytes,
            filename=file.filename or "upload.xlsx",
            column_mapping=parsed_mapping,
            sheet_name=sheet_name or None,
            only_nvr_id=only_nvr_id,
            filter_month=filter_month,
            filter_year=filter_year,
            replace_existing=replace_existing,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/import/manual", summary="Import Manually Entered or Pasted Real Shift Rows")
async def import_manual_shift_rows(
    req: ManualImportRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Save user-entered/pasted real shift records for specific NVR(s) and recalculate hourly burn rates."""
    entries: List[Dict[str, Any]] = []
    target_nvr_ids_set: set = set()
    if req.nvr_id is not None:
        target_nvr_ids_set.add(req.nvr_id)

    for idx, row in enumerate(req.rows, start=1):
        nid = row.nvr_id if row.nvr_id is not None else req.nvr_id
        if nid is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dòng {idx}: vui lòng chọn đầu ghi NVR.",
            )
        target_nvr_ids_set.add(nid)

        free_gb = row.free_gb
        total_gb = row.total_gb
        if (free_gb is None or total_gb is None) and row.raw_capacity:
            cap = parse_capacity_cell(row.raw_capacity, fallback_total_gb=total_gb)
            if cap is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Dòng {idx}: không đọc được giá trị dung lượng '{row.raw_capacity}'.",
                )
            if free_gb is None:
                free_gb = cap["free_gb"]
            if total_gb is None:
                total_gb = cap.get("total_gb")

        if free_gb is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dòng {idx}: thiếu dung lượng trống (GB).",
            )

        entries.append({
            "nvr_id": nid,
            "inspection_date": row.inspection_date,
            "shift_type": row.shift_type,
            "inspector_name": row.inspector_name,
            "free_gb": free_gb,
            "total_gb": total_gb,
        })

    try:
        return await ShiftService.import_real_shift_rows(
            db=db,
            rows=entries,
            target_nvr_ids=sorted(target_nvr_ids_set),
            replace_existing=req.replace_existing,
            clear_month=req.clear_month,
            clear_year=req.clear_year,
            default_inspector=req.default_inspector,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/import/live-nvr", summary="Capture Real Live HDD Storage Directly From Dahua NVR(s)")
async def capture_live_nvr_shift(
    req: LiveCaptureRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Poll live HDD storage directly from NVR device(s), persist real shift audit(s), and recalibrate."""
    parsed_date = None
    if req.inspection_date:
        parsed_date = parse_inspection_date(req.inspection_date)
        if parsed_date is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Ngày kiểm tra không hợp lệ: {req.inspection_date}",
            )

    parsed_shift = None
    if req.shift_type:
        parsed_shift = parse_shift_type(req.shift_type)
        if parsed_shift is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Ca trực không hợp lệ: {req.shift_type}",
            )

    try:
        return await ShiftService.capture_live_nvr_shift(
            db=db,
            nvr_id=req.nvr_id,
            shift_type=parsed_shift,
            inspection_date=parsed_date,
            inspector_name=req.inspector_name,
            replace_existing=req.replace_existing,
            send_telegram=req.send_telegram,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
