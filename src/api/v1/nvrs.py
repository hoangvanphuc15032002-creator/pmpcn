import asyncio
from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import (
    get_current_user,
    get_db,
    require_admin_or_super,
    require_manager_or_above,
)
from src.core.exceptions import ConflictError, EntityNotFoundError
from src.core.security import decrypt_secret, encrypt_secret
from src.integrations.dahua_client import DahuaClient, clear_nvr_cache
from src.models.camera import Camera
from src.models.nvr import NVR, NVRStatus
from src.models.user import User
from src.schemas.camera_schema import CameraResponse, NVRCameraMatrixResponse
from src.schemas.nvr_schema import (
    NVRBulkCredentialsRequest,
    NVRCreate,
    NVRListResponse,
    NVRManualPollResponse,
    NVRResponse,
    NVRTestConnectionRequest,
    NVRUpdate,
)
from src.services.camera_monitor import (
    build_dahua_client,
    scan_all_nvrs_cameras,
    scan_single_nvr_cameras,
)
from src.services.event_stream import event_stream_manager
from src.services.nvr_poller import (
    build_storage_permission_entry,
    poll_all_nvrs_storage,
    poll_single_nvr,
)

router = APIRouter(prefix="/nvrs", tags=["NVR Management"])


def _build_matrix_response(nvr: NVR, cams: List[Camera]) -> NVRCameraMatrixResponse:
    online_count = sum(1 for c in cams if c.status == "ONLINE")
    offline_count = sum(1 for c in cams if c.status == "OFFLINE")
    warning_count = sum(1 for c in cams if c.status == "WARNING")
    disabled_count = sum(1 for c in cams if c.status == "DISABLED")
    unassigned_count = sum(1 for c in cams if c.status == "UNASSIGNED")
    total_configured = online_count + offline_count + warning_count

    return NVRCameraMatrixResponse(
        nvr_id=nvr.id,
        nvr_name=nvr.name,
        ip=nvr.ip,
        port=nvr.port,
        scheme=getattr(nvr, "scheme", "http") or "http",
        protocol=getattr(nvr, "protocol", "auto") or "auto",
        model=getattr(nvr, "model", None),
        used_protocol=getattr(nvr, "used_protocol", None),
        last_camera_scan_at=getattr(nvr, "last_camera_scan_at", None),
        last_scan_latency_ms=getattr(nvr, "last_scan_latency_ms", None),
        last_camera_error=getattr(nvr, "last_camera_error", None),
        total_slots=len(cams) if cams else (getattr(nvr, "total_channels", 32) or 32),
        total_configured=total_configured,
        online_count=online_count,
        offline_count=offline_count,
        warning_count=warning_count,
        disabled_count=disabled_count,
        unassigned_count=unassigned_count,
        channels=[CameraResponse.model_validate(c) for c in cams],
    )


