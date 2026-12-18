import csv
import io
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import (
    get_current_user,
    get_db,
    require_admin_or_super,
    require_manager_or_above,
)
from src.core.exceptions import EntityNotFoundError
from src.models.nvr import NVR
from src.models.user import User
from src.schemas.camera_schema import (
    CameraOverviewResponse,
    CameraScanHistoryResponse,
)
from src.services.camera_monitor import (
    build_camera_overview,
    delete_scan_history,
    get_scan_history,
    scan_all_nvrs_cameras,
    scan_single_nvr_cameras,
)

router = APIRouter(prefix="/cameras", tags=["Camera Monitoring"])


class DeleteHistoryRequest(BaseModel):
    ids: Optional[List[int]] = None


@router.get(
    "/overview",
    response_model=CameraOverviewResponse,
    summary="Get System-Wide Camera Online/Offline Overview",
)
async def get_cameras_overview(
    nvr_id: Optional[int] = Query(None, description="Filter by NVR ID"),
    status: Optional[str] = Query(
        None,
        description="Filter status: configured | offline | online | inactive | all | disabled | unassigned | warning",
    ),
    search: Optional[str] = Query(None, description="Search camera name, IP, channel, or NVR"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return latest persisted camera online/offline statuses, KPIs, and per-NVR summaries."""
    return await build_camera_overview(
        db=db,
        nvr_id=nvr_id,
        status_filter=status,
        search=search,
    )


@router.post(
    "/scan-all",
    response_model=CameraOverviewResponse,
    summary="Scan All NVRs for Live Camera Online/Offline Status",
    dependencies=[Depends(require_manager_or_above)],
)
async def scan_all_cameras_endpoint(
    refresh_meta: bool = Query(False, description="Force refresh camera names & IPs instead of 10m cache"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Concurrently scan all configured Dahua NVRs via RPC2/CGI and persist live camera statuses."""
    return await scan_all_nvrs_cameras(
        db=db,
        refresh_meta=refresh_meta,
        send_alerts=True,
        record_history=True,
        is_background=False,
    )


@router.post(
    "/scan/{nvr_id}",
    summary="Scan Live Camera Statuses for a Single NVR",
    dependencies=[Depends(require_manager_or_above)],
)
async def scan_single_nvr_cameras_endpoint(
    nvr_id: int,
    refresh_meta: bool = Query(False, description="Force refresh camera names & IPs"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Scan live camera statuses on one NVR via RPC2/CGI and return updated NVR card & global totals."""
    nvr = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)
    return await scan_single_nvr_cameras(
        db=db,
        nvr=nvr,
        refresh_meta=refresh_meta,
        send_alerts=True,
        record_history=True,
    )


@router.get(
    "/history",
    response_model=CameraScanHistoryResponse,
    summary="Get Camera Scan & Outage History",
)
async def list_camera_scan_history(
    limit: int = Query(100, ge=1, le=500),
    only_issues: bool = Query(False),
    nvr_id: Optional[int] = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieve stored camera scan history snapshots with optional filtering."""
    return await get_scan_history(
        db=db,
        limit=limit,
        only_issues=only_issues,
        nvr_id=nvr_id,
    )


@router.delete(
    "/history",
    summary="Delete Selected or All Camera Scan History",
    dependencies=[Depends(require_admin_or_super)],
)
async def delete_camera_scan_history_endpoint(
    payload: Optional[DeleteHistoryRequest] = None,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Delete specific history entry IDs or clear all scan history."""
    ids = payload.ids if payload and payload.ids else None
    return await delete_scan_history(db=db, ids=ids)


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: Any) -> Any:
    """Neutralize CSV/Excel formula injection on untrusted text fields (e.g., Dahua camera/NVR names)."""
    if not isinstance(value, str) or not value:
        return value
    stripped = value.lstrip(" ")
    if stripped and stripped[0] in _CSV_FORMULA_PREFIXES:
        return "'" + value
    return value


@router.get(
    "/export",
    summary="Export Filtered Camera Status List as Excel-Friendly CSV",
)
async def export_cameras_csv(
    nvr_id: Optional[int] = Query(None),
    status: Optional[str] = Query("configured"),
    search: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Export current filtered camera monitoring list to UTF-8 BOM CSV file."""
    overview = await build_camera_overview(
        db=db,
        nvr_id=nvr_id,
        status_filter=status,
        search=search,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "STT",
        "Trạng thái",
        "Đầu ghi NVR",
        "IP Đầu ghi",
        "Kênh",
        "Tên Camera",
        "IP Camera",
        "Trạng thái NVR trả về",
        "Lần quét gần nhất",
    ])
    for idx, cam in enumerate(overview["cameras"], start=1):
        writer.writerow([
            idx,
            _sanitize_csv_cell(cam["status_label"]),
            _sanitize_csv_cell(cam["nvr_name"]),
            _sanitize_csv_cell(f"{cam['nvr_ip']}:{cam['nvr_port']}"),
            f"CH{cam['channel_no']:02d}",
            _sanitize_csv_cell(cam["name"]),
            _sanitize_csv_cell(cam["camera_ip"] or ""),
            _sanitize_csv_cell(cam["raw_state"] or ""),
            _sanitize_csv_cell(cam["last_polled_at"] or ""),
        ])

    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"camera_status_{ts}.csv"
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
