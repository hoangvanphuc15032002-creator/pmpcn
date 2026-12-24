import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_async_session
from src.core.security import decrypt_secret
from src.core.time_utils import ensure_utc, to_utc_iso
from src.integrations.dahua_client import (
    CameraScanResult,
    DahuaClient,
    status_to_label,
    summarize_channels,
)
from src.integrations.telegram_client import telegram_client
from src.models.camera import Camera
from src.models.camera_scan_history import CameraScanHistory
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.services.event_stream import event_stream_manager
from src.services.system_settings_service import SystemSettingsService

logger = logging.getLogger(__name__)

MAX_SCAN_HISTORY_ROWS = 200
BACKGROUND_HISTORY_HEARTBEAT_SECONDS = 1800  # Save heartbeat history at least every 30 min even if all OK


def build_dahua_client(
    nvr: NVR,
    timeout_seconds: Optional[int] = None,
) -> DahuaClient:
    """Construct a DahuaClient configured with all persisted NVR protocol/scheme fields."""
    return DahuaClient(
        ip=nvr.ip,
        port=nvr.port,
        username=nvr.username,
        password=decrypt_secret(nvr.password),
        timeout_seconds=timeout_seconds or settings.NVR_REQUEST_TIMEOUT_SECONDS,
        scheme=getattr(nvr, "scheme", "http") or "http",
        protocol=getattr(nvr, "protocol", "auto") or "auto",
        total_channels=getattr(nvr, "total_channels", 32) or 32,
        nvr_id=nvr.id,
    )


def _status_sort_rank(status: str) -> int:
    return {
        "OFFLINE": 0,
        "WARNING": 1,
        "ONLINE": 2,
        "DISABLED": 3,
        "UNASSIGNED": 4,
    }.get((status or "").upper(), 9)


def _serialize_camera_item(nvr: NVR, cam: Camera) -> Dict[str, Any]:
    st = (cam.status or "UNASSIGNED").upper()
    return {
        "id": cam.id,
        "nvr_id": nvr.id,
        "nvr_name": nvr.name,
        "nvr_ip": nvr.ip,
        "nvr_port": nvr.port,
        "nvr_scheme": getattr(nvr, "scheme", "http") or "http",
        "nvr_status": nvr.status.value if isinstance(nvr.status, NVRStatus) else str(nvr.status),
        "channel_no": cam.channel_no,
        "name": cam.name or f"Camera {cam.channel_no:02d}",
        "camera_ip": cam.ip or "",
        "device_type": cam.device_type or "",
        "vendor": getattr(cam, "vendor", None) or "",
        "status": st,
        "status_label": status_to_label(st, getattr(cam, "raw_state", None)),
        "raw_state": getattr(cam, "raw_state", None) or "",
        "is_online": bool(cam.is_online),
        "is_enabled": bool(cam.is_enabled),
        "last_seen_at": to_utc_iso(cam.last_seen_at),
        "last_polled_at": to_utc_iso(cam.last_polled_at),
    }


def _summarize_nvr_for_history(nvr_card: Dict[str, Any]) -> Dict[str, Any]:
    channels = nvr_card.get("channels") or []
    active_cams = [
        {
            "channel": c["channel_no"],
            "name": c["name"],
            "camera_ip": c.get("camera_ip", ""),
            "status": c["status"],
            "status_label": c.get("status_label", ""),
            "raw_state": c.get("raw_state", ""),
        }
        for c in channels
        if c.get("status") in ("ONLINE", "OFFLINE", "WARNING")
    ]
    offline_cams = [c for c in active_cams if c["status"] in ("OFFLINE", "WARNING")]
    return {
        "nvr_id": nvr_card["nvr_id"],
        "name": nvr_card["name"],
        "ip": nvr_card["ip"],
        "port": nvr_card["port"],
        "nvr_status": nvr_card["nvr_status"],
        "error": nvr_card.get("error"),
        "used_protocol": nvr_card.get("used_protocol"),
        "latency_ms": nvr_card.get("latency_ms") or 0,
        "online": int(nvr_card.get("online", 0)),
        "offline": int(nvr_card.get("offline", 0)),
        "warning": int(nvr_card.get("warning", 0)),
        "empty": int(nvr_card.get("empty", 0)) + int(nvr_card.get("disabled", 0)),
        "cameras": active_cams,
        "offline_cameras": offline_cams,
    }


