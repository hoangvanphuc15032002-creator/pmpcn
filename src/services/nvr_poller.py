import asyncio
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_async_session
from src.integrations.dahua_client import DahuaClient, DahuaPollResult
from src.integrations.telegram_client import telegram_client
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.models.nvr_storage_sample import NVRStorageSample
from src.services.camera_monitor import (
    build_dahua_client,
    sync_camera_channels_to_db,
)
from src.services.event_stream import event_stream_manager

logger = logging.getLogger(__name__)

STORAGE_SAMPLE_RETENTION_HOURS = 48
STORAGE_SAMPLE_DEDUP_SECONDS = 45
_STORAGE_SAMPLE_PRUNE_INTERVAL_SEC = 1800
_last_storage_sample_prune_mono: float = 0.0


def _ensure_utc(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def record_nvr_storage_sample(
    db: AsyncSession,
    nvr_id: int,
    hdd_status: List[Dict[str, Any]],
    sampled_at: Optional[datetime] = None,
    force_prune: bool = False,
) -> Optional[NVRStorageSample]:
    """Persist a lightweight HDD usage sample for real-time 24h Wallboard area charts."""
    global _last_storage_sample_prune_mono
    if not isinstance(hdd_status, list) or not hdd_status:
        return None

    total_bytes = 0
    used_bytes = 0
    for d in hdd_status:
        if not isinstance(d, dict) or d.get("permission_denied"):
            continue
        t_b = int(d.get("total_bytes") or 0)
        u_b = int(d.get("used_bytes") or 0)
        if t_b > 0:
            total_bytes += t_b
            used_bytes += max(0, min(t_b, u_b))

    if total_bytes <= 0:
        return None

    free_bytes = max(0, total_bytes - used_bytes)
    used_pct = round((used_bytes / total_bytes) * 100.0, 2)
    ts = _ensure_utc(sampled_at)

    latest_stmt = (
        select(NVRStorageSample)
        .where(NVRStorageSample.nvr_id == nvr_id)
        .order_by(NVRStorageSample.sampled_at.desc(), NVRStorageSample.id.desc())
        .limit(1)
    )
    latest = (await db.execute(latest_stmt)).scalar_one_or_none()
    if latest is not None:
        latest_ts = _ensure_utc(latest.sampled_at)
        if abs((ts - latest_ts).total_seconds()) < STORAGE_SAMPLE_DEDUP_SECONDS:
            latest.sampled_at = ts
            latest.total_bytes = total_bytes
            latest.used_bytes = used_bytes
            latest.free_bytes = free_bytes
            latest.used_pct = used_pct
            sample = latest
        else:
            sample = NVRStorageSample(
                nvr_id=nvr_id,
                sampled_at=ts,
                total_bytes=total_bytes,
                used_bytes=used_bytes,
                free_bytes=free_bytes,
                used_pct=used_pct,
            )
            db.add(sample)
    else:
        sample = NVRStorageSample(
            nvr_id=nvr_id,
            sampled_at=ts,
            total_bytes=total_bytes,
            used_bytes=used_bytes,
            free_bytes=free_bytes,
            used_pct=used_pct,
        )
        db.add(sample)

    now_mono = time.monotonic()
    if force_prune or (now_mono - _last_storage_sample_prune_mono) >= _STORAGE_SAMPLE_PRUNE_INTERVAL_SEC:
        _last_storage_sample_prune_mono = now_mono
        cutoff = ts - timedelta(hours=STORAGE_SAMPLE_RETENTION_HOURS)
        await db.execute(
            delete(NVRStorageSample)
            .where(NVRStorageSample.sampled_at < cutoff)
            .execution_options(synchronize_session=False)
        )

    return sample


def build_storage_permission_entry(status_code: Optional[int], error_message: str) -> Dict[str, Any]:
    """Build structured HDD placeholder marker when NVR denies storage CGI access (e.g. HTTP 403)."""
    code = status_code or 403
    return {
        "id": "storage_permission_error",
        "device_name": f"HDD (HTTP {code})",
        "path": "Không đủ quyền đọc ổ cứng",
        "operation": f"HTTP {code}",
        "state": "PermissionDenied",
        "status_code": code,
        "status_text": error_message,
        "error_message": error_message,
        "permission_denied": True,
        "is_error": False,
        "total_bytes": 0,
        "used_bytes": 0,
        "free_bytes": 0,
        "partitions": [],
    }


async def _apply_poll_result_to_nvr(
    db: AsyncSession,
    nvr: NVR,
    poll_result: DahuaPollResult,
    send_alerts: bool = True,
    storage_only: bool = False,
) -> None:
    """Apply poll results to NVR state, sync cameras/HDD, detect transitions, and dispatch alerts."""
    old_status = nvr.status
    old_hdd_status = list(nvr.hdd_status or [])
    old_perm_denied = any(
        isinstance(d, dict) and d.get("permission_denied") for d in old_hdd_status
    )
    old_hdd_error_ids = {
        d.get("id") for d in old_hdd_status if isinstance(d, dict) and d.get("is_error")
    }

    # =========================================================================
    # 1. Detect NVR Connectivity Transition (Online <-> Offline)
    # =========================================================================
    if not poll_result.is_online:
        if old_status != NVRStatus.OFFLINE:
            logger.warning("NVR '%s' transitioned to OFFLINE: %s", nvr.name, poll_result.error_message)
            event = EventLog(
                nvr_id=nvr.id,
                event_type=EventType.NVR_OFFLINE,
                severity=EventSeverity.CRITICAL,
                message=f"NVR '{nvr.name}' ({nvr.ip}:{nvr.port}) is unreachable: {poll_result.error_message}",
                details={"ip": nvr.ip, "port": nvr.port, "error": poll_result.error_message},
            )
            db.add(event)

            if send_alerts:
                await telegram_client.send_nvr_offline_alert(
                    nvr_name=nvr.name,
                    ip=nvr.ip,
                    port=nvr.port,
                    location=nvr.location,
                    error_detail=poll_result.error_message,
                )
        if not storage_only and poll_result.camera_error:
            nvr.last_camera_error = poll_result.camera_error
            nvr.last_camera_scan_at = poll_result.polled_at
    else:
        if old_status == NVRStatus.OFFLINE:
            logger.info("NVR '%s' transitioned back to ONLINE", nvr.name)
            event = EventLog(
                nvr_id=nvr.id,
                event_type=EventType.NVR_ONLINE,
                severity=EventSeverity.INFO,
                message=f"NVR '{nvr.name}' ({nvr.ip}:{nvr.port}) has recovered and is back online.",
                details={"ip": nvr.ip, "port": nvr.port},
                is_resolved=True,
            )
            db.add(event)

            if send_alerts:
                await telegram_client.send_nvr_restored_alert(
                    nvr_name=nvr.name,
                    ip=nvr.ip,
                    port=nvr.port,
                    location=nvr.location,
                )

        # Auto-populate NVR model from getSystemInfo if not manually specified
        detected_model = (poll_result.device_info or {}).get("deviceType") or (poll_result.device_info or {}).get("machineName")
        if detected_model and not getattr(nvr, "model", None):
            nvr.model = str(detected_model).strip()[:100]

        # =====================================================================
        # 2. Detect HDD State Transitions (only when check_storage is enabled)
        # =====================================================================
        if getattr(nvr, "check_storage", True):
            current_hdd_errors = poll_result.hdd_errors
            current_hdd_error_ids = {d.get("id") for d in current_hdd_errors}

            newly_failed_disks = [d for d in current_hdd_errors if d.get("id") not in old_hdd_error_ids]
            if newly_failed_disks:
                logger.critical("HDD failure detected on NVR '%s': %s", nvr.name, newly_failed_disks)
                event = EventLog(
                    nvr_id=nvr.id,
                    event_type=EventType.HDD_ERROR,
                    severity=EventSeverity.CRITICAL,
                    message=f"Storage error on NVR '{nvr.name}': {len(current_hdd_errors)} drive(s) degraded.",
                    details={"failed_disks": current_hdd_errors},
                )
                db.add(event)

                if send_alerts:
                    await telegram_client.send_hdd_error_alert(
                        nvr_name=nvr.name,
                        ip=nvr.ip,
                        errors=current_hdd_errors,
                        location=nvr.location,
                    )
            elif old_hdd_error_ids and not current_hdd_error_ids:
                logger.info("HDD issues resolved on NVR '%s'", nvr.name)
                event = EventLog(
                    nvr_id=nvr.id,
                    event_type=EventType.HDD_NORMAL,
                    severity=EventSeverity.INFO,
                    message=f"Storage status returned to normal on NVR '{nvr.name}'.",
                    details={},
                    is_resolved=True,
                )
                db.add(event)

    # =========================================================================
    # 3. Update NVR HDD Entity State
    # =========================================================================
    check_storage_enabled = getattr(nvr, "check_storage", True)
    nvr.status = poll_result.status
    nvr.last_polled_at = poll_result.polled_at

    if check_storage_enabled:
        if poll_result.hdd_status:
            nvr.hdd_status = poll_result.hdd_status
            if poll_result.is_online and not poll_result.storage_error:
                await record_nvr_storage_sample(
                    db=db,
                    nvr_id=nvr.id,
                    hdd_status=poll_result.hdd_status,
                    sampled_at=poll_result.polled_at,
                )
        elif poll_result.is_online and poll_result.storage_error:
            nvr.hdd_status = [
                build_storage_permission_entry(
                    poll_result.storage_status_code,
                    poll_result.storage_error,
                )
            ]
            if nvr.status == NVRStatus.ONLINE:
                nvr.status = NVRStatus.WARNING
            if not old_perm_denied:
                db.add(
                    EventLog(
                        nvr_id=nvr.id,
                        event_type=EventType.HDD_ERROR,
                        severity=EventSeverity.WARNING,
                        message=f"Không thể đọc dung lượng ổ cứng trên đầu ghi '{nvr.name}': {poll_result.storage_error}.",
                        details={
                            "status_code": poll_result.storage_status_code,
                            "error": poll_result.storage_error,
                            "permission_denied": True,
                            "source": "nvr_poller",
                        },
                    )
                )
        elif poll_result.is_online and not poll_result.storage_timed_out and not nvr.hdd_status:
            nvr.hdd_status = [{
                "id": "dev_0",
                "path": "/dev/sda",
                "state": "Normal",
                "is_error": False,
                "total_bytes": 0,
                "used_bytes": 0,
            }]

    # =========================================================================
    # 4. Authoritative Camera Sync (when full poll requested & camera scan succeeded)
    # =========================================================================
    if not storage_only and poll_result.is_online:
        if poll_result.cameras_scanned:
            await sync_camera_channels_to_db(
                db=db,
                nvr=nvr,
                channels=poll_result.cameras,
                scanned_at=poll_result.polled_at,
                used_protocol=poll_result.used_protocol,
                used_scheme=poll_result.used_scheme,
                latency_ms=poll_result.latency_ms,
                send_alerts=send_alerts,
                source_name="nvr_poller",
            )
        elif poll_result.camera_error:
            nvr.last_camera_error = poll_result.camera_error
            nvr.last_camera_scan_at = poll_result.polled_at
            if nvr.status == NVRStatus.ONLINE:
                nvr.status = NVRStatus.WARNING

    has_storage_issue = check_storage_enabled and bool(nvr.storage_error or poll_result.storage_timed_out)
    if (nvr.offline_channels or has_storage_issue) and nvr.status == NVRStatus.ONLINE:
        nvr.status = NVRStatus.WARNING

    # =========================================================================
    # 5. Evaluate Storage Watchdog (30-min freeze, CGI timeout, erratic writes)
    # =========================================================================
    from src.services.storage_watchdog import storage_watchdog
    if check_storage_enabled:
        await storage_watchdog.evaluate_nvr_poll(
            db=db,
            nvr=nvr,
            poll_result=poll_result,
            send_alerts=send_alerts,
        )
    else:
        storage_watchdog.clear_nvr(nvr.id)


async def poll_single_nvr(
    *args: Any,
    db: Optional[AsyncSession] = None,
    nvr: Optional[NVR] = None,
    send_alerts: bool = True,
    storage_only: bool = False,
    refresh_meta: bool = False,
    timeout_seconds: Optional[int] = None,
) -> DahuaPollResult:
    """Poll a single Dahua NVR (storage-only or full storage + RPC2/CGI camera sync)."""
    if len(args) == 2:
        db, nvr = args[0], args[1]
    elif len(args) == 1:
        if isinstance(args[0], int):
            if db is None:
                raise ValueError("Database session 'db' is required when passing nvr_id")
            nvr = await db.get(NVR, args[0])
            if nvr is None:
                raise ValueError(f"NVR ID={args[0]} not found")
        elif db is None:
            db = args[0]
        else:
            nvr = args[0]

    if db is None or nvr is None:
        raise ValueError("Both 'db' session and 'nvr' are required")

    check_storage_enabled = getattr(nvr, "check_storage", True)
    logger.info(
        "Starting %s poll for NVR ID %d: '%s' (%s:%d, check_storage=%s)",
        "storage-only" if storage_only else ("camera-only" if not check_storage_enabled else "full"),
        nvr.id,
        nvr.name,
        nvr.ip,
        nvr.port,
        check_storage_enabled,
    )

    if not check_storage_enabled:
        if storage_only:
            effective_status = nvr.status if nvr.status != NVRStatus.UNKNOWN else NVRStatus.ONLINE
            return DahuaPollResult(
                is_online=effective_status != NVRStatus.OFFLINE,
                status=effective_status,
            )

        client = build_dahua_client(nvr, timeout_seconds=timeout_seconds)
        scan_res = await client.scan_cameras(refresh_meta=refresh_meta)
        offline_chs = [
            int(c["channel_no"])
            for c in (scan_res.channels or [])
            if str(c.get("status") or "").upper() == "OFFLINE"
        ]
        if not scan_res.is_online:
            nvr_st = NVRStatus.OFFLINE if scan_res.nvr_status == "offline" else NVRStatus.WARNING
        elif offline_chs:
            nvr_st = NVRStatus.WARNING
        else:
            nvr_st = NVRStatus.ONLINE

        poll_result = DahuaPollResult(
            is_online=scan_res.is_online,
            status=nvr_st,
            channel_count=int(scan_res.summary.get("configured", 0)),
            offline_channels=offline_chs,
            cameras=scan_res.channels,
            cameras_scanned=scan_res.is_online,
            used_protocol=scan_res.used_protocol,
            used_scheme=scan_res.used_scheme,
            latency_ms=scan_res.latency_ms,
            camera_error=scan_res.error_message,
            error_message=scan_res.error_message if not scan_res.is_online else None,
            polled_at=scan_res.scanned_at,
        )
        await _apply_poll_result_to_nvr(
            db=db,
            nvr=nvr,
            poll_result=poll_result,
            send_alerts=send_alerts,
            storage_only=False,
        )
        if poll_result.cameras_scanned:
            await event_stream_manager.broadcast({
                "type": "camera_scan_updated",
                "scope": "single",
                "nvr_id": nvr.id,
                "nvr_name": nvr.name,
                "timestamp": poll_result.polled_at.isoformat(),
            })
        return poll_result

    client = build_dahua_client(nvr, timeout_seconds=timeout_seconds)

    poll_result = await (
        client.poll_storage_only()
        if storage_only
        else client.poll_all(refresh_meta=refresh_meta)
    )
    await _apply_poll_result_to_nvr(
        db=db,
        nvr=nvr,
        poll_result=poll_result,
        send_alerts=send_alerts,
        storage_only=storage_only,
    )

    if not storage_only and poll_result.cameras_scanned:
        await event_stream_manager.broadcast({
            "type": "camera_scan_updated",
            "scope": "single",
            "nvr_id": nvr.id,
            "nvr_name": nvr.name,
            "timestamp": poll_result.polled_at.isoformat(),
        })

    return poll_result


async def poll_all_nvrs_storage(
    db: Optional[AsyncSession] = None,
    send_alerts: bool = True,
) -> Dict[str, Any]:
    """Poll HDD storage and connectivity concurrently for all NVRs without modifying camera states."""
    logger.info("Starting bulk HDD storage refresh across all NVRs...")
    semaphore = asyncio.Semaphore(settings.NVR_MAX_CONCURRENT_POLLS)

    async def _run_with_session(session: AsyncSession) -> Dict[str, Any]:
        stmt = select(NVR).order_by(NVR.id.asc())
        all_nvrs = list((await session.execute(stmt)).scalars().all())
        if not all_nvrs:
            return {
                "success": True,
                "total_nvrs": 0,
                "online": 0,
                "offline": 0,
                "hdd_errors": 0,
                "skipped_storage_count": 0,
                "results": [],
                "message": "Chưa có đầu ghi NVR nào trong hệ thống.",
            }

        nvrs = [n for n in all_nvrs if getattr(n, "check_storage", True)]
        skipped_nvrs = [n for n in all_nvrs if not getattr(n, "check_storage", True)]

        if not nvrs:
            return {
                "success": True,
                "total_nvrs": 0,
                "online": 0,
                "offline": 0,
                "hdd_errors": 0,
                "storage_ok_count": 0,
                "skipped_storage_count": len(skipped_nvrs),
                "permission_denied_count": 0,
                "permission_denied_nvrs": [],
                "results": [],
                "message": f"Tất cả {len(skipped_nvrs)} đầu ghi đang tắt kiểm tra dung lượng (chỉ giám sát Camera).",
            }

        async def _probe_one(device: NVR) -> DahuaPollResult:
            async with semaphore:
                client = build_dahua_client(device)
                return await client.poll_storage_only()

        poll_results = await asyncio.gather(*[_probe_one(d) for d in nvrs])

        online_count = 0
        offline_count = 0
        hdd_error_count = 0
        storage_ok_count = 0
        perm_denied_nvrs: List[str] = []
        per_nvr_summary: List[Dict[str, Any]] = []

        for nvr_dev, res in zip(nvrs, poll_results):
            await _apply_poll_result_to_nvr(
                db=session,
                nvr=nvr_dev,
                poll_result=res,
                send_alerts=send_alerts,
                storage_only=True,
            )
            if res.is_online:
                online_count += 1
            else:
                offline_count += 1
            hdd_error_count += len(res.hdd_errors)

            nvr_storage_err = res.storage_error or nvr_dev.storage_error
            if nvr_storage_err:
                perm_denied_nvrs.append(nvr_dev.name)
            elif res.is_online and res.hdd_status:
                storage_ok_count += 1

            total_b = sum(int(d.get("total_bytes") or 0) for d in (nvr_dev.hdd_status or []) if isinstance(d, dict))
            used_b = sum(int(d.get("used_bytes") or 0) for d in (nvr_dev.hdd_status or []) if isinstance(d, dict))
            free_gb = round(max(0, total_b - used_b) / (1024 ** 3), 2)
            per_nvr_summary.append({
                "nvr_id": nvr_dev.id,
                "nvr_name": nvr_dev.name,
                "is_online": res.is_online,
                "status": nvr_dev.status.value,
                "free_gb": free_gb,
                "hdd_errors": len(res.hdd_errors),
                "storage_status_code": res.storage_status_code,
                "storage_error": nvr_storage_err,
            })

        await session.commit()
        skipped_note = (
            f" (bỏ qua {len(skipped_nvrs)} ĐG chỉ giám sát Camera)"
            if skipped_nvrs
            else ""
        )
        if perm_denied_nvrs:
            summary_msg = (
                f"Đã quét {len(nvrs)} đầu ghi{skipped_note}: {storage_ok_count}/{len(nvrs)} đọc được dung lượng; "
                f"{len(perm_denied_nvrs)} đầu ghi lỗi HTTP 403 (Thiếu quyền đọc ổ cứng): {', '.join(perm_denied_nvrs)}."
            )
        else:
            summary_msg = f"Đã làm mới dung lượng ổ cứng {online_count}/{len(nvrs)} đầu ghi thành công{skipped_note}!"

        return {
            "success": True,
            "total_nvrs": len(nvrs),
            "online": online_count,
            "offline": offline_count,
            "hdd_errors": hdd_error_count,
            "storage_ok_count": storage_ok_count,
            "skipped_storage_count": len(skipped_nvrs),
            "permission_denied_count": len(perm_denied_nvrs),
            "permission_denied_nvrs": perm_denied_nvrs,
            "results": per_nvr_summary,
            "message": summary_msg,
        }

    if db is not None:
        return await _run_with_session(db)

    async with get_async_session() as session:
        return await _run_with_session(session)


async def poll_all_nvrs(ctx: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Poll all configured active NVRs concurrently for storage and camera health (arq cron worker)."""
    storage_res = await poll_all_nvrs_storage(db=None, send_alerts=True)
    from src.services.camera_monitor import scan_all_nvrs_cameras
    await scan_all_nvrs_cameras(db=None, refresh_meta=False, send_alerts=True, record_history=True, is_background=True)
    return storage_res
