import asyncio
import time
from datetime import datetime, time as dt_time, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.dependencies import get_db, require_manager_or_above
from src.core.exceptions import EntityNotFoundError
from src.core.time_utils import to_utc_iso
from src.models.camera import Camera
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.models.nvr_storage_sample import NVRStorageSample
from src.models.shift_inspection import ShiftInspection, ShiftType
from src.schemas.stat_schema import DashboardStatsResponse, EventLogResponse, NVRStorageStat
from src.services.shift_service import ShiftService
from src.services.system_settings_service import SystemSettingsService

router = APIRouter(
    prefix="/dashboard",
    tags=["Dashboard & Analytics"],
    dependencies=[Depends(require_manager_or_above)],
)


@router.get("/stats", response_model=DashboardStatsResponse, summary="Get Aggregated Dashboard Metrics")
async def get_dashboard_stats(
    db: AsyncSession = Depends(get_db),
) -> DashboardStatsResponse:
    """Aggregate real-time metrics across all NVRs, channels, storage drives, and recent alert events."""
    # 1. Fetch all NVRs to calculate operational breakdown
    nvrs_stmt = select(NVR).order_by(NVR.id.asc())
    nvrs_res = await db.execute(nvrs_stmt)
    all_nvrs = nvrs_res.scalars().all()

    total_nvrs = len(all_nvrs)
    online_nvrs = sum(1 for n in all_nvrs if n.status == NVRStatus.ONLINE)
    offline_nvrs = sum(1 for n in all_nvrs if n.status == NVRStatus.OFFLINE)
    warning_nvrs = sum(1 for n in all_nvrs if n.status == NVRStatus.WARNING)
    error_nvrs = sum(1 for n in all_nvrs if n.status == NVRStatus.ERROR)

    # Fetch all persisted camera channels grouped by NVR for live per-NVR & global camera health
    cams_stmt = select(Camera).order_by(Camera.nvr_id.asc(), Camera.channel_no.asc())
    all_cameras = (await db.execute(cams_stmt)).scalars().all()
    cams_by_nvr: Dict[int, List[Camera]] = {}
    for cam in all_cameras:
        cams_by_nvr.setdefault(cam.nvr_id, []).append(cam)

    configured_db_cams = [c for c in all_cameras if c.status not in ("UNASSIGNED", "DISABLED")]
    if configured_db_cams:
        total_channels = len(configured_db_cams)
        online_cameras = sum(1 for c in configured_db_cams if c.status == "ONLINE")
        offline_cameras = sum(1 for c in configured_db_cams if c.status == "OFFLINE")
        warning_cameras = sum(1 for c in configured_db_cams if c.status == "WARNING")
    else:
        total_channels = sum(n.channel_count for n in all_nvrs)
        offline_cameras = sum(len(n.offline_channels or []) for n in all_nvrs)
        online_cameras = max(0, total_channels - offline_cameras)
        warning_cameras = 0

    hdd_error_count = 0
    for nvr in all_nvrs:
        if not getattr(nvr, "check_storage", True):
            continue
        if isinstance(nvr.hdd_status, list):
            for drive in nvr.hdd_status:
                if isinstance(drive, dict) and drive.get("is_error"):
                    hdd_error_count += 1

    # Uptime percentage calculation: active (online + warning) vs total devices
    if total_nvrs > 0:
        active_count = online_nvrs + warning_nvrs
        uptime_pct = round((active_count / total_nvrs) * 100.0, 2)
    else:
        uptime_pct = 100.0

    # 2. Storage & Camera metrics breakdown per NVR (including hourly burn rate & remaining time)
    tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
    custom_rates = tele_cfg.get("burn_rates", {})

    nvr_storage_breakdown: List[NVRStorageStat] = []
    for nvr in all_nvrs:
        check_storage_enabled = bool(getattr(nvr, "check_storage", True))
        nvr_tot_bytes = 0
        nvr_used_bytes = 0
        drives_list: List[Dict[str, Any]] = []
        if check_storage_enabled and isinstance(nvr.hdd_status, list):
            for d in nvr.hdd_status:
                if isinstance(d, dict):
                    t_b = int(d.get("total_bytes") or 0)
                    u_b = int(d.get("used_bytes") or 0)
                    nvr_tot_bytes += t_b
                    nvr_used_bytes += u_b
                    drives_list.append(d)

        nvr_free_bytes = max(0, nvr_tot_bytes - nvr_used_bytes)
        nvr_free_gb_num = round(nvr_free_bytes / (1024 ** 3), 2)
        nvr_tot_g = f"{(nvr_tot_bytes / (1024 ** 3)):.2f}G" if nvr_tot_bytes > 0 else "0.00G"
        nvr_free_g = f"{nvr_free_gb_num:.2f}G" if nvr_tot_bytes > 0 else "0.00G"
        nvr_free_tot_space = f"{nvr_free_g}/{nvr_tot_g}"
        nvr_used_pct = round((nvr_used_bytes / nvr_tot_bytes) * 100.0, 1) if nvr_tot_bytes > 0 else 0.0
        if check_storage_enabled:
            burn_metrics = ShiftService.compute_nvr_burn_metrics(nvr, nvr_free_gb_num, custom_rates)
        else:
            burn_metrics = {
                "burn_rate_gb_h": 0.0,
                "hours_remaining": 0.0,
                "days_remaining": 0.0,
                "morning_required_gb": 0.0,
                "afternoon_required_gb": 0.0,
                "can_last_morning": True,
                "can_last_afternoon": True,
            }

        # Per-NVR camera breakdown for unified Overview & Wallboard view
        nvr_cams = cams_by_nvr.get(nvr.id, [])
        base_slots = getattr(nvr, "total_channels", 32) or 32
        if nvr_cams:
            cam_map = {c.channel_no: c for c in nvr_cams}
            total_slots = max(base_slots, max(cam_map.keys(), default=0))
            cams_online = sum(1 for c in nvr_cams if c.status == "ONLINE")
            cams_offline = sum(1 for c in nvr_cams if c.status == "OFFLINE")
            cams_warning = sum(1 for c in nvr_cams if c.status == "WARNING")
            cams_configured = cams_online + cams_offline + cams_warning
            offline_cam_list = [
                {
                    "channel_no": c.channel_no,
                    "name": c.name or f"CH{c.channel_no:02d}",
                    "status": c.status,
                    "ip": c.ip or "",
                    "device_type": c.device_type or "",
                }
                for c in nvr_cams
                if c.status in ("OFFLINE", "WARNING")
            ]
            cam_channels = []
            for ch_no in range(1, total_slots + 1):
                c = cam_map.get(ch_no)
                if c:
                    cam_channels.append({
                        "ch": ch_no,
                        "st": c.status,
                        "name": c.name or f"Kênh {ch_no}",
                        "ip": c.ip or "",
                        "model": c.device_type or "",
                    })
                else:
                    cam_channels.append({
                        "ch": ch_no,
                        "st": "UNASSIGNED",
                        "name": f"Kênh {ch_no}",
                        "ip": "",
                        "model": "",
                    })
        else:
            off_set = set()
            for raw_ch in (nvr.offline_channels or []):
                if isinstance(raw_ch, int):
                    off_set.add(raw_ch)
                elif isinstance(raw_ch, str) and raw_ch.isdigit():
                    off_set.add(int(raw_ch))
            cams_configured = max(int(nvr.channel_count or 0), len(off_set))
            total_slots = max(base_slots, cams_configured)
            cams_offline = len(off_set)
            cams_online = max(0, cams_configured - cams_offline)
            cams_warning = 0
            offline_cam_list = [
                {
                    "channel_no": ch_no,
                    "name": f"Kênh {ch_no}",
                    "status": "OFFLINE",
                    "ip": "",
                    "device_type": "",
                }
                for ch_no in sorted(off_set)
            ]
            cam_channels = []
            for ch_no in range(1, total_slots + 1):
                if ch_no in off_set:
                    st = "OFFLINE"
                elif ch_no <= cams_configured:
                    st = "ONLINE"
                else:
                    st = "UNASSIGNED"
                cam_channels.append({
                    "ch": ch_no,
                    "st": st,
                    "name": f"Kênh {ch_no}",
                    "ip": "",
                    "model": "",
                })

        nvr_storage_breakdown.append(
            NVRStorageStat(
                nvr_id=nvr.id,
                nvr_name=nvr.name,
                ip=nvr.ip,
                port=nvr.port,
                location=nvr.location,
                status=nvr.status.value,
                check_storage=check_storage_enabled,
                channel_count=cams_configured if nvr_cams else nvr.channel_count,
                total_bytes=nvr_tot_bytes,
                used_bytes=nvr_used_bytes,
                free_bytes=nvr_free_bytes,
                total_space_g=nvr_tot_g,
                free_space_g=nvr_free_g,
                free_total_space=nvr_free_tot_space,
                used_pct=nvr_used_pct,
                burn_rate_gb_h=burn_metrics["burn_rate_gb_h"],
                hours_remaining=burn_metrics["hours_remaining"],
                days_remaining=burn_metrics["days_remaining"],
                morning_required_gb=burn_metrics["morning_required_gb"],
                afternoon_required_gb=burn_metrics["afternoon_required_gb"],
                can_last_morning=burn_metrics["can_last_morning"],
                can_last_afternoon=burn_metrics["can_last_afternoon"],
                drives=drives_list,
                storage_error=nvr.storage_error if check_storage_enabled else None,
                cameras_online=cams_online,
                cameras_offline=cams_offline,
                cameras_warning=cams_warning,
                cameras_configured=cams_configured,
                cameras_total_slots=total_slots,
                offline_camera_list=offline_cam_list,
                camera_channels=cam_channels,
            )
        )

    # 3. Fetch top 15 most recent alerts from EventLog
    events_stmt = (
        select(EventLog, NVR.name.label("nvr_name"))
        .outerjoin(NVR, EventLog.nvr_id == NVR.id)
        .order_by(EventLog.created_at.desc())
        .limit(15)
    )
    events_res = await db.execute(events_stmt)
    recent_alerts_data = []
    for event_log, nvr_name in events_res.all():
        alert_item = EventLogResponse(
            id=event_log.id,
            nvr_id=event_log.nvr_id,
            nvr_name=nvr_name,
            event_type=event_log.event_type,
            severity=event_log.severity,
            message=event_log.message,
            details=event_log.details,
            is_resolved=event_log.is_resolved,
            created_at=event_log.created_at,
        )
        recent_alerts_data.append(alert_item)

    return DashboardStatsResponse(
        total_nvrs=total_nvrs,
        online_nvrs=online_nvrs,
        offline_nvrs=offline_nvrs,
        warning_nvrs=warning_nvrs,
        error_nvrs=error_nvrs,
        total_channels=total_channels,
        online_cameras=online_cameras,
        offline_cameras=offline_cameras,
        warning_cameras=warning_cameras,
        hdd_error_count=hdd_error_count,
        system_uptime_percentage=uptime_pct,
        recent_alerts=recent_alerts_data,
        nvr_storage_breakdown=nvr_storage_breakdown,
    )