async def sync_camera_channels_to_db(
    db: AsyncSession,
    nvr: NVR,
    channels: List[Dict[str, Any]],
    scanned_at: datetime,
    used_protocol: Optional[str] = None,
    used_scheme: Optional[str] = None,
    latency_ms: Optional[int] = None,
    send_alerts: bool = True,
    source_name: str = "camera_poller",
) -> Tuple[List[int], List[int]]:
    """Persist live RPC2/CGI camera states to DB, detect Online<->Offline transitions, log & alert.

    Returns:
        (newly_offline_channels, newly_restored_channels)
    """
    cam_stmt = select(Camera).where(Camera.nvr_id == nvr.id)
    existing_cams = {c.channel_no: c for c in (await db.execute(cam_stmt)).scalars().all()}
    had_existing_cams = len(existing_cams) > 0

    old_offline_set = set(nvr.offline_channels or [])
    for ch_no, existing in existing_cams.items():
        if existing.status == "OFFLINE":
            old_offline_set.add(ch_no)

    new_offline_set = set()
    configured_count = 0
    cam_meta_by_ch: Dict[int, Dict[str, str]] = {}
    scanned_ch_nos = set()

    for cam_data in channels:
        ch_no = int(cam_data["channel_no"])
        scanned_ch_nos.add(ch_no)
        st = str(cam_data.get("status") or "UNASSIGNED").upper()
        is_online = st == "ONLINE"
        raw_state = str(cam_data.get("raw_state") or "")
        cam_name = str(cam_data.get("name") or f"Camera {ch_no:02d}")
        cam_ip = str(cam_data.get("ip") or "")

        if st in ("ONLINE", "OFFLINE", "WARNING"):
            configured_count += 1
        if st == "OFFLINE":
            new_offline_set.add(ch_no)

        cam_meta_by_ch[ch_no] = {"name": cam_name, "ip": cam_ip, "raw_state": raw_state}

        cam = existing_cams.get(ch_no)
        if not cam:
            cam = Camera(
                nvr_id=nvr.id,
                channel_no=ch_no,
                slot_idx=cam_data.get("slot_idx", ch_no - 1),
                name=cam_name,
                ip=cam_ip,
                device_type=cam_data.get("device_type", "") or None,
                vendor=cam_data.get("vendor", "") or None,
                serial_no=cam_data.get("serial_no", "") or None,
                mac=cam_data.get("mac", "") or None,
                http_port=int(cam_data.get("http_port", 80) or 80),
                rtsp_port=int(cam_data.get("rtsp_port", 554) or 554),
                status=st,
                raw_state=raw_state or None,
                is_online=is_online,
                is_enabled=bool(cam_data.get("is_enabled", st != "DISABLED")),
                last_seen_at=scanned_at if is_online else None,
                last_polled_at=scanned_at,
            )
            db.add(cam)
        else:
            cam.slot_idx = cam_data.get("slot_idx", ch_no - 1)
            cam.name = cam_name
            cam.ip = cam_ip
            if cam_data.get("device_type"):
                cam.device_type = cam_data["device_type"]
            if cam_data.get("vendor"):
                cam.vendor = cam_data["vendor"]
            if cam_data.get("serial_no"):
                cam.serial_no = cam_data["serial_no"]
            if cam_data.get("mac"):
                cam.mac = cam_data["mac"]
            cam.http_port = int(cam_data.get("http_port", cam.http_port or 80) or 80)
            cam.rtsp_port = int(cam_data.get("rtsp_port", cam.rtsp_port or 554) or 554)
            cam.is_enabled = bool(cam_data.get("is_enabled", st != "DISABLED"))
            cam.status = st
            cam.raw_state = raw_state or cam.raw_state
            cam.is_online = is_online
            cam.last_polled_at = scanned_at
            if is_online:
                cam.last_seen_at = scanned_at

    # Remove stale slots beyond current NVR total channels if reduced
    for stale_ch, stale_cam in existing_cams.items():
        if stale_ch not in scanned_ch_nos:
            await db.delete(stale_cam)

    # Update NVR authoritative camera metadata (ALWAYS overwrite offline_channels even when empty!)
    sorted_offline = sorted(new_offline_set)
    nvr.offline_channels = sorted_offline
    nvr.channel_count = configured_count
    if len(channels) > (nvr.total_channels or 32):
        nvr.total_channels = len(channels)
    if used_protocol:
        nvr.used_protocol = used_protocol
    if used_scheme in ("http", "https"):
        nvr.scheme = used_scheme
    nvr.last_camera_scan_at = scanned_at
    if latency_ms is not None:
        nvr.last_scan_latency_ms = latency_ms
    nvr.last_camera_error = None

    # Update NVR status cleanly based on HDD (if enabled) + camera health
    check_storage_enabled = getattr(nvr, "check_storage", True)
    has_hdd_err = check_storage_enabled and any(isinstance(d, dict) and d.get("is_error") for d in (nvr.hdd_status or []))
    has_perm_denied = check_storage_enabled and any(isinstance(d, dict) and d.get("permission_denied") for d in (nvr.hdd_status or []))
    if has_hdd_err:
        nvr.status = NVRStatus.ERROR
    elif sorted_offline or has_perm_denied:
        nvr.status = NVRStatus.WARNING
    else:
        nvr.status = NVRStatus.ONLINE

    # Only emit transitions if we already had baseline camera records (avoid initial-seed alert storm)
    fresh_losses = sorted(new_offline_set - old_offline_set) if had_existing_cams else []
    restored = sorted(old_offline_set - new_offline_set) if had_existing_cams else []

    # Resolve open VIDEO_LOSS events for any channel that is now ONLINE/restored
    if restored:
        open_ev_stmt = select(EventLog).where(
            EventLog.nvr_id == nvr.id,
            EventLog.event_type == EventType.VIDEO_LOSS,
            EventLog.is_resolved == False,
        )
        open_evs = (await db.execute(open_ev_stmt)).scalars().all()
        restored_set = set(restored)
        for open_ev in open_evs:
            det = open_ev.details or {}
            ev_ch = det.get("channel_no")
            ev_chs = det.get("channels") or []
            if (ev_ch in restored_set) or (ev_chs and set(ev_chs).issubset(restored_set)):
                open_ev.is_resolved = True

    if fresh_losses or restored:
        tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
        can_send_telegram = bool(
            send_alerts and tele_cfg.get("enabled") and tele_cfg.get("camera_alerts", True)
        )
        proto_tag = f"{source_name}:{used_protocol}" if used_protocol else source_name
        src_label = f"Quét trạng thái camera ({used_protocol or 'Dahua'})"

        # Consolidate Telegram notifications into 1 alert when >3 channels transition together
        # (prevents Telegram HTTP 429 rate-limit storms during PoE switch/power outages)
        loss_batch_threshold = 3
        loss_batch_sent: Optional[bool] = None
        if can_send_telegram and len(fresh_losses) > loss_batch_threshold:
            try:
                loss_batch_sent = await telegram_client.send_video_loss_alert(
                    nvr_name=nvr.name,
                    ip=f"{nvr.ip}:{nvr.port}",
                    offline_channels=fresh_losses,
                    location=nvr.location,
                    camera_name=f"{len(fresh_losses)} camera mất tín hiệu đồng loạt",
                    source_label=src_label,
                    bot_token=tele_cfg.get("bot_token"),
                    chat_id=tele_cfg.get("chat_id"),
                )
            except Exception as exc:
                loss_batch_sent = False
                logger.warning("Telegram batched camera offline alert failed on NVR '%s': %s", nvr.name, exc)

        for ch in fresh_losses:
            meta = cam_meta_by_ch.get(ch, {})
            cam_name = meta.get("name") or f"Camera {ch:02d}"
            cam_ip = meta.get("ip") or ""
            tele_sent = False
            if loss_batch_sent is not None:
                tele_sent = loss_batch_sent
            elif can_send_telegram:
                try:
                    tele_sent = await telegram_client.send_video_loss_alert(
                        nvr_name=nvr.name,
                        ip=f"{nvr.ip}:{nvr.port}",
                        offline_channels=[ch],
                        location=nvr.location,
                        camera_name=cam_name,
                        camera_ip=cam_ip or None,
                        source_label=src_label,
                        bot_token=tele_cfg.get("bot_token"),
                        chat_id=tele_cfg.get("chat_id"),
                    )
                except Exception as exc:
                    logger.warning("Telegram camera offline alert failed on NVR '%s' CH%02d: %s", nvr.name, ch, exc)

            db.add(
                EventLog(
                    nvr_id=nvr.id,
                    event_type=EventType.VIDEO_LOSS,
                    severity=EventSeverity.WARNING,
                    message=f"Mất tín hiệu camera kênh {ch:02d} ({cam_name}) trên đầu ghi '{nvr.name}'.",
                    details={
                        "channel_no": ch,
                        "channels": [ch],
                        "camera_name": cam_name,
                        "ip": cam_ip,
                        "raw_state": meta.get("raw_state", "Unconnect"),
                        "source": proto_tag,
                        "telegram_sent": tele_sent,
                    },
                    is_resolved=False,
                )
            )

        restore_batch_sent: Optional[bool] = None
        if can_send_telegram and len(restored) > loss_batch_threshold:
            try:
                restore_batch_sent = await telegram_client.send_video_restored_alert(
                    nvr_name=nvr.name,
                    ip=f"{nvr.ip}:{nvr.port}",
                    restored_channels=restored,
                    location=nvr.location,
                    camera_name=f"{len(restored)} camera đã khôi phục đồng loạt",
                    source_label=src_label,
                    bot_token=tele_cfg.get("bot_token"),
                    chat_id=tele_cfg.get("chat_id"),
                )
            except Exception as exc:
                restore_batch_sent = False
                logger.warning("Telegram batched camera restore alert failed on NVR '%s': %s", nvr.name, exc)

        for ch in restored:
            meta = cam_meta_by_ch.get(ch, {})
            cam_name = meta.get("name") or f"Camera {ch:02d}"
            cam_ip = meta.get("ip") or ""
            tele_sent = False
            if restore_batch_sent is not None:
                tele_sent = restore_batch_sent
            elif can_send_telegram:
                try:
                    tele_sent = await telegram_client.send_video_restored_alert(
                        nvr_name=nvr.name,
                        ip=f"{nvr.ip}:{nvr.port}",
                        restored_channels=[ch],
                        location=nvr.location,
                        camera_name=cam_name,
                        camera_ip=cam_ip or None,
                        source_label=src_label,
                        bot_token=tele_cfg.get("bot_token"),
                        chat_id=tele_cfg.get("chat_id"),
                    )
                except Exception as exc:
                    logger.warning("Telegram camera restore alert failed on NVR '%s' CH%02d: %s", nvr.name, ch, exc)

            db.add(
                EventLog(
                    nvr_id=nvr.id,
                    event_type=EventType.VIDEO_RESTORED,
                    severity=EventSeverity.INFO,
                    message=f"Tín hiệu camera kênh {ch:02d} ({cam_name}) trên đầu ghi '{nvr.name}' đã khôi phục.",
                    details={
                        "channel_no": ch,
                        "channels": [ch],
                        "camera_name": cam_name,
                        "ip": cam_ip,
                        "raw_state": meta.get("raw_state", "Connected"),
                        "source": proto_tag,
                        "telegram_sent": tele_sent,
                    },
                    is_resolved=True,
                )
            )

    return fresh_losses, restored


