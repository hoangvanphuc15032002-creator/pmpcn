from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import get_db, require_manager_or_above
from src.services.report_export_service import (
    ReportExportService,
    resolve_report_period,
)

router = APIRouter(
    prefix="/reports",
    tags=["Reports & Excel Exports"],
    dependencies=[Depends(require_manager_or_above)],
)

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _resolve_or_400(
    mode: str,
    month: Optional[int],
    year: Optional[int],
    start_date: Optional[str],
    end_date: Optional[str],
) -> Dict[str, Any]:
    try:
        return resolve_report_period(
            mode=mode,
            month=month,
            year=year,
            start_date_str=start_date,
            end_date_str=end_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/preview", summary="Preview Record Counts for Storage & Camera Incident Reports")
async def preview_report_counts(
    mode: str = Query("month", description="month | range"),
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2020, le=2035),
    start_date: Optional[str] = Query(None, description="YYYY-MM-DD when mode=range"),
    end_date: Optional[str] = Query(None, description="YYYY-MM-DD when mode=range"),
    nvr_id: Optional[int] = Query(None, description="Optional NVR filter"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return live counts of storage shift audits and camera incidents in the chosen period."""
    period = _resolve_or_400(mode, month, year, start_date, end_date)
    return await ReportExportService.get_preview_summary(db=db, period=period, nvr_id=nvr_id)


@router.get("/export/storage", summary="Export NVR HDD Storage Report (.xlsx)")
async def export_storage_report_xlsx(
    mode: str = Query("month", description="month | range"),
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2020, le=2035),
    start_date: Optional[str] = Query(None, description="YYYY-MM-DD when mode=range"),
    end_date: Optional[str] = Query(None, description="YYYY-MM-DD when mode=range"),
    nvr_id: Optional[int] = Query(None, description="Optional NVR filter"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Export standalone 3-sheet Excel report strictly for storage-monitored NVRs."""
    period = _resolve_or_400(mode, month, year, start_date, end_date)
    try:
        xlsx_bytes, filename = await ReportExportService.build_storage_report_xlsx(
            db=db,
            period=period,
            nvr_id=nvr_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return Response(
        content=xlsx_bytes,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/camera-incidents", summary="Export Camera & NVR Incident Report (.xlsx)")
async def export_camera_incidents_report_xlsx(
    mode: str = Query("month", description="month | range"),
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2020, le=2035),
    start_date: Optional[str] = Query(None, description="YYYY-MM-DD when mode=range"),
    end_date: Optional[str] = Query(None, description="YYYY-MM-DD when mode=range"),
    nvr_id: Optional[int] = Query(None, description="Optional NVR filter"),
    include_restored: bool = Query(True, description="Include VIDEO_RESTORED & NVR_ONLINE recovery events"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Export standalone 3-sheet Excel report strictly for Camera & NVR connectivity incidents."""
    period = _resolve_or_400(mode, month, year, start_date, end_date)
    xlsx_bytes, filename = await ReportExportService.build_camera_incidents_report_xlsx(
        db=db,
        period=period,
        nvr_id=nvr_id,
        include_restored=include_restored,
    )
    return Response(
        content=xlsx_bytes,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
