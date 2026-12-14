from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.dependencies import get_db, require_manager_or_above
from src.core.exceptions import EntityNotFoundError
from src.models.camera import Camera
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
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
        "created_at": event.created_at.isoformat() if event.created_at else None,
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
                "last_seen_at": c.last_seen_at.isoformat() if c.last_seen_at else None,
                "last_polled_at": c.last_polled_at.isoformat() if c.last_polled_at else None,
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