async def _apply_camera_scan_result(
    db: AsyncSession,
    nvr: NVR,
    scan_res: CameraScanResult,
    send_alerts: bool = True,
) -> Tuple[List[int], List[int]]:
    """Apply a standalone CameraScanResult to NVR and Camera rows without spamming camera losses if NVR is down."""
    if not scan_res.is_online:
        nvr.last_camera_scan_at = scan_res.scanned_at
        nvr.last_scan_latency_ms = scan_res.latency_ms
        nvr.last_camera_error = scan_res.error_message
        if scan_res.nvr_status == "offline":
            if nvr.status != NVRStatus.OFFLINE:
                nvr.status = NVRStatus.OFFLINE
                db.add(
                    EventLog(
                        nvr_id=nvr.id,
                        event_type=EventType.NVR_OFFLINE,
                        severity=EventSeverity.CRITICAL,
                        message=f"Đầu ghi '{nvr.name}' ({nvr.ip}:{nvr.port}) mất kết nối khi quét camera: {scan_res.error_message}",
                        details={"ip": nvr.ip, "port": nvr.port, "error": scan_res.error_message, "source": "camera_poller"},
                    )
                )
        elif scan_res.nvr_status in ("auth_error", "permission_denied"):
            if nvr.status == NVRStatus.ONLINE:
                nvr.status = NVRStatus.WARNING
        return [], []

    # NVR came back online from OFFLINE
    if nvr.status == NVRStatus.OFFLINE:
        db.add(
            EventLog(
                nvr_id=nvr.id,
                event_type=EventType.NVR_ONLINE,
                severity=EventSeverity.INFO,
                message=f"Đầu ghi '{nvr.name}' ({nvr.ip}:{nvr.port}) đã kết nối lại.",
                details={"ip": nvr.ip, "port": nvr.port, "source": "camera_poller"},
                is_resolved=True,
            )
        )

    return await sync_camera_channels_to_db(
        db=db,
        nvr=nvr,
        channels=scan_res.channels,
        scanned_at=scan_res.scanned_at,
        used_protocol=scan_res.used_protocol,
        used_scheme=scan_res.used_scheme,
        latency_ms=scan_res.latency_ms,
        send_alerts=send_alerts,
        source_name="camera_poller",
    )