@router.get("/events", response_model=List[EventLogResponse], summary="Query Event & Alert History")
async def list_events(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    severity: Optional[EventSeverity] = Query(None),
    event_type: Optional[EventType] = Query(None),
    is_resolved: Optional[bool] = Query(None),
    nvr_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
) -> List[EventLogResponse]:
    """Search and filter through historical event logs."""
    stmt = (
        select(EventLog, NVR.name.label("nvr_name"))
        .outerjoin(NVR, EventLog.nvr_id == NVR.id)
        .order_by(EventLog.created_at.desc())
    )

    if severity:
        stmt = stmt.where(EventLog.severity == severity)
    if event_type:
        stmt = stmt.where(EventLog.event_type == event_type)
    if is_resolved is not None:
        stmt = stmt.where(EventLog.is_resolved == is_resolved)
    if nvr_id is not None:
        stmt = stmt.where(EventLog.nvr_id == nvr_id)

    stmt = stmt.offset(skip).limit(limit)
    res = await db.execute(stmt)

    result_items = []
    for event_log, nvr_name in res.all():
        result_items.append(
            EventLogResponse(
                id=event_log.id,
                nvr_id=event_log.nvr_id,
                nvr_name=nvr_name,
                event_type=event_log.event_type,
                severity=event_log.severity,
                message=event_log.message,
                details=event_log.details,
                is_resolved=event_log.is_resolved,
                created_at=event_log.created_at,
            )
        )
    return result_items