@router.post(
    "/poll-all-storage",
    summary="Refresh HDD Storage Capacity Across All NVRs",
    dependencies=[Depends(require_manager_or_above)],
)
async def poll_all_nvrs_storage_endpoint(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Concurrently poll HDD storage capacity and connectivity for every configured NVR."""
    return await poll_all_nvrs_storage(db=db, send_alerts=True)


@router.post(
    "/bulk-credentials",
    summary="Bulk Update Credentials, Scheme, or Protocol Across NVRs",
    dependencies=[Depends(require_admin_or_super)],
)
async def bulk_update_nvr_credentials(
    payload: NVRBulkCredentialsRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Apply shared username/password/scheme/protocol to selected or all NVRs and optionally rescan."""
    stmt = select(NVR).order_by(NVR.id.asc())
    if payload.nvr_ids:
        stmt = stmt.where(NVR.id.in_(payload.nvr_ids))
    nvrs = list((await db.execute(stmt)).scalars().all())

    updated_count = 0
    for nvr in nvrs:
        changed = False
        if payload.username and payload.username.strip():
            nvr.username = payload.username.strip()
            changed = True
        if payload.password and len(payload.password) > 0:
            nvr.password = encrypt_secret(payload.password)
            changed = True
        if payload.scheme in ("http", "https"):
            nvr.scheme = payload.scheme
            changed = True
        if payload.protocol in ("auto", "rpc2", "cgi"):
            nvr.protocol = payload.protocol
            changed = True
        if changed:
            updated_count += 1
            clear_nvr_cache(nvr.id)

    await db.flush()
    for nvr in nvrs:
        asyncio.create_task(
            event_stream_manager.start_stream(
                nvr.id,
                nvr.name,
                nvr.ip,
                nvr.port,
                nvr.username,
                decrypt_secret(nvr.password),
                scheme=getattr(nvr, "scheme", "http") or "http",
            )
        )

    scan_overview = None
    if payload.rescan_after and updated_count > 0:
        scan_overview = await scan_all_nvrs_cameras(
            db=db,
            refresh_meta=True,
            send_alerts=False,
            record_history=True,
            is_background=False,
        )

    return {
        "success": True,
        "updated_count": updated_count,
        "message": f"Đã cập nhật cấu hình cho {updated_count} đầu ghi.",
        "scan": scan_overview,
    }


@router.get("", response_model=NVRListResponse, summary="List All NVR Devices")
async def list_nvrs(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    status_filter: Optional[NVRStatus] = Query(None, alias="status"),
    search: Optional[str] = Query(None, description="Search by name, IP, or location"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NVRListResponse:
    """Retrieve list of Dahua NVR devices with optional filtering by status and search terms."""
    stmt = select(NVR)
    count_stmt = select(func.count(NVR.id))

    if status_filter:
        stmt = stmt.where(NVR.status == status_filter)
        count_stmt = count_stmt.where(NVR.status == status_filter)

    if search:
        search_pattern = f"%{search}%"
        filter_expr = or_(
            NVR.name.ilike(search_pattern),
            NVR.ip.ilike(search_pattern),
            NVR.location.ilike(search_pattern),
            NVR.model.ilike(search_pattern),
        )
        stmt = stmt.where(filter_expr)
        count_stmt = count_stmt.where(filter_expr)

    total_count = (await db.execute(count_stmt)).scalar() or 0
    stmt = stmt.offset(skip).limit(limit).order_by(NVR.id.asc())
    result = await db.execute(stmt)
    nvrs = result.scalars().all()

    return NVRListResponse(
        total=total_count,
        items=[NVRResponse.model_validate(n) for n in nvrs],
    )


@router.post(
    "",
    response_model=NVRResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add New Dahua NVR Configuration (with Initial Camera & HDD Sync)",
    dependencies=[Depends(require_admin_or_super)],
)
async def create_nvr(
    nvr_in: NVRCreate,
    db: AsyncSession = Depends(get_db),
) -> NVRResponse:
    """Register a new Dahua NVR and immediately sync live camera statuses (RPC2/CGI) & HDD storage."""
    dup_stmt = select(NVR).where(NVR.ip == nvr_in.ip, NVR.port == nvr_in.port)
    dup_res = await db.execute(dup_stmt)
    if dup_res.scalar_one_or_none():
        raise ConflictError(f"An NVR at {nvr_in.ip}:{nvr_in.port} is already registered.")

    nvr = NVR(
        name=nvr_in.name,
        ip=nvr_in.ip,
        port=nvr_in.port,
        scheme=nvr_in.scheme,
        protocol=nvr_in.protocol,
        model=nvr_in.model,
        total_channels=nvr_in.total_channels,
        username=nvr_in.username,
        password=encrypt_secret(nvr_in.password),
        location=nvr_in.location,
        check_storage=bool(nvr_in.check_storage),
        status=NVRStatus.UNKNOWN,
        channel_count=0,
        offline_channels=[],
        hdd_status=[],
    )
    db.add(nvr)
    await db.flush()
    await db.refresh(nvr)

    # Perform immediate full initial sync (RPC2/CGI live camera status + model + HDD)
    try:
        await poll_single_nvr(
            db,
            nvr,
            send_alerts=False,
            storage_only=False,
            refresh_meta=True,
            timeout_seconds=4,
        )
        await db.flush()
        await db.refresh(nvr)
    except Exception:
        # Non-blocking if device is temporarily unreachable at registration time
        pass

    # Start real-time event listener for newly created NVR
    asyncio.create_task(
        event_stream_manager.start_stream(
            nvr.id,
            nvr.name,
            nvr.ip,
            nvr.port,
            nvr.username,
            decrypt_secret(nvr.password),
            scheme=nvr.scheme,
        )
    )

    return NVRResponse.model_validate(nvr)


@router.get("/{nvr_id}", response_model=NVRResponse, summary="Get NVR Details by ID")
async def get_nvr(
    nvr_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NVRResponse:
    """Retrieve detailed configuration and real-time status of a specific NVR."""
    stmt = select(NVR).where(NVR.id == nvr_id)
    result = await db.execute(stmt)
    nvr = result.scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)
    return NVRResponse.model_validate(nvr)


@router.put(
    "/{nvr_id}",
    response_model=NVRResponse,
    summary="Update NVR Configuration",
    dependencies=[Depends(require_admin_or_super)],
)
async def update_nvr(
    nvr_id: int,
    nvr_in: NVRUpdate,
    db: AsyncSession = Depends(get_db),
) -> NVRResponse:
    """Update NVR network, protocol, credentials, or location and clear cached protocol/metadata."""
    stmt = select(NVR).where(NVR.id == nvr_id)
    result = await db.execute(stmt)
    nvr = result.scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)

    target_ip = nvr_in.ip if nvr_in.ip is not None else nvr.ip
    target_port = nvr_in.port if nvr_in.port is not None else nvr.port

    if target_ip != nvr.ip or target_port != nvr.port:
        dup_stmt = select(NVR).where(
            NVR.ip == target_ip, NVR.port == target_port, NVR.id != nvr_id
        )
        dup_res = await db.execute(dup_stmt)
        if dup_res.scalar_one_or_none():
            raise ConflictError(f"Another NVR is already configured at {target_ip}:{target_port}.")

    conn_changed = False
    if nvr_in.name is not None:
        nvr.name = nvr_in.name
    if nvr_in.ip is not None and nvr_in.ip != nvr.ip:
        nvr.ip = nvr_in.ip
        conn_changed = True
    if nvr_in.port is not None and nvr_in.port != nvr.port:
        nvr.port = nvr_in.port
        conn_changed = True
    if nvr_in.scheme is not None and nvr_in.scheme != nvr.scheme:
        nvr.scheme = nvr_in.scheme
        conn_changed = True
    if nvr_in.protocol is not None and nvr_in.protocol != nvr.protocol:
        nvr.protocol = nvr_in.protocol
        conn_changed = True
    if nvr_in.model is not None:
        nvr.model = nvr_in.model.strip() or None
    if nvr_in.total_channels is not None and nvr_in.total_channels != nvr.total_channels:
        nvr.total_channels = nvr_in.total_channels
        conn_changed = True
    if nvr_in.username is not None and nvr_in.username != nvr.username:
        nvr.username = nvr_in.username
        conn_changed = True
    if nvr_in.password is not None:
        nvr.password = encrypt_secret(nvr_in.password)
        conn_changed = True
    if nvr_in.location is not None:
        nvr.location = nvr_in.location

    storage_toggled_on = False
    storage_toggled_off = False
    if nvr_in.check_storage is not None and bool(nvr_in.check_storage) != bool(getattr(nvr, "check_storage", True)):
        nvr.check_storage = bool(nvr_in.check_storage)
        if nvr.check_storage:
            storage_toggled_on = True
        else:
            storage_toggled_off = True

    if storage_toggled_off:
        from src.services.storage_watchdog import storage_watchdog
        storage_watchdog.clear_nvr(nvr.id)
        if nvr.status in (NVRStatus.WARNING, NVRStatus.ERROR) and not nvr.offline_channels and not nvr.last_camera_error:
            nvr.status = NVRStatus.ONLINE

    clear_nvr_cache(nvr.id)
    await db.flush()

    if conn_changed:
        try:
            await poll_single_nvr(
                db,
                nvr,
                send_alerts=False,
                storage_only=False,
                refresh_meta=True,
                timeout_seconds=4,
            )
            await db.flush()
        except Exception:
            pass
    elif storage_toggled_on:
        try:
            await poll_single_nvr(
                db,
                nvr,
                send_alerts=False,
                storage_only=True,
                refresh_meta=False,
                timeout_seconds=4,
            )
            await db.flush()
        except Exception:
            pass

    await db.refresh(nvr)

    asyncio.create_task(
        event_stream_manager.start_stream(
            nvr.id,
            nvr.name,
            nvr.ip,
            nvr.port,
            nvr.username,
            decrypt_secret(nvr.password),
            scheme=nvr.scheme,
        )
    )

    return NVRResponse.model_validate(nvr)


@router.delete(
    "/{nvr_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete NVR Configuration",
    dependencies=[Depends(require_admin_or_super)],
)
async def delete_nvr(
    nvr_id: int,
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete an NVR configuration and cascade remove its associated cameras & event history."""
    stmt = select(NVR).where(NVR.id == nvr_id)
    result = await db.execute(stmt)
    nvr = result.scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)

    clear_nvr_cache(nvr_id)
    asyncio.create_task(event_stream_manager.stop_stream(nvr_id))
    await db.delete(nvr)


@router.post(
    "/{nvr_id}/poll",
    response_model=NVRManualPollResponse,
    summary="Trigger Immediate Manual Poll of NVR (Storage or Full Storage + Cameras)",
    dependencies=[Depends(require_admin_or_super)],
)
async def trigger_manual_poll(
    nvr_id: int,
    storage_only: bool = Query(False, description="Only refresh HDD storage and connectivity"),
    refresh_meta: bool = Query(False, description="Force refresh camera names & IPs"),
    db: AsyncSession = Depends(get_db),
) -> NVRManualPollResponse:
    """Force an immediate health poll of the target NVR via Dahua RPC2/CGI."""
    stmt = select(NVR).where(NVR.id == nvr_id)
    result = await db.execute(stmt)
    nvr = result.scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)

    poll_result = await poll_single_nvr(
        db,
        nvr,
        send_alerts=True,
        storage_only=storage_only,
        refresh_meta=refresh_meta,
    )
    await db.flush()
    await db.refresh(nvr)

    cam_rows = (await db.execute(select(Camera).where(Camera.nvr_id == nvr.id))).scalars().all()
    online_cams = sum(1 for c in cam_rows if c.status == "ONLINE")
    offline_cams = sum(1 for c in cam_rows if c.status == "OFFLINE")

    check_storage_enabled = bool(getattr(nvr, "check_storage", True))
    storage_err = (poll_result.storage_error or nvr.storage_error) if check_storage_enabled else None
    if not check_storage_enabled:
        if not poll_result.is_online:
            message = f"Quét thất bại: {nvr.name} không phản hồi ({poll_result.error_message})."
        elif storage_only:
            message = f"Đầu ghi {nvr.name} đang tắt kiểm tra dung lượng ổ cứng (chỉ giám sát Camera)."
        else:
            message = f"Đã quét Camera cho {nvr.name}: {online_cams} Online / {offline_cams} Offline ({nvr.used_protocol or 'N/A'}) — bỏ qua kiểm tra ổ cứng."
    elif not poll_result.is_online:
        message = f"Quét thất bại: {nvr.name} không phản hồi ({poll_result.error_message})."
    elif storage_err and storage_only:
        message = f"Cảnh báo {nvr.name}: {storage_err} — không đọc được dung lượng mới."
    elif storage_only:
        message = f"Đã cập nhật dung lượng ổ cứng cho {nvr.name} ({poll_result.status.value})."
    elif storage_err:
        message = f"{nvr.name}: Camera {online_cams} Online / {offline_cams} Offline ({nvr.used_protocol or 'N/A'}); Ổ cứng: {storage_err}."
    else:
        message = f"Đã quét {nvr.name}: {online_cams} Online / {offline_cams} Offline ({nvr.used_protocol or 'N/A'}) & cập nhật ổ cứng."

    return NVRManualPollResponse(
        success=poll_result.is_online,
        nvr_id=nvr.id,
        nvr_name=nvr.name,
        status=nvr.status,
        is_online=poll_result.is_online,
        offline_channels=nvr.offline_channels or [],
        hdd_errors=poll_result.hdd_errors,
        storage_error=storage_err,
        used_protocol=nvr.used_protocol,
        online_cameras=online_cams,
        offline_cameras=offline_cams,
        message=message,
        polled_at=poll_result.polled_at,
    )


@router.post(
    "/test-connection",
    summary="Test Connection, Camera Scan (RPC2/CGI), and Storage Access before saving",
    dependencies=[Depends(require_admin_or_super)],
)
async def test_nvr_connection(
    nvr_in: NVRTestConnectionRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Test reachability, authentication, camera scanning, model detection, and HDD read permissions."""
    password = nvr_in.password
    if not password and nvr_in.nvr_id:
        stmt = select(NVR).where(NVR.id == nvr_in.nvr_id)
        res = await db.execute(stmt)
        existing_nvr = res.scalar_one_or_none()
        if existing_nvr:
            req_ip = (nvr_in.ip or "").strip()
            req_port = int(nvr_in.port)
            req_scheme = (nvr_in.scheme or "http").strip().lower()
            stored_scheme = (getattr(existing_nvr, "scheme", "http") or "http").strip().lower()
            if req_ip != existing_nvr.ip.strip() or req_port != int(existing_nvr.port) or req_scheme != stored_scheme:
                return {
                    "success": False,
                    "status_code": 400,
                    "message": "Khi thay đổi IP, Cổng hoặc Giao thức (HTTP/HTTPS), vui lòng nhập lại mật khẩu NVR để đảm bảo bảo mật.",
                }
            password = decrypt_secret(existing_nvr.password)

    if not password:
        return {
            "success": False,
            "status_code": 400,
            "message": "Vui lòng nhập mật khẩu để kiểm tra kết nối.",
        }

    client = DahuaClient(
        ip=nvr_in.ip,
        port=nvr_in.port,
        username=nvr_in.username,
        password=password,
        scheme=nvr_in.scheme,
        protocol=nvr_in.protocol,
        total_channels=nvr_in.total_channels,
        nvr_id=None,  # Never pollute runtime cache during connection tests
    )
    return await client.test_connection_detailed()


@router.get(
    "/{nvr_id}/storage-debug",
    summary="Debug Dahua NVR Storage CGI Responses",
    dependencies=[Depends(require_admin_or_super)],
)
async def debug_nvr_storage(
    nvr_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Query all storage endpoints on the NVR and return raw responses for diagnostics."""
    stmt = select(NVR).where(NVR.id == nvr_id)
    nvr = (await db.execute(stmt)).scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)

    client = build_dahua_client(nvr)

    results = {}
    endpoints = [
        "/cgi-bin/storageDevice.cgi?action=getDeviceAllInfo",
        "/cgi-bin/storageDevice.cgi?action=factory.getDeviceAllInfo",
        "/cgi-bin/storageDevice.cgi?action=factory.getPortInfo",
        "/cgi-bin/storageDevice.cgi?action=getDeviceState",
        "/cgi-bin/storageDevice.cgi?action=factory.getCollect",
        "/cgi-bin/configManager.cgi?action=getConfig&name=StorageGroup",
    ]

    async with client._create_client() as http_client:
        for ep in endpoints:
            try:
                r = await http_client.get(f"{client.base_url}{ep}")
                results[ep] = {
                    "status_code": r.status_code,
                    "raw_text": r.text,
                    "parsed_drives": client._parse_storage_response(r.text) if r.status_code == 200 else [],
                }
            except Exception as exc:
                results[ep] = {"error": str(exc)}

    async with client._create_client() as http_client:
        final_drives, storage_code, storage_err = await client.get_storage_info_with_status(http_client)
        if final_drives:
            nvr.hdd_status = final_drives
            await db.commit()
            await db.refresh(nvr)
        elif storage_err:
            nvr.hdd_status = [build_storage_permission_entry(storage_code, storage_err)]
            if nvr.status == NVRStatus.ONLINE:
                nvr.status = NVRStatus.WARNING
            await db.commit()
            await db.refresh(nvr)

    return {
        "nvr_id": nvr.id,
        "nvr_name": nvr.name,
        "ip": nvr.ip,
        "port": nvr.port,
        "storage_status_code": storage_code,
        "storage_error": storage_err,
        "final_parsed_drives": final_drives,
        "current_db_drives": nvr.hdd_status,
        "probes": results,
    }


@router.get(
    "/{nvr_id}/cameras",
    response_model=NVRCameraMatrixResponse,
    summary="Get Visual Channel Matrix for an NVR",
)
async def get_nvr_cameras(
    nvr_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> NVRCameraMatrixResponse:
    """Retrieve full N-channel camera registry and live statuses for the specified NVR."""
    stmt = select(NVR).where(NVR.id == nvr_id)
    nvr = (await db.execute(stmt)).scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)

    cam_stmt = select(Camera).where(Camera.nvr_id == nvr_id).order_by(Camera.channel_no.asc())
    cams = list((await db.execute(cam_stmt)).scalars().all())

    if not cams:
        await scan_single_nvr_cameras(db, nvr, refresh_meta=True, send_alerts=False, record_history=False)
        cams = list((await db.execute(cam_stmt)).scalars().all())

    return _build_matrix_response(nvr, cams)


@router.post(
    "/{nvr_id}/sync-cameras",
    response_model=NVRCameraMatrixResponse,
    summary="Force Sync N-Channel Cameras via RPC2/CGI",
    dependencies=[Depends(require_manager_or_above)],
)
async def sync_nvr_cameras(
    nvr_id: int,
    refresh_meta: bool = Query(True, description="Refresh camera titles and IP metadata"),
    db: AsyncSession = Depends(get_db),
) -> NVRCameraMatrixResponse:
    """Manually trigger immediate RPC2/CGI camera status scan for an NVR."""
    stmt = select(NVR).where(NVR.id == nvr_id)
    nvr = (await db.execute(stmt)).scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)

    await scan_single_nvr_cameras(db, nvr, refresh_meta=refresh_meta, send_alerts=True, record_history=True)
    cam_stmt = select(Camera).where(Camera.nvr_id == nvr_id).order_by(Camera.channel_no.asc())
    cams = list((await db.execute(cam_stmt)).scalars().all())

    return _build_matrix_response(nvr, cams)


@router.get(
    "/{nvr_id}/channels/{channel_no}/snapshot",
    summary="Proxy Live Camera Snapshot from Dahua NVR",
)
async def get_channel_snapshot(
    nvr_id: int,
    channel_no: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    """Fetch and proxy a real-time JPEG snapshot frame for a specific camera channel."""
    stmt = select(NVR).where(NVR.id == nvr_id)
    nvr = (await db.execute(stmt)).scalar_one_or_none()
    if not nvr:
        raise EntityNotFoundError("NVR", nvr_id)

    client = build_dahua_client(nvr, timeout_seconds=4)

    url = f"{client.base_url}/cgi-bin/snapshot.cgi?channel={channel_no}"
    try:
        async with client._create_client() as http_client:
            resp = await http_client.get(url)
            if resp.status_code == 200 and "image" in resp.headers.get("content-type", ""):
                return Response(
                    content=resp.content,
                    media_type="image/jpeg",
                    headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
                )
    except Exception:
        pass

    return Response(
        content=b"Snapshot unavailable or camera offline",
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        media_type="text/plain",
    )