async def _prune_scan_history(db: AsyncSession) -> None:
    """Keep only the most recent MAX_SCAN_HISTORY_ROWS scan history rows."""
    keep_ids_stmt = (
        select(CameraScanHistory.id)
        .order_by(CameraScanHistory.scanned_at.desc(), CameraScanHistory.id.desc())
        .limit(MAX_SCAN_HISTORY_ROWS)
    )
    keep_ids = list((await db.execute(keep_ids_stmt)).scalars().all())
    if len(keep_ids) >= MAX_SCAN_HISTORY_ROWS:
        await db.execute(delete(CameraScanHistory).where(CameraScanHistory.id.notin_(keep_ids)))


async def _record_scan_history(
    db: AsyncSession,
    scan_type: str,
    nvr_cards: List[Dict[str, Any]],
    duration_ms: int,
    scanned_at: datetime,
    single_nvr_id: Optional[int] = None,
) -> CameraScanHistory:
    nvrs_snap = [_summarize_nvr_for_history(card) for card in nvr_cards]
    has_issues = any(
        n["offline"] > 0 or n["warning"] > 0 or n["nvr_status"] == NVRStatus.OFFLINE.value or bool(n.get("error"))
        for n in nvrs_snap
    )
    nvr_online = sum(1 for n in nvrs_snap if n["nvr_status"] != NVRStatus.OFFLINE.value and not n.get("error"))
    entry = CameraScanHistory(
        scan_type=scan_type,
        nvr_id=single_nvr_id,
        scanned_at=scanned_at,
        duration_ms=duration_ms,
        has_issues=has_issues,
        nvr_total=len(nvrs_snap),
        nvr_online=nvr_online,
        nvr_offline=len(nvrs_snap) - nvr_online,
        cameras_online=sum(n["online"] for n in nvrs_snap),
        cameras_offline=sum(n["offline"] for n in nvrs_snap),
        cameras_warning=sum(n["warning"] for n in nvrs_snap),
        cameras_inactive=sum(n["empty"] for n in nvrs_snap),
        snapshot=nvrs_snap,
    )
    db.add(entry)
    await db.flush()
    await _prune_scan_history(db)
    return entry