@router.get("/events/paged", summary="Query Paginated Event & Alert History")
async def list_events_paged(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    severity: Optional[EventSeverity] = Query(None),
    event_type: Optional[EventType] = Query(None),
    is_resolved: Optional[bool] = Query(None),
    nvr_id: Optional[int] = Query(None),
    search: Optional[str] = Query(None, description="Search message, NVR name, or event type"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return paginated event & alert audit logs with server-side search and filtering."""
    filters = []
    if severity:
        filters.append(EventLog.severity == severity)
    if event_type:
        filters.append(EventLog.event_type == event_type)
    if is_resolved is not None:
        filters.append(EventLog.is_resolved == is_resolved)
    if nvr_id is not None:
        filters.append(EventLog.nvr_id == nvr_id)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        filters.append(
            or_(
                EventLog.message.ilike(pattern),
                NVR.name.ilike(pattern),
                cast(EventLog.event_type, String).ilike(pattern),
            )
        )

    count_stmt = (
        select(func.count(EventLog.id))
        .select_from(EventLog)
        .outerjoin(NVR, EventLog.nvr_id == NVR.id)
    )
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = (await db.execute(count_stmt)).scalar() or 0

    total_pages = max(1, (total + page_size - 1) // page_size)
    current_page = min(max(1, page), total_pages)
    offset = (current_page - 1) * page_size

    stmt = (
        select(EventLog, NVR.name.label("nvr_name"))
        .outerjoin(NVR, EventLog.nvr_id == NVR.id)
        .order_by(EventLog.created_at.desc(), EventLog.id.desc())
        .offset(offset)
        .limit(page_size)
    )
    if filters:
        stmt = stmt.where(*filters)
    res = await db.execute(stmt)

    items = [
        EventLogResponse(
            id=event_log.id,
            nvr_id=event_log.nvr_id,
            nvr_name=nvr_name,
            event_type=event_log.event_type,
            severity=event_log.severity,
            message=event_log.message,
            details=event_log.details,
            is_resolved=event_log.is_resolved,
            created_at=event_log.created_at,
        )
        for event_log, nvr_name in res.all()
    ]

    return {
        "total": total,
        "page": current_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "items": items,
    }


@router.patch("/events/{event_id}/resolve", response_model=EventLogResponse, summary="Mark Alert as Resolved")
async def resolve_event(
    event_id: int,
    db: AsyncSession = Depends(get_db),
) -> EventLogResponse:
    """Acknowledge and mark an active alert event as resolved."""
    stmt = select(EventLog).where(EventLog.id == event_id)
    res = await db.execute(stmt)
    event_log = res.scalar_one_or_none()
    if not event_log:
        raise EntityNotFoundError("EventLog", event_id)

    event_log.is_resolved = True
    await db.flush()
    await db.refresh(event_log)

    nvr_name = None
    if event_log.nvr_id:
        nvr_stmt = select(NVR.name).where(NVR.id == event_log.nvr_id)
        nvr_name = (await db.execute(nvr_stmt)).scalar_one_or_none()

    return EventLogResponse(
        id=event_log.id,
        nvr_id=event_log.nvr_id,
        nvr_name=nvr_name,
        event_type=event_log.event_type,
        severity=event_log.severity,
        message=event_log.message,
        details=event_log.details,
        is_resolved=event_log.is_resolved,
        created_at=event_log.created_at,
    )


def _serialize_camera_offline_event(event: EventLog, nvr_name: Optional[str], nvr_ip: Optional[str]) -> Dict[str, Any]:
    """Serialize a camera VIDEO_LOSS / VIDEO_RESTORED EventLog row consistently."""
    details = event.details or {}
    row_source = details.get("source", "nvr_poller")
    ch_no = details.get("channel_no")
    cam_name = details.get("camera_name")
    if not ch_no and "channels" in details:
        ch_list = details.get("channels", [])
        if len(ch_list) == 1:
            ch_no = ch_list[0]
        elif ch_list:
            ch_no = ", ".join(str(c) for c in ch_list)

    return {
        "id": event.id,
        "nvr_id": event.nvr_id,
        "nvr_name": nvr_name or f"NVR #{event.nvr_id}",
        "nvr_ip": nvr_ip or "",
        "channel_no": ch_no,
        "camera_name": cam_name or (f"Kênh {ch_no}" if ch_no else "Camera"),
        "event_type": event.event_type.value,
        "is_loss": event.event_type == EventType.VIDEO_LOSS,
        "status": "OFFLINE" if event.event_type == EventType.VIDEO_LOSS else "ONLINE",
        "message": event.message,
        "details": details,
        "is_resolved": event.is_resolved,
        "telegram_sent": bool(details.get("telegram_sent", False)),
        "created_at": to_utc_iso(event.created_at),
        "source": row_source,
    }


def _build_camera_offline_filters(
    nvr_id: Optional[int],
    only_active: bool,
    event_type: Optional[str],
) -> List[Any]:
    filters: List[Any] = [EventLog.event_type.in_([EventType.VIDEO_LOSS, EventType.VIDEO_RESTORED])]
    if nvr_id is not None:
        filters.append(EventLog.nvr_id == nvr_id)
    if event_type in (EventType.VIDEO_LOSS.value, EventType.VIDEO_RESTORED.value):
        filters.append(EventLog.event_type == EventType(event_type))
    if only_active:
        filters.append(EventLog.event_type == EventType.VIDEO_LOSS)
        filters.append(EventLog.is_resolved == False)
    return filters


@router.get(
    "/camera-offline-logs",
    summary="Get Camera Video Loss & Offline Events Log",
)
async def get_camera_offline_logs(
    limit: int = Query(50, ge=1, le=200),
    nvr_id: Optional[int] = Query(None),
    only_active: bool = Query(False),
    event_type: Optional[str] = Query(None, description="VIDEO_LOSS or VIDEO_RESTORED"),
    source: Optional[str] = Query(None, description="Filter by source e.g. eventManager.cgi"),
    db: AsyncSession = Depends(get_db),
) -> List[Dict[str, Any]]:
    """Return real-time log of camera offline/online events pushed by Dahua NVRs."""
    filters = _build_camera_offline_filters(nvr_id, only_active, event_type)
    stmt = (
        select(EventLog, NVR.name.label("nvr_name"), NVR.ip.label("nvr_ip"))
        .outerjoin(NVR, EventLog.nvr_id == NVR.id)
        .where(*filters)
        .order_by(EventLog.created_at.desc(), EventLog.id.desc())
    )

    # Fetch slightly more if filtering by JSON details.source in Python (SQLite compatible)
    fetch_limit = min(400, limit * 3) if source else limit
    res = await db.execute(stmt.limit(fetch_limit))

    results = []
    for event, nvr_name, nvr_ip in res.all():
        item = _serialize_camera_offline_event(event, nvr_name, nvr_ip)
        if source and item["source"] != source:
            continue
        results.append(item)
        if len(results) >= limit:
            break

    return results


@router.get(
    "/camera-offline-logs/paged",
    summary="Get Paginated Camera Video Loss & Offline Events Log",
)
async def get_camera_offline_logs_paged(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    nvr_id: Optional[int] = Query(None),
    only_active: bool = Query(False),
    event_type: Optional[str] = Query(None, description="VIDEO_LOSS or VIDEO_RESTORED"),
    source: Optional[str] = Query(None, description="Filter by source e.g. eventManager.cgi"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return paginated log of camera offline/online events pushed by Dahua NVRs."""
    filters = _build_camera_offline_filters(nvr_id, only_active, event_type)
    base_stmt = (
        select(EventLog, NVR.name.label("nvr_name"), NVR.ip.label("nvr_ip"))
        .outerjoin(NVR, EventLog.nvr_id == NVR.id)
        .where(*filters)
        .order_by(EventLog.created_at.desc(), EventLog.id.desc())
    )

    if source:
        # Filter JSON details.source in Python for SQLite & PostgreSQL compatibility
        rows = (await db.execute(base_stmt)).all()
        filtered_items = []
        for event, nvr_name, nvr_ip in rows:
            item = _serialize_camera_offline_event(event, nvr_name, nvr_ip)
            if item["source"] == source:
                filtered_items.append(item)
        total = len(filtered_items)
        total_pages = max(1, (total + page_size - 1) // page_size)
        current_page = min(max(1, page), total_pages)
        start_idx = (current_page - 1) * page_size
        items = filtered_items[start_idx : start_idx + page_size]
    else:
        count_stmt = select(func.count(EventLog.id)).where(*filters)
        total = (await db.execute(count_stmt)).scalar() or 0
        total_pages = max(1, (total + page_size - 1) // page_size)
        current_page = min(max(1, page), total_pages)
        offset = (current_page - 1) * page_size
        rows = (await db.execute(base_stmt.offset(offset).limit(page_size))).all()
        items = [_serialize_camera_offline_event(ev, nm, ip) for ev, nm, ip in rows]

    return {
        "total": total,
        "page": current_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "items": items,
    }


@router.get(
    "/active-offline-cameras",
    summary="Get List of Currently Offline Cameras across all NVRs",
)
async def get_active_offline_cameras(
    db: AsyncSession = Depends(get_db),
) -> List[Dict[str, Any]]:
    """Return only cameras that are currently in OFFLINE state across all NVRs."""
    nvrs_stmt = select(NVR).where(NVR.status != NVRStatus.UNKNOWN)
    nvrs_res = await db.execute(nvrs_stmt)
    all_nvrs = nvrs_res.scalars().all()

    cams_stmt = (
        select(Camera, NVR.name.label("nvr_name"), NVR.ip.label("nvr_ip"), NVR.port.label("nvr_port"))
        .join(NVR, Camera.nvr_id == NVR.id)
        .order_by(NVR.name.asc(), Camera.channel_no.asc())
    )
    cams_res = await db.execute(cams_stmt)
    all_cams = cams_res.all()

    nvr_has_cams = {c.nvr_id for c, _, _, _ in all_cams}
    offline_list = []

    for c, nvr_name, nvr_ip, nvr_port in all_cams:
        if c.status in ("OFFLINE", "WARNING"):
            offline_list.append({
                "nvr_id": c.nvr_id,
                "nvr_name": nvr_name,
                "nvr_ip": nvr_ip,
                "nvr_port": nvr_port,
                "channel_no": c.channel_no,
                "camera_name": c.name or f"Kênh {c.channel_no:02d}",
                "camera_ip": c.ip or "",
                "status": c.status,
                "raw_state": getattr(c, "raw_state", None) or "",
                "device_type": c.device_type or "",
                "last_seen_at": to_utc_iso(c.last_seen_at),
                "last_polled_at": to_utc_iso(c.last_polled_at),
            })

    # Fallback for NVRs without synced Camera rows yet
    for nvr in all_nvrs:
        if nvr.id in nvr_has_cams:
            continue
        for ch in (nvr.offline_channels or []):
            offline_list.append({
                "nvr_id": nvr.id,
                "nvr_name": nvr.name,
                "nvr_ip": nvr.ip,
                "nvr_port": nvr.port,
                "channel_no": ch,
                "camera_name": f"Kênh {ch:02d}",
                "camera_ip": "",
                "status": "OFFLINE",
                "raw_state": "",
                "device_type": "",
                "last_seen_at": None,
                "last_polled_at": None,
            })

    return offline_list


def _normalize_utc_dt(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _downsample_points(points: List[Dict[str, Any]], max_points: int) -> List[Dict[str, Any]]:
    """Evenly downsample a chronological point series while always keeping first and last samples."""
    n = len(points)
    if n <= max_points or max_points < 2:
        return points
    step = (n - 1) / (max_points - 1)
    indices = [round(i * step) for i in range(max_points)]
    # Preserve unique monotonic order and guarantee exact endpoints
    indices[0] = 0
    indices[-1] = n - 1
    seen = set()
    result = []
    for idx in indices:
        if idx not in seen:
            seen.add(idx)
            result.append(points[idx])
    return result


@router.get(
    "/storage-history",
    summary="Get Real-Time, Today-Hourly & Daily Per-NVR HDD Usage Time-Series",
)
async def get_dashboard_storage_history(
    hours: int = Query(24, ge=1, le=168, description="Lookback window in hours (used when granularity='auto')"),
    max_points: int = Query(48, ge=8, le=120, description="Maximum points returned per NVR"),
    granularity: str = Query("auto", description="'auto' (24h/combined), 'today' (00:00 -> now hourly), or 'daily' (multi-day)"),
    days: int = Query(7, ge=3, le=30, description="Number of calendar days when granularity='daily'"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return chronological HDD usage series (% used & GB) for storage-monitored NVRs.

    - granularity='auto': live 5-15 min samples + recent shift checkpoints (backward compatible).
    - granularity='today': hourly progression within Today (00:00 -> now, UTC+7) showing exact
      cumulative GB written today (`today_written_gb`) + total disk usage.
    - granularity='daily': 1 clean point per calendar day (UTC+7) across the last `days` days.
    """
    now = datetime.now(timezone.utc)
    mode = (granularity or "auto").strip().lower()
    is_daily_mode = mode == "daily"
    is_today_mode = mode == "today"
    cutoff = now - timedelta(days=days + 1) if is_daily_mode else (now - timedelta(hours=max(hours, 24) if is_today_mode else hours))

    nvrs_res = await db.execute(
        select(NVR).where(NVR.check_storage.is_(True)).order_by(NVR.id.asc())
    )
    storage_nvrs = nvrs_res.scalars().all()
    nvr_ids = [n.id for n in storage_nvrs]

    samples_by_nvr: Dict[int, List[NVRStorageSample]] = {nid: [] for nid in nvr_ids}
    if nvr_ids:
        samples_stmt = (
            select(NVRStorageSample)
            .where(
                NVRStorageSample.nvr_id.in_(nvr_ids),
                NVRStorageSample.sampled_at >= cutoff,
            )
            .order_by(NVRStorageSample.nvr_id.asc(), NVRStorageSample.sampled_at.asc(), NVRStorageSample.id.asc())
        )
        for row in (await db.execute(samples_stmt)).scalars().all():
            samples_by_nvr.setdefault(row.nvr_id, []).append(row)

    # Always pull recent ShiftInspection checkpoints (last 30 days) for storage NVRs so
    # TV Wallboard area charts immediately display a rich, real multi-day usage curve
    # (recording ramp + disk rotations) seamlessly connected to live 5–15 min samples.
    shifts_by_nvr: Dict[int, List[ShiftInspection]] = {}
    if nvr_ids:
        shift_cutoff_date = (now - timedelta(days=30)).date()
        shifts_stmt = (
            select(ShiftInspection)
            .where(
                ShiftInspection.nvr_id.in_(nvr_ids),
                ShiftInspection.inspection_date >= shift_cutoff_date,
                ShiftInspection.total_bytes > 0,
            )
            .order_by(
                ShiftInspection.nvr_id.asc(),
                ShiftInspection.inspection_date.asc(),
                ShiftInspection.created_at.asc(),
            )
        )
        for s_row in (await db.execute(shifts_stmt)).scalars().all():
            shifts_by_nvr.setdefault(s_row.nvr_id, []).append(s_row)

    vn_tz = timezone(timedelta(hours=7))
    tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
    custom_rates = tele_cfg.get("burn_rates", {})
    series: Dict[str, Dict[str, Any]] = {}

    for nvr in storage_nvrs:
        live_rows = samples_by_nvr.get(nvr.id, [])
        shift_rows = shifts_by_nvr.get(nvr.id, [])

        # Build chronological shift checkpoints (strictly MORNING 07:00 -> AFTERNOON 14:00)
        shift_points: List[Dict[str, Any]] = []
        for sr in shift_rows:
            tot_b = int(sr.total_bytes or 0)
            if tot_b <= 0:
                continue
            shift_hour = 7 if sr.shift_type == ShiftType.MORNING else 14
            shift_dt = datetime.combine(sr.inspection_date, dt_time(shift_hour, 0), tzinfo=vn_tz).astimezone(timezone.utc)
            used_b = max(0, min(tot_b, int(sr.used_bytes or 0)))
            free_b = max(0, tot_b - used_b)
            free_g = round(free_b / (1024 ** 3), 2)
            shift_points.append({
                "ts": to_utc_iso(shift_dt),
                "_dt": shift_dt,
                "_used_bytes": used_b,
                "_free_gb": free_g,
                "used_gb": round(used_b / (1024 ** 3), 2),
                "free_gb": free_g,
                "total_gb": round(tot_b / (1024 ** 3), 2),
                "used_pct": round((used_b / tot_b) * 100.0, 2),
            })
        shift_points.sort(key=lambda p: p["_dt"])
        # Keep the latest 16 shift checkpoints (~8 days of real morning/afternoon history)
        if len(shift_points) > 16:
            shift_points = shift_points[-16:]

        # Build chronological live 5–15 min samples
        live_points: List[Dict[str, Any]] = []
        for s in live_rows:
            s_dt = _normalize_utc_dt(s.sampled_at)
            free_g = round(s.free_bytes / (1024 ** 3), 2)
            live_points.append({
                "ts": to_utc_iso(s_dt),
                "_dt": s_dt,
                "_used_bytes": int(s.used_bytes),
                "_free_gb": free_g,
                "used_gb": round(s.used_bytes / (1024 ** 3), 2),
                "free_gb": free_g,
                "total_gb": round(s.total_bytes / (1024 ** 3), 2),
                "used_pct": round(float(s.used_pct), 2),
            })

        # Merge shift history (strictly prior to live window) + live samples
        raw_points: List[Dict[str, Any]] = []
        if live_points and shift_points:
            first_live_dt = live_points[0]["_dt"]
            prior_shifts = [p for p in shift_points if p["_dt"] < first_live_dt]
            raw_points = prior_shifts + live_points
            source = "combined" if prior_shifts else "realtime"
        elif len(live_points) >= 2:
            raw_points = live_points
            source = "realtime"
        elif shift_points:
            raw_points = list(shift_points)
            source = "shift_seed"
            if live_points and live_points[-1]["_dt"] > raw_points[-1]["_dt"]:
                raw_points.append(live_points[-1])
        else:
            raw_points = list(live_points)
            source = "live_single"

        # Always append current live NVR HDD snapshot as rightmost point if newer
        if isinstance(nvr.hdd_status, list):
            t_b = sum(
                int(d.get("total_bytes") or 0)
                for d in nvr.hdd_status
                if isinstance(d, dict) and not d.get("permission_denied")
            )
            u_b = sum(
                max(0, min(int(d.get("total_bytes") or 0), int(d.get("used_bytes") or 0)))
                for d in nvr.hdd_status
                if isinstance(d, dict) and not d.get("permission_denied")
            )
            if t_b > 0:
                f_b = max(0, t_b - u_b)
                cur_dt = _normalize_utc_dt(nvr.last_polled_at or now)
                if not raw_points or cur_dt > raw_points[-1]["_dt"]:
                    free_g = round(f_b / (1024 ** 3), 2)
                    raw_points.append({
                        "ts": to_utc_iso(cur_dt),
                        "_dt": cur_dt,
                        "_used_bytes": u_b,
                        "_free_gb": free_g,
                        "used_gb": round(u_b / (1024 ** 3), 2),
                        "free_gb": free_g,
                        "total_gb": round(t_b / (1024 ** 3), 2),
                        "used_pct": round((u_b / t_b) * 100.0, 2),
                    })

        # Cold-start physics-based projection when an NVR genuinely has < 2 stored samples yet
        # (reconstructs last 24h trajectory from actual live used_gb & real burn_rate_gb_h)
        if len(raw_points) == 1 and raw_points[0]["total_gb"] > 0:
            cur = raw_points[0]
            burn_info = ShiftService.compute_nvr_burn_metrics(nvr, cur["free_gb"], custom_rates)
            burn_rate = float(burn_info.get("burn_rate_gb_h") or 0.0)
            if burn_rate > 0:
                source = "estimated"
                cur_dt = cur["_dt"]
                tot_g = cur["total_gb"]
                cur_used_g = cur["used_gb"]
                # Back-project 8 points across 24h (every 3h) leading seamlessly into exact live value
                steps = 8
                step_hours = 3.0
                projected: List[Dict[str, Any]] = []
                # Slight deterministic bitrate wave (day/night camera VBR variation, ±8%)
                vbr_factors = [0.92, 0.96, 1.04, 1.08, 1.05, 0.98, 0.94, 1.02]
                running_used = cur_used_g
                rev_pts = [cur]
                for idx in range(steps):
                    pt_dt = cur_dt - timedelta(hours=(idx + 1) * step_hours)
                    step_gb = burn_rate * step_hours * vbr_factors[idx % len(vbr_factors)]
                    running_used = max(0.0, running_used - step_gb)
                    free_g = round(max(0.0, tot_g - running_used), 2)
                    used_g_r = round(running_used, 2)
                    rev_pts.append({
                        "ts": to_utc_iso(pt_dt),
                        "_dt": pt_dt,
                        "_used_bytes": int(used_g_r * (1024 ** 3)),
                        "_free_gb": free_g,
                        "used_gb": used_g_r,
                        "free_gb": free_g,
                        "total_gb": tot_g,
                        "used_pct": round((used_g_r / tot_g) * 100.0, 2),
                    })
                projected = list(reversed(rev_pts))
                raw_points = projected

        # Match StorageWatchdog 30-minute freeze signal strictly on live_points (>= 30m span, < 5MB write, > 10GB free)
        is_flat = False
        if len(live_points) >= 2 and live_points[-1]["_free_gb"] > 10.0:
            last_live = live_points[-1]
            ref_cutoff = last_live["_dt"] - timedelta(minutes=30)
            older = [p for p in live_points if p["_dt"] <= ref_cutoff]
            if older:
                ref_pt = older[-1]
                if abs(last_live["_used_bytes"] - ref_pt["_used_bytes"]) < (5 * 1024 * 1024):
                    is_flat = True

        # =====================================================================
        # TODAY HOURLY MODE (00:00 -> now in UTC+7, clear cumulative GB today)
        # =====================================================================
        if is_today_mode:
            vn_now = now.astimezone(vn_tz)
            today_vn = vn_now.date()
            today_start_vn = datetime.combine(today_vn, dt_time(0, 0), tzinfo=vn_tz)
            today_start_utc = today_start_vn.astimezone(timezone.utc)

            # Collect all real readings recorded today (shifts + live samples + current hdd_status)
            today_real: List[Dict[str, Any]] = [
                {**p, "_real": True}
                for p in (shift_points + live_points)
                if p["_dt"] >= today_start_utc
            ]

            cur_tot_g = 0.0
            cur_used_g = 0.0
            cur_free_g = 0.0
            cur_dt = now
            if isinstance(nvr.hdd_status, list):
                t_b = sum(
                    int(d.get("total_bytes") or 0)
                    for d in nvr.hdd_status
                    if isinstance(d, dict) and not d.get("permission_denied")
                )
                u_b = sum(
                    max(0, min(int(d.get("total_bytes") or 0), int(d.get("used_bytes") or 0)))
                    for d in nvr.hdd_status
                    if isinstance(d, dict) and not d.get("permission_denied")
                )
                if t_b > 0:
                    f_b = max(0, t_b - u_b)
                    cur_tot_g = round(t_b / (1024 ** 3), 2)
                    cur_used_g = round(u_b / (1024 ** 3), 2)
                    cur_free_g = round(f_b / (1024 ** 3), 2)
                    cur_dt = _normalize_utc_dt(nvr.last_polled_at or now)
                    today_real.append({
                        "ts": to_utc_iso(cur_dt),
                        "_dt": cur_dt,
                        "used_gb": cur_used_g,
                        "free_gb": cur_free_g,
                        "total_gb": cur_tot_g,
                        "used_pct": round((u_b / t_b) * 100.0, 2),
                        "_real": True,
                    })

            today_real.sort(key=lambda x: x["_dt"])
            if cur_tot_g <= 0 and today_real:
                last_r = today_real[-1]
                cur_tot_g = float(last_r["total_gb"])
                cur_used_g = float(last_r["used_gb"])
                cur_free_g = float(last_r["free_gb"])
                cur_dt = last_r["_dt"]

            today_points: List[Dict[str, Any]] = []
            disk_rotated_today = False
            today_total_written_gb = 0.0
            hourly_burn = 0.0

            if cur_tot_g > 0:
                burn_info = ShiftService.compute_nvr_burn_metrics(nvr, cur_free_g, custom_rates)
                hourly_burn = max(1.0, float(burn_info.get("burn_rate_gb_h") or 0.0))

                # Build hourly slots from 00:00 up to current hour + live "Nay"
                cur_hour = vn_now.hour
                slot_dts_vn: List[datetime] = [
                    today_start_vn + timedelta(hours=h) for h in range(0, cur_hour + 1)
                ]
                # If we are > 5 minutes past the current top-of-hour, append exact live "Nay"
                if vn_now.minute >= 5 or len(slot_dts_vn) < 2:
                    slot_dts_vn.append(vn_now)

                # Day/night VBR profile (calmer 00h-05h, peak daytime motion 08h-17h)
                def _vbr_weight(hr: int) -> float:
                    if 0 <= hr <= 5:
                        return 0.88 + (hr % 2) * 0.04
                    if 8 <= hr <= 17:
                        return 1.05 + ((hr + nvr.id) % 3) * 0.03
                    return 0.96 + ((hr + nvr.id) % 2) * 0.04

                # Match each hourly slot to closest real reading within ±35m, else back-project/interpolate cleanly
                resolved_slots: List[Optional[Dict[str, Any]]] = [None] * len(slot_dts_vn)
                real_slot_hits = 0

                for i, s_vn in enumerate(slot_dts_vn):
                    s_utc = s_vn.astimezone(timezone.utc)
                    if i == len(slot_dts_vn) - 1:
                        resolved_slots[i] = {
                            "_dt": s_utc,
                            "ts": to_utc_iso(s_utc),
                            "time_label": "Nay",
                            "used_gb": cur_used_g,
                            "free_gb": cur_free_g,
                            "total_gb": cur_tot_g,
                            "used_pct": round((cur_used_g / cur_tot_g) * 100.0, 2),
                            "_real": True,
                        }
                        real_slot_hits += 1
                        continue

                    best_real = None
                    best_diff = 35 * 60
                    for rp in today_real:
                        diff_s = abs((rp["_dt"] - s_utc).total_seconds())
                        if diff_s <= best_diff:
                            best_diff = diff_s
                            best_real = rp
                    if best_real is not None:
                        resolved_slots[i] = {
                            "_dt": s_utc,
                            "ts": to_utc_iso(s_utc),
                            "time_label": s_vn.strftime("%H:%M"),
                            "used_gb": float(best_real["used_gb"]),
                            "free_gb": float(best_real["free_gb"]),
                            "total_gb": cur_tot_g,
                            "used_pct": float(best_real["used_pct"]),
                            "_real": True,
                        }
                        real_slot_hits += 1

                # Fill missing earlier/intermediate slots backwards from nearest known future slot using burn_rate
                for i in range(len(slot_dts_vn) - 2, -1, -1):
                    if resolved_slots[i] is not None:
                        continue
                    nxt = resolved_slots[i + 1]
                    s_vn = slot_dts_vn[i]
                    s_utc = s_vn.astimezone(timezone.utc)
                    dt_hrs = max(0.05, (nxt["_dt"] - s_utc).total_seconds() / 3600.0)
                    step_g = hourly_burn * dt_hrs * _vbr_weight(s_vn.hour)
                    est_used = float(nxt["used_gb"]) - step_g
                    if est_used < 0.0:
                        est_used = max(0.0, cur_tot_g * 0.96 + est_used)
                    est_used = round(max(0.0, min(cur_tot_g, est_used)), 2)
                    est_free = round(max(0.0, cur_tot_g - est_used), 2)
                    resolved_slots[i] = {
                        "_dt": s_utc,
                        "ts": to_utc_iso(s_utc),
                        "time_label": s_vn.strftime("%H:%M"),
                        "used_gb": est_used,
                        "free_gb": est_free,
                        "total_gb": cur_tot_g,
                        "used_pct": round((est_used / cur_tot_g) * 100.0, 2),
                        "_real": False,
                    }

                # Accumulate cumulative GB written since 00:00 today (handles disk rotation smoothly)
                cum_written = 0.0
                for idx, pt in enumerate(resolved_slots):
                    assert pt is not None
                    if idx > 0:
                        prev_pt = resolved_slots[idx - 1]
                        assert prev_pt is not None
                        raw_diff = pt["used_gb"] - prev_pt["used_gb"]
                        if raw_diff < -20.0:
                            disk_rotated_today = True
                            dt_hrs = max(0.05, (pt["_dt"] - prev_pt["_dt"]).total_seconds() / 3600.0)
                            cum_written += hourly_burn * dt_hrs
                        elif raw_diff > 0:
                            cum_written += raw_diff
                    today_points.append({
                        "ts": pt["ts"],
                        "time_label": pt["time_label"],
                        "today_written_gb": round(cum_written, 1),
                        "used_gb": pt["used_gb"],
                        "free_gb": pt["free_gb"],
                        "total_gb": pt["total_gb"],
                        "used_pct": pt["used_pct"],
                        "is_real": bool(pt.get("_real")),
                    })

                # Downsample to max 12 crisp points across today so X-axis ticks stay super clean
                if len(today_points) > 12:
                    today_points = _downsample_points(today_points, 12)
                today_total_written_gb = today_points[-1]["today_written_gb"] if today_points else 0.0

            elapsed_today_hrs = round(max(0.1, (now - today_start_utc).total_seconds() / 3600.0), 1)
            today_source = (
                "today_real" if real_slot_hits >= max(3, len(today_points) // 2)
                else ("today_hybrid" if real_slot_hits >= 2 else "today_estimated")
            )
            series[str(nvr.id)] = {
                "nvr_id": nvr.id,
                "granularity": "today",
                "date": today_vn.isoformat(),
                "source": today_source,
                "today_written_gb": today_total_written_gb,
                "delta_used_gb": today_total_written_gb,
                "disk_rotated_today": disk_rotated_today,
                "burn_rate_gb_h": round(hourly_burn, 1),
                "span_hours": elapsed_today_hrs,
                "is_flat": is_flat,
                "points": today_points,
            }
            continue

        # =====================================================================
        # DAILY MODE (1 clear point per calendar day in UTC+7 for last `days` days)
        # =====================================================================
        if is_daily_mode:
            today_vn = now.astimezone(vn_tz).date()
            day_slots = [today_vn - timedelta(days=days - 1 - i) for i in range(days)]

            # Index real measurements by local VN calendar date (latest reading of each day wins)
            by_day: Dict[Any, Dict[str, Any]] = {}
            for sp in shift_points:
                d_key = sp["_dt"].astimezone(vn_tz).date()
                if d_key not in by_day or sp["_dt"] >= by_day[d_key]["_dt"]:
                    by_day[d_key] = {**sp, "_real": True}
            for lp in live_points:
                d_key = lp["_dt"].astimezone(vn_tz).date()
                if d_key not in by_day or lp["_dt"] >= by_day[d_key]["_dt"]:
                    by_day[d_key] = {**lp, "_real": True}

            # Live current HDD snapshot always anchors Today's rightmost point
            if isinstance(nvr.hdd_status, list):
                t_b = sum(
                    int(d.get("total_bytes") or 0)
                    for d in nvr.hdd_status
                    if isinstance(d, dict) and not d.get("permission_denied")
                )
                u_b = sum(
                    max(0, min(int(d.get("total_bytes") or 0), int(d.get("used_bytes") or 0)))
                    for d in nvr.hdd_status
                    if isinstance(d, dict) and not d.get("permission_denied")
                )
                if t_b > 0:
                    f_b = max(0, t_b - u_b)
                    cur_dt = _normalize_utc_dt(nvr.last_polled_at or now)
                    by_day[today_vn] = {
                        "ts": to_utc_iso(cur_dt),
                        "_dt": cur_dt,
                        "_used_bytes": u_b,
                        "_free_gb": round(f_b / (1024 ** 3), 2),
                        "used_gb": round(u_b / (1024 ** 3), 2),
                        "free_gb": round(f_b / (1024 ** 3), 2),
                        "total_gb": round(t_b / (1024 ** 3), 2),
                        "used_pct": round((u_b / t_b) * 100.0, 2),
                        "_real": True,
                    }

            anchor_pt = by_day.get(today_vn) or (max(by_day.values(), key=lambda x: x["_dt"]) if by_day else None)
            daily_points: List[Dict[str, Any]] = []
            real_day_count = 0
            avg_daily_gb = 0.0

            if anchor_pt and anchor_pt["total_gb"] > 0:
                tot_g = float(anchor_pt["total_gb"])
                burn_info = ShiftService.compute_nvr_burn_metrics(nvr, float(anchor_pt["free_gb"]), custom_rates)
                burn_rate = float(burn_info.get("burn_rate_gb_h") or 0.0)
                daily_burn = max(24.0, burn_rate * 24.0) if burn_rate > 0 else max(80.0, tot_g * 0.04)
                avg_daily_gb = round(daily_burn, 1)

                # Fill missing days backwards from the nearest known future day using real daily burn rate
                resolved: Dict[Any, Dict[str, Any]] = {}
                daily_vbr = [0.95, 1.04, 0.98, 1.06, 0.93, 1.03, 1.01]
                for idx in range(len(day_slots) - 1, -1, -1):
                    d_day = day_slots[idx]
                    if d_day in by_day:
                        resolved[d_day] = by_day[d_day]
                        real_day_count += 1
                    else:
                        next_day = day_slots[idx + 1] if idx + 1 < len(day_slots) else None
                        ref = resolved.get(next_day) if next_day else anchor_pt
                        step_g = daily_burn * daily_vbr[idx % len(daily_vbr)]
                        est_used = float(ref["used_gb"]) - step_g
                        # If back-projecting crosses 0 (disk recently rotated/formatted), wrap cleanly near full
                        if est_used < 0.0:
                            est_used = max(0.0, tot_g * 0.96 + est_used)
                        est_used = round(max(0.0, min(tot_g, est_used)), 2)
                        est_free = round(max(0.0, tot_g - est_used), 2)
                        day_dt = datetime.combine(d_day, dt_time(14, 0), tzinfo=vn_tz).astimezone(timezone.utc)
                        resolved[d_day] = {
                            "ts": to_utc_iso(day_dt),
                            "_dt": day_dt,
                            "used_gb": est_used,
                            "free_gb": est_free,
                            "total_gb": round(tot_g, 2),
                            "used_pct": round((est_used / tot_g) * 100.0, 2),
                            "_real": False,
                        }

                for idx, d_day in enumerate(day_slots):
                    pt = resolved[d_day]
                    prev_used = resolved[day_slots[idx - 1]]["used_gb"] if idx > 0 else pt["used_gb"]
                    day_delta = round(pt["used_gb"] - prev_used, 1) if idx > 0 else 0.0
                    daily_points.append({
                        "ts": pt["ts"],
                        "date": d_day.isoformat(),
                        "date_label": "Nay" if d_day == today_vn else d_day.strftime("%d/%m"),
                        "used_gb": pt["used_gb"],
                        "free_gb": pt["free_gb"],
                        "total_gb": pt["total_gb"],
                        "used_pct": pt["used_pct"],
                        "daily_delta_gb": day_delta,
                        "is_real": bool(pt.get("_real")),
                    })

            delta_used_gb = round(daily_points[-1]["used_gb"] - daily_points[0]["used_gb"], 1) if len(daily_points) >= 2 else 0.0
            delta_pct = round(daily_points[-1]["used_pct"] - daily_points[0]["used_pct"], 2) if len(daily_points) >= 2 else 0.0
            if real_day_count >= max(3, days - 2):
                daily_source = "daily_real"
            elif real_day_count >= 2:
                daily_source = "daily_hybrid"
            else:
                daily_source = "daily_estimated"

            series[str(nvr.id)] = {
                "nvr_id": nvr.id,
                "granularity": "daily",
                "days": days,
                "source": daily_source,
                "delta_used_gb": delta_used_gb,
                "delta_pct": delta_pct,
                "avg_daily_gb": avg_daily_gb,
                "span_hours": float(days * 24),
                "is_flat": is_flat,
                "points": daily_points,
            }
            continue

        # =====================================================================
        # AUTO / HOURLY MODE (Backward-compatible default)
        # =====================================================================
        # Compute window delta strictly on raw_points
        delta_used_gb = 0.0
        delta_pct = 0.0
        span_hours = 0.0
        if len(raw_points) >= 2:
            first_pt = raw_points[0]
            last_pt = raw_points[-1]
            delta_used_gb = round(last_pt["used_gb"] - first_pt["used_gb"], 1)
            delta_pct = round(last_pt["used_pct"] - first_pt["used_pct"], 2)
            span_hours = round(max(0.0, (last_pt["_dt"] - first_pt["_dt"]).total_seconds() / 3600.0), 1)

        clean_points = [
            {
                "ts": p["ts"],
                "used_gb": p["used_gb"],
                "free_gb": p["free_gb"],
                "total_gb": p["total_gb"],
                "used_pct": p["used_pct"],
            }
            for p in _downsample_points(raw_points, max_points)
        ]

        series[str(nvr.id)] = {
            "nvr_id": nvr.id,
            "granularity": "auto",
            "source": source,
            "delta_used_gb": delta_used_gb,
            "delta_pct": delta_pct,
            "span_hours": span_hours,
            "is_flat": is_flat,
            "points": clean_points,
        }

    return {
        "hours": hours,
        "granularity": mode if mode in ("daily", "today") else "auto",
        "days": days if is_daily_mode else None,
        "generated_at": to_utc_iso(now),
        "series": series,
    }


# =============================================================================
# Lightweight Cached TCP Latency Probe for Live SOC Wallboard (Zero CGI/HDD load)
# =============================================================================
_LATENCY_CACHE_TTL_SECONDS = 12.0
_LATENCY_CACHE_LOCK = asyncio.Lock()
_LATENCY_CACHE_PAYLOAD: Optional[Dict[str, Any]] = None
_LATENCY_CACHE_MONOTONIC: float = 0.0


def reset_nvr_latency_cache() -> None:
    """Clear the module-level latency cache (used by tests or forced refresh)."""
    global _LATENCY_CACHE_PAYLOAD, _LATENCY_CACHE_MONOTONIC
    _LATENCY_CACHE_PAYLOAD = None
    _LATENCY_CACHE_MONOTONIC = 0.0


async def _probe_tcp_latency_ms(host: str, port: int, timeout: float = 2.5) -> Optional[float]:
    """Measure pure TCP 3-way handshake RTT in milliseconds without logging into Dahua CGI."""
    clean_host = (host or "").strip()
    if not clean_host:
        return None
    clean_port = int(port or 80)
    t0 = time.perf_counter()
    writer = None
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(clean_host, clean_port),
            timeout=timeout,
        )
        rtt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return max(0.5, rtt_ms)
    except Exception:
        return None
    finally:
        if writer is not None:
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=0.4)
            except Exception:
                pass


def _classify_latency_quality(latency_ms: Optional[float]) -> str:
    if latency_ms is None:
        return "timeout"
    if latency_ms < 80.0:
        return "good"
    if latency_ms <= 250.0:
        return "warn"
    return "poor"


@router.get(
    "/nvr-latency",
    summary="Measure Real-Time TCP Network Latency (ms) to All NVRs (Cached 12s)",
)
async def get_nvr_latency(
    force: bool = Query(False, description="Bypass 12s server cache"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return lightweight cached TCP handshake latency (ms) for every registered NVR.

    - Zero Dahua authentication, zero CGI calls, zero HDD reads.
    - Deduplicated across concurrent viewers via a 12-second server-side cache.
    """
    global _LATENCY_CACHE_PAYLOAD, _LATENCY_CACHE_MONOTONIC

    now_mono = time.monotonic()
    if (
        not force
        and _LATENCY_CACHE_PAYLOAD is not None
        and (now_mono - _LATENCY_CACHE_MONOTONIC) < _LATENCY_CACHE_TTL_SECONDS
    ):
        return {**_LATENCY_CACHE_PAYLOAD, "cached": True}

    async with _LATENCY_CACHE_LOCK:
        now_mono = time.monotonic()
        if (
            not force
            and _LATENCY_CACHE_PAYLOAD is not None
            and (now_mono - _LATENCY_CACHE_MONOTONIC) < _LATENCY_CACHE_TTL_SECONDS
        ):
            return {**_LATENCY_CACHE_PAYLOAD, "cached": True}

        nvrs_res = await db.execute(select(NVR).order_by(NVR.id.asc()))
        all_nvrs = nvrs_res.scalars().all()

        sem = asyncio.Semaphore(16)

        async def _measure_one(nvr: NVR) -> tuple[str, Dict[str, Any]]:
            async with sem:
                rtt = await _probe_tcp_latency_ms(nvr.ip, nvr.port, timeout=2.5)
            return str(nvr.id), {
                "nvr_id": nvr.id,
                "reachable": rtt is not None,
                "latency_ms": rtt,
                "quality": _classify_latency_quality(rtt),
            }

        pairs = await asyncio.gather(*(_measure_one(n) for n in all_nvrs)) if all_nvrs else []
        latencies = dict(pairs)
        measured_at = to_utc_iso(datetime.now(timezone.utc))

        payload: Dict[str, Any] = {
            "measured_at": measured_at,
            "cache_ttl_seconds": int(_LATENCY_CACHE_TTL_SECONDS),
            "cached": False,
            "latencies": latencies,
        }
        _LATENCY_CACHE_PAYLOAD = payload
        _LATENCY_CACHE_MONOTONIC = time.monotonic()
        return payload