async def build_camera_overview(
    db: AsyncSession,
    nvr_id: Optional[int] = None,
    status_filter: Optional[str] = None,
    search: Optional[str] = None,
    duration_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Read authoritative camera monitoring overview from DB across all NVRs."""
    nvrs_stmt = select(NVR).order_by(NVR.id.asc())
    nvrs = list((await db.execute(nvrs_stmt)).scalars().all())

    cams_stmt = select(Camera).order_by(Camera.nvr_id.asc(), Camera.channel_no.asc())
    all_cams = list((await db.execute(cams_stmt)).scalars().all())
    cams_by_nvr: Dict[int, List[Camera]] = {}
    for cam in all_cams:
        cams_by_nvr.setdefault(cam.nvr_id, []).append(cam)

    tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
    poll_interval = int(tele_cfg.get("camera_poll_interval_seconds", settings.CAMERA_POLL_INTERVAL_SECONDS))

    nvr_cards: List[Dict[str, Any]] = []
    flat_cameras: List[Dict[str, Any]] = []
    latest_scan_at: Optional[datetime] = None

    totals = {
        "nvr_total": len(nvrs),
        "nvr_online": 0,
        "nvr_offline": 0,
        "nvr_warning": 0,
        "total_slots": 0,
        "configured": 0,
        "online": 0,
        "offline": 0,
        "warning": 0,
        "disabled": 0,
        "empty": 0,
        "uptime_percentage": 0.0,
    }

    q = (search or "").strip().lower()
    st_filter = (status_filter or "").strip().lower()

    for nvr in nvrs:
        nvr_cams = cams_by_nvr.get(nvr.id, [])
        serialized_cams = [_serialize_camera_item(nvr, c) for c in nvr_cams]
        summary = summarize_channels(serialized_cams)
        if not serialized_cams:
            summary["total_slots"] = getattr(nvr, "total_channels", 32) or 32

        scan_ts = ensure_utc(getattr(nvr, "last_camera_scan_at", None) or nvr.last_polled_at)
        if scan_ts and (latest_scan_at is None or scan_ts > latest_scan_at):
            latest_scan_at = scan_ts

        nvr_st_val = nvr.status.value if isinstance(nvr.status, NVRStatus) else str(nvr.status)
        if nvr_st_val == NVRStatus.OFFLINE.value:
            totals["nvr_offline"] += 1
        elif nvr_st_val == NVRStatus.ONLINE.value:
            totals["nvr_online"] += 1
        else:
            totals["nvr_online"] += 1
            totals["nvr_warning"] += 1

        totals["total_slots"] += summary["total_slots"]
        totals["configured"] += summary["configured"]
        totals["online"] += summary["online"]
        totals["offline"] += summary["offline"]
        totals["warning"] += summary["warning"]
        totals["disabled"] += summary["disabled"]
        totals["empty"] += summary["empty"]

        card = {
            "nvr_id": nvr.id,
            "name": nvr.name,
            "ip": nvr.ip,
            "port": nvr.port,
            "scheme": getattr(nvr, "scheme", "http") or "http",
            "protocol": getattr(nvr, "protocol", "auto") or "auto",
            "model": getattr(nvr, "model", None),
            "location": nvr.location,
            "nvr_status": nvr_st_val,
            "used_protocol": getattr(nvr, "used_protocol", None),
            "latency_ms": getattr(nvr, "last_scan_latency_ms", None),
            "last_camera_scan_at": to_utc_iso(scan_ts),
            "error": getattr(nvr, "last_camera_error", None),
            "total_slots": summary["total_slots"],
            "configured": summary["configured"],
            "online": summary["online"],
            "offline": summary["offline"],
            "warning": summary["warning"],
            "disabled": summary["disabled"],
            "empty": summary["empty"],
            "channels": serialized_cams,
        }
        nvr_cards.append(card)

        if nvr_id is not None and nvr.id != nvr_id:
            continue

        for c in serialized_cams:
            cst = c["status"]
            if st_filter == "configured" and cst not in ("ONLINE", "OFFLINE", "WARNING"):
                continue
            elif st_filter == "offline" and cst not in ("OFFLINE", "WARNING"):
                continue
            elif st_filter == "online" and cst != "ONLINE":
                continue
            elif st_filter == "inactive" and cst not in ("UNASSIGNED", "DISABLED"):
                continue
            elif st_filter in ("disabled", "unassigned", "warning") and cst.lower() != st_filter:
                continue

            if q:
                hay = (
                    f"{nvr.name} {nvr.ip} ch{c['channel_no']} ch{c['channel_no']:02d} "
                    f"kenh {c['channel_no']} {c['name']} {c['camera_ip']} {c['status_label']} {c['raw_state']}"
                ).lower()
                if q not in hay:
                    continue

            flat_cameras.append(c)

    if totals["configured"] > 0:
        totals["uptime_percentage"] = round((totals["online"] / totals["configured"]) * 100.0, 1)
    else:
        totals["uptime_percentage"] = 0.0

    # Sort OFFLINE first, then WARNING, ONLINE, DISABLED, UNASSIGNED; then NVR name & channel
    flat_cameras.sort(key=lambda c: (_status_sort_rank(c["status"]), c["nvr_name"].lower(), c["channel_no"]))

    return {
        "scanned_at": to_utc_iso(latest_scan_at),
        "duration_ms": duration_ms,
        "poll_interval_seconds": poll_interval,
        "totals": totals,
        "nvrs": nvr_cards,
        "cameras": flat_cameras,
    }


async def scan_single_nvr_cameras(
    db: AsyncSession,
    nvr: NVR,
    refresh_meta: bool = False,
    send_alerts: bool = True,
    record_history: bool = True,
) -> Dict[str, Any]:
    """Scan live camera statuses for a single NVR via RPC2/CGI and persist to DB."""
    client = build_dahua_client(nvr)
    scan_res = await client.scan_cameras(refresh_meta=refresh_meta)
    fresh_losses, restored = await _apply_camera_scan_result(db, nvr, scan_res, send_alerts=send_alerts)
    await db.flush()

    overview = await build_camera_overview(db, nvr_id=nvr.id, duration_ms=scan_res.latency_ms)
    nvr_card = next((c for c in overview["nvrs"] if c["nvr_id"] == nvr.id), None)

    if record_history and nvr_card:
        await _record_scan_history(
            db=db,
            scan_type="single",
            nvr_cards=[nvr_card],
            duration_ms=scan_res.latency_ms,
            scanned_at=scan_res.scanned_at,
            single_nvr_id=nvr.id,
        )

    await db.commit()

    await event_stream_manager.broadcast({
        "type": "camera_scan_updated",
        "scope": "single",
        "nvr_id": nvr.id,
        "nvr_name": nvr.name,
        "online": nvr_card["online"] if nvr_card else 0,
        "offline": nvr_card["offline"] if nvr_card else 0,
        "fresh_losses": fresh_losses,
        "restored": restored,
        "timestamp": scan_res.scanned_at.isoformat(),
    })

    return {
        "nvr": nvr_card,
        "fresh_losses": fresh_losses,
        "restored": restored,
        "totals": overview["totals"],
    }


async def scan_all_nvrs_cameras(
    db: Optional[AsyncSession] = None,
    refresh_meta: bool = False,
    send_alerts: bool = True,
    record_history: bool = True,
    is_background: bool = False,
) -> Dict[str, Any]:
    """Concurrently scan camera Online/Offline statuses across all configured NVRs."""
    started = time.monotonic()
    semaphore = asyncio.Semaphore(settings.NVR_MAX_CONCURRENT_POLLS)

    async def _run(session: AsyncSession) -> Dict[str, Any]:
        nvrs = list((await session.execute(select(NVR).order_by(NVR.id.asc()))).scalars().all())
        if not nvrs:
            return await build_camera_overview(session, duration_ms=0)

        async def _scan_one(device: NVR) -> CameraScanResult:
            async with semaphore:
                client = build_dahua_client(device)
                return await client.scan_cameras(refresh_meta=refresh_meta)

        scan_results = await asyncio.gather(*[_scan_one(d) for d in nvrs])
        total_duration_ms = int((time.monotonic() - started) * 1000)

        any_transition = False
        all_changes: List[Dict[str, Any]] = []
        for device, res in zip(nvrs, scan_results):
            losses, restores = await _apply_camera_scan_result(session, device, res, send_alerts=send_alerts)
            if losses or restores:
                any_transition = True
                all_changes.append({"nvr_id": device.id, "nvr_name": device.name, "losses": losses, "restores": restores})

        await session.flush()
        overview = await build_camera_overview(session, duration_ms=total_duration_ms)

        should_save_history = record_history
        if is_background and record_history:
            # Avoid filling DB with identical all-green background ticks; save on transitions, issues, or 30-min heartbeat
            has_issues = overview["totals"]["offline"] > 0 or overview["totals"]["nvr_offline"] > 0
            should_save_history = any_transition or has_issues or camera_monitor_service.should_write_heartbeat()

        if should_save_history:
            await _record_scan_history(
                db=session,
                scan_type="all",
                nvr_cards=overview["nvrs"],
                duration_ms=total_duration_ms,
                scanned_at=datetime.now(timezone.utc),
            )
            camera_monitor_service.mark_history_written()

        await session.commit()

        await event_stream_manager.broadcast({
            "type": "camera_scan_updated",
            "scope": "all",
            "totals": overview["totals"],
            "duration_ms": total_duration_ms,
            "changes": all_changes,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        return overview

    if db is not None:
        return await _run(db)
    async with get_async_session() as session:
        return await _run(session)


async def get_scan_history(
    db: AsyncSession,
    limit: int = 100,
    only_issues: bool = False,
    nvr_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Query stored camera scan history with optional filtering by NVR and issue-only."""
    total_stored = (await db.execute(select(func.count(CameraScanHistory.id)))).scalar() or 0
    issue_count = (
        await db.execute(select(func.count(CameraScanHistory.id)).where(CameraScanHistory.has_issues == True))
    ).scalar() or 0

    stmt = select(CameraScanHistory).order_by(CameraScanHistory.scanned_at.desc(), CameraScanHistory.id.desc())
    rows = list((await db.execute(stmt.limit(max(limit * 3, 200)))).scalars().all())

    entries: List[Dict[str, Any]] = []
    for row in rows:
        nvrs_list = list(row.snapshot or [])
        if nvr_id is not None:
            matched = [n for n in nvrs_list if n.get("nvr_id") == nvr_id]
            if not matched:
                continue
            n = matched[0]
            has_issue = (
                int(n.get("offline", 0)) > 0
                or int(n.get("warning", 0)) > 0
                or n.get("nvr_status") == NVRStatus.OFFLINE.value
                or bool(n.get("error"))
            )
            if only_issues and not has_issue:
                continue
            entries.append({
                "id": row.id,
                "scan_type": row.scan_type,
                "nvr_id": nvr_id,
                "scanned_at": to_utc_iso(row.scanned_at),
                "duration_ms": row.duration_ms,
                "has_issues": has_issue,
                "totals": {
                    "nvr_total": 1,
                    "nvr_online": 0 if n.get("nvr_status") == NVRStatus.OFFLINE.value else 1,
                    "nvr_offline": 1 if n.get("nvr_status") == NVRStatus.OFFLINE.value else 0,
                    "online": int(n.get("online", 0)),
                    "offline": int(n.get("offline", 0)) + int(n.get("warning", 0)),
                },
                "nvrs": matched,
            })
        else:
            if only_issues and not row.has_issues:
                continue
            entries.append({
                "id": row.id,
                "scan_type": row.scan_type,
                "nvr_id": row.nvr_id,
                "scanned_at": to_utc_iso(row.scanned_at),
                "duration_ms": row.duration_ms,
                "has_issues": row.has_issues,
                "totals": {
                    "nvr_total": row.nvr_total,
                    "nvr_online": row.nvr_online,
                    "nvr_offline": row.nvr_offline,
                    "online": row.cameras_online,
                    "offline": row.cameras_offline + row.cameras_warning,
                },
                "nvrs": nvrs_list,
            })

    return {
        "total_stored": total_stored,
        "total_matched": len(entries),
        "issue_count": issue_count,
        "entries": entries[: max(1, min(500, limit))],
    }


async def delete_scan_history(db: AsyncSession, ids: Optional[List[int]] = None) -> Dict[str, Any]:
    """Delete selected history IDs or clear all scan history."""
    if ids:
        res = await db.execute(delete(CameraScanHistory).where(CameraScanHistory.id.in_(ids)))
        deleted = res.rowcount or 0
    else:
        res = await db.execute(delete(CameraScanHistory))
        deleted = res.rowcount or 0
    await db.commit()
    remaining = (await db.execute(select(func.count(CameraScanHistory.id)))).scalar() or 0
    return {"deleted_count": deleted, "total_stored": remaining}


class CameraMonitorService:
    """Background periodic camera Online/Offline scanner (runs inside FastAPI lifespan)."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False
        self._last_history_ts: float = 0.0
        self._wakeup_event: Optional[asyncio.Event] = None

    def should_write_heartbeat(self) -> bool:
        return (time.monotonic() - self._last_history_ts) >= BACKGROUND_HISTORY_HEARTBEAT_SECONDS

    def mark_history_written(self) -> None:
        self._last_history_ts = time.monotonic()

    def notify_config_changed(self) -> None:
        """Wake up sleep immediately so updated camera_poll_interval_seconds takes effect."""
        if self._wakeup_event is not None:
            self._wakeup_event.set()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._wakeup_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="CameraMonitorLoop")
        logger.info(
            "CameraMonitorService STARTED (default interval: %ds).",
            settings.CAMERA_POLL_INTERVAL_SECONDS,
        )

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._wakeup_event = None
        logger.info("CameraMonitorService STOPPED.")

    async def _sleep_interruptible(self, seconds: float) -> None:
        if self._wakeup_event is None:
            await asyncio.sleep(max(1.0, seconds))
            return
        self._wakeup_event.clear()
        try:
            await asyncio.wait_for(self._wakeup_event.wait(), timeout=max(1.0, seconds))
        except asyncio.TimeoutError:
            pass

    async def _run_loop(self) -> None:
        await self._sleep_interruptible(8)
        while self._running:
            interval_sec = max(15, settings.CAMERA_POLL_INTERVAL_SECONDS)
            try:
                cfg = await SystemSettingsService.get_telegram_config()
                interval_sec = max(15, int(cfg.get("camera_poll_interval_seconds", interval_sec)))
                await scan_all_nvrs_cameras(
                    db=None,
                    refresh_meta=False,
                    send_alerts=True,
                    record_history=True,
                    is_background=True,
                )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("CameraMonitorService poll cycle error: %s", exc, exc_info=True)
            await self._sleep_interruptible(interval_sec)


camera_monitor_service = CameraMonitorService()
