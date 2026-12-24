import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx
from sqlalchemy import select

from src.core.config import settings
from src.core.database import get_async_session
from src.core.security import decrypt_secret
from src.integrations.telegram_client import telegram_client
from src.models.camera import Camera
from src.models.event_log import EventLog, EventSeverity, EventType
from src.models.nvr import NVR, NVRStatus
from src.services.system_settings_service import SystemSettingsService

logger = logging.getLogger(__name__)


class DahuaEventStreamManager:
    """Manages persistent HTTP event streams (eventManager.cgi?action=attach) for Dahua NVRs.

    This replaces heavy periodic snapshot polling by maintaining a lightweight, zero-CPU,
    real-time event listener for camera VideoLoss state changes across all configured NVRs.
    """

    def __init__(self) -> None:
        self._tasks: Dict[int, asyncio.Task] = {}
        self._nvr_configs: Dict[int, Dict[str, Any]] = {}
        self._statuses: Dict[int, Dict[str, Any]] = {}
        self._subscribers: Set[asyncio.Queue] = set()
        self._running: bool = False
        self.session_factory = None
        self._storage_alert_cooldown: Dict[Tuple[int, str], datetime] = {}
        self._storage_cooldown_seconds: int = 1800

    async def start_all(self) -> None:
        """Start event streams for all active NVRs configured in the database."""
        self._running = True
        logger.info("Initializing Dahua Real-Time Event Streams for all NVRs...")

        try:
            async with get_async_session() as db:
                stmt = select(NVR)
                result = await db.execute(stmt)
                nvrs = result.scalars().all()
                for nvr in nvrs:
                    await self.start_stream(
                        nvr_id=nvr.id,
                        name=nvr.name,
                        ip=nvr.ip,
                        port=nvr.port,
                        username=nvr.username,
                        password=decrypt_secret(nvr.password),
                        scheme=getattr(nvr, "scheme", "http") or "http",
                    )
        except Exception as exc:
            logger.error("Failed to bootstrap event streams: %s", exc, exc_info=True)

    async def stop_all(self) -> None:
        """Gracefully stop all running event stream background workers."""
        self._running = False
        logger.info("Stopping all Dahua event streams...")

        tasks = list(self._tasks.values())
        for task in tasks:
            if not task.done():
                task.cancel()

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self._tasks.clear()
        self._nvr_configs.clear()
        logger.info("All Dahua event streams stopped.")

    async def start_stream(
        self,
        nvr_id: int,
        name: str,
        ip: str,
        port: int,
        username: str,
        password: str,
        scheme: str = "http",
    ) -> None:
        """Start or restart a single NVR event stream listener."""
        self._running = True

        # Stop existing task if running
        await self.stop_stream(nvr_id)

        self._nvr_configs[nvr_id] = {
            "name": name,
            "ip": ip,
            "port": port,
            "username": username,
            "password": decrypt_secret(password),
            "scheme": "https" if (scheme == "https" or port == 443) else "http",
        }

        self._statuses[nvr_id] = {
            "nvr_id": nvr_id,
            "name": name,
            "connected": False,
            "connected_at": None,
            "last_event_at": None,
            "last_heartbeat_at": None,
            "reconnect_count": 0,
            "last_error": None,
            "active_losses": set(),
            "active_storage_events": set(),
        }

        task = asyncio.create_task(self._stream_worker(nvr_id))
        self._tasks[nvr_id] = task
        logger.info("Started background event stream worker for NVR #%d '%s'", nvr_id, name)

    async def stop_stream(self, nvr_id: int) -> None:
        """Stop a specific NVR event stream."""
        task = self._tasks.pop(nvr_id, None)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

        if nvr_id in self._statuses:
            self._statuses[nvr_id]["connected"] = False
            self._statuses[nvr_id]["last_error"] = "Stopped"

    async def _stream_worker(self, nvr_id: int) -> None:
        """Worker loop maintaining a persistent connection to eventManager.cgi."""
        config = self._nvr_configs.get(nvr_id)
        if not config:
            return

        name = config["name"]
        ip = config["ip"]
        port = config["port"]
        username = config["username"]
        password = config["password"]

        backoff = 2.0
        use_videoloss_only = False

        while self._running:
            status_info = self._statuses.setdefault(nvr_id, {
                "nvr_id": nvr_id,
                "name": name,
                "connected": False,
                "connected_at": None,
                "last_event_at": None,
                "last_heartbeat_at": None,
                "reconnect_count": 0,
                "last_error": None,
                "active_losses": set(),
                "active_storage_events": set(),
            })

            try:
                scheme = config.get("scheme") or ("https" if port == 443 else "http")
                base_url = f"{scheme}://{ip}:{port}"
                codes_param = (
                    "VideoLoss"
                    if use_videoloss_only
                    else "VideoLoss,StorageNotExist,StorageFailure,StorageLowSpace"
                )
                url = f"{base_url}/cgi-bin/eventManager.cgi?action=attach&codes=[{codes_param}]&heartbeat=10"
                auth = httpx.DigestAuth(username, password)

                logger.debug("Connecting eventManager stream for NVR #%d '%s' (%s:%s)...", nvr_id, name, ip, port)

                # Read timeout 35s (> 3x 10s heartbeat) detects dead/half-open TCP sockets and triggers reconnect
                async with httpx.AsyncClient(
                    auth=auth,
                    timeout=httpx.Timeout(connect=10.0, read=35.0, write=10.0, pool=None),
                    verify=False,
                ) as client:
                    async with client.stream("GET", url) as response:
                        if response.status_code == 400 and not use_videoloss_only:
                            logger.warning(
                                "NVR #%d '%s' rejected extended storage event codes (HTTP 400); falling back to VideoLoss only.",
                                nvr_id,
                                name,
                            )
                            use_videoloss_only = True
                            continue
                        if response.status_code != 200:
                            err_msg = f"HTTP {response.status_code}"
                            logger.warning("Event stream for NVR #%d '%s' returned %s", nvr_id, name, err_msg)
                            status_info["connected"] = False
                            status_info["last_error"] = err_msg
                            status_info["reconnect_count"] += 1
                            await asyncio.sleep(backoff)
                            backoff = min(backoff * 1.5, 60.0)
                            continue

                        logger.info("Event stream CONNECTED for NVR #%d '%s'!", nvr_id, name)
                        status_info["connected"] = True
                        status_info["connected_at"] = datetime.now(timezone.utc).isoformat()
                        status_info["last_error"] = None
                        backoff = 2.0

                        # Broadcast connection update to UI
                        await self.broadcast({
                            "type": "stream_connected",
                            "nvr_id": nvr_id,
                            "nvr_name": name,
                            "connected": True,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        })

                        event_buffer: List[str] = []
                        watched_keywords = ("videoloss", "storagenotexist", "storagefailure", "storagelowspace")
                        async for line in response.aiter_lines():
                            if not self._running:
                                break
                            line = line.strip()
                            if not line:
                                continue

                            # Boundary reset between multipart chunks
                            if line.startswith("--"):
                                if event_buffer:
                                    await self._handle_event_line(nvr_id, name, " ".join(event_buffer))
                                event_buffer.clear()
                                continue
                            if line.lower().startswith(("content-type:", "content-length:")):
                                continue

                            # Heartbeat check
                            if "heartbeat" in line.lower() or "keepalive" in line.lower():
                                status_info["last_heartbeat_at"] = datetime.now(timezone.utc).isoformat()
                                event_buffer.clear()
                                continue

                            # Single-line or multi-line VideoLoss / Storage event block parsing
                            line_lower = line.lower()
                            if any(kw in line_lower for kw in watched_keywords):
                                event_buffer = [line]
                            elif event_buffer:
                                event_buffer.append(line)
                            else:
                                continue

                            combined = " ".join(event_buffer)
                            has_code = bool(re.search(r"Code\s*=\s*[a-zA-Z0-9]+", combined, re.IGNORECASE))
                            has_action = bool(re.search(r"action\s*=\s*[a-zA-Z0-9]+", combined, re.IGNORECASE))
                            has_index = bool(re.search(r"index\s*=\s*\d+", combined, re.IGNORECASE))
                            is_videoloss = "videoloss" in combined.lower()
                            pending_json = ("data={" in combined.replace(" ", "")) and ("}" not in combined)

                            if has_code and has_action and ((is_videoloss and has_index) or (not is_videoloss and (not pending_json or len(event_buffer) >= 12))):
                                event_buffer.clear()
                                await self._handle_event_line(nvr_id, name, combined)

            except asyncio.CancelledError:
                logger.info("Event stream cancelled for NVR #%d '%s'", nvr_id, name)
                status_info["connected"] = False
                status_info["last_error"] = "Stopped"
                break
            except Exception as exc:
                logger.warning(
                    "Event stream error for NVR #%d '%s': %s. Reconnecting in %.1fs...",
                    nvr_id, name, exc, backoff,
                )
                status_info["connected"] = False
                status_info["last_error"] = str(exc)
                status_info["reconnect_count"] += 1
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.5, 60.0)

    async def _handle_event_line(self, nvr_id: int, nvr_name: str, line: str) -> None:
        """Parse VideoLoss and Storage hardware event lines and trigger state updates."""
        code_m = re.search(r"Code\s*=\s*([a-zA-Z0-9]+)", line, re.IGNORECASE)
        action_m = re.search(r"action\s*=\s*([a-zA-Z0-9]+)", line, re.IGNORECASE)
        index_m = re.search(r"index\s*=\s*(\d+)", line, re.IGNORECASE)

        if not (code_m and action_m):
            return

        code = code_m.group(1)
        code_lower = code.lower()
        action = action_m.group(1).capitalize()  # "Start" or "Stop"

        if code_lower in ("storagenotexist", "storagefailure", "storagelowspace"):
            disk_idx = int(index_m.group(1)) if index_m else 0
            await self._handle_storage_event(
                nvr_id=nvr_id,
                nvr_name=nvr_name,
                event_code=code,
                disk_index=disk_idx,
                action=action,
                raw_line=line,
            )
            return

        if code_lower != "videoloss" or not index_m:
            return

        ch_idx = int(index_m.group(1))
        channel_no = ch_idx + 1

        now = datetime.now(timezone.utc)
        status_info = self._statuses.get(nvr_id)
        already_active_in_stream = False
        if status_info:
            status_info["last_event_at"] = now.isoformat()
            if action == "Start":
                already_active_in_stream = channel_no in status_info["active_losses"]
                status_info["active_losses"].add(channel_no)
            elif action == "Stop":
                status_info["active_losses"].discard(channel_no)

        logger.info(
            "Dahua Event received: NVR #%d '%s' CH%02d -> VideoLoss %s",
            nvr_id, nvr_name, channel_no, action,
        )

        await self._update_camera_state(
            nvr_id=nvr_id,
            nvr_name=nvr_name,
            channel_no=channel_no,
            action=action,
            now=now,
            already_active_in_stream=already_active_in_stream,
        )

    async def _update_camera_state(
        self,
        nvr_id: int,
        nvr_name: str,
        channel_no: int,
        action: str,
        now: datetime,
        already_active_in_stream: bool = False,
    ) -> None:
        """Update Camera, NVR, and EventLog in database upon receiving real-time event."""
        is_loss = (action == "Start")
        new_status = "OFFLINE" if is_loss else "ONLINE"
        is_online = not is_loss

        cam_name = f"Camera {channel_no:02d}"
        telegram_sent = False

        try:
            session_ctx = self.session_factory() if self.session_factory else get_async_session()
            async with session_ctx as db:
                # 1. Update Camera record if synced
                cam_stmt = select(Camera).where(
                    Camera.nvr_id == nvr_id,
                    Camera.channel_no == channel_no,
                )
                cam_res = await db.execute(cam_stmt)
                camera = cam_res.scalar_one_or_none()

                old_online: Optional[bool] = None
                if camera:
                    cam_name = camera.name or cam_name
                    old_online = camera.is_online
                    camera.status = new_status
                    camera.is_online = is_online
                    camera.last_polled_at = now
                    if is_online:
                        camera.last_seen_at = now

                # 2. Update NVR offline_channels list
                nvr_stmt = select(NVR).where(NVR.id == nvr_id)
                nvr_res = await db.execute(nvr_stmt)
                nvr = nvr_res.scalar_one_or_none()

                if nvr:
                    old_off_set = set(nvr.offline_channels or [])
                    was_offline_in_nvr = channel_no in old_off_set
                    if is_loss:
                        old_off_set.add(channel_no)
                    else:
                        old_off_set.discard(channel_no)
                    nvr.offline_channels = sorted(list(old_off_set))

                    if nvr.status != NVRStatus.OFFLINE:
                        check_storage = bool(getattr(nvr, "check_storage", True))
                        has_hdd_err = check_storage and any(d.get("is_error") for d in (nvr.hdd_status or []))
                        has_perm_denied = check_storage and any(d.get("permission_denied") for d in (nvr.hdd_status or []))
                        if has_hdd_err:
                            nvr.status = NVRStatus.ERROR
                        elif nvr.offline_channels or has_perm_denied:
                            nvr.status = NVRStatus.WARNING
                        else:
                            nvr.status = NVRStatus.ONLINE

                    # If restored, resolve any open VIDEO_LOSS EventLogs for this channel
                    if not is_loss:
                        open_ev_stmt = select(EventLog).where(
                            EventLog.nvr_id == nvr_id,
                            EventLog.event_type == EventType.VIDEO_LOSS,
                            EventLog.is_resolved == False,
                        )
                        open_evs = (await db.execute(open_ev_stmt)).scalars().all()
                        for open_ev in open_evs:
                            det = open_ev.details or {}
                            if det.get("channel_no") == channel_no or det.get("channels") == [channel_no]:
                                open_ev.is_resolved = True

                    # 3. Log event & alert Telegram cleanly without duplicate storming
                    should_record_loss = is_loss and not already_active_in_stream
                    should_record_restore = (not is_loss) and (was_offline_in_nvr or old_online is False)

                    if should_record_loss or should_record_restore:
                        ev_type = EventType.VIDEO_LOSS if is_loss else EventType.VIDEO_RESTORED
                        ev_sev = EventSeverity.WARNING if is_loss else EventSeverity.INFO
                        msg = (
                            f"Mất tín hiệu camera kênh {channel_no:02d} ({cam_name}) trên đầu ghi '{nvr.name}'."
                            if is_loss
                            else f"Tín hiệu camera kênh {channel_no:02d} ({cam_name}) trên đầu ghi '{nvr.name}' đã khôi phục."
                        )

                        # Read dynamic Telegram settings directly from current DB session
                        tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
                        if tele_cfg.get("enabled") and tele_cfg.get("camera_alerts", True):
                            try:
                                if is_loss:
                                    telegram_sent = await telegram_client.send_video_loss_alert(
                                        nvr_name=nvr.name,
                                        ip=f"{nvr.ip}:{nvr.port}",
                                        offline_channels=[channel_no],
                                        location=nvr.location,
                                        camera_name=cam_name,
                                        bot_token=tele_cfg.get("bot_token"),
                                        chat_id=tele_cfg.get("chat_id"),
                                    )
                                else:
                                    telegram_sent = await telegram_client.send_video_restored_alert(
                                        nvr_name=nvr.name,
                                        ip=f"{nvr.ip}:{nvr.port}",
                                        restored_channels=[channel_no],
                                        location=nvr.location,
                                        camera_name=cam_name,
                                        bot_token=tele_cfg.get("bot_token"),
                                        chat_id=tele_cfg.get("chat_id"),
                                    )
                            except Exception as tel_err:
                                logger.warning("Telegram alert error on VideoLoss event: %s", tel_err)

                        event = EventLog(
                            nvr_id=nvr_id,
                            event_type=ev_type,
                            severity=ev_sev,
                            message=msg,
                            details={
                                "channel_no": channel_no,
                                "camera_name": cam_name,
                                "action": action,
                                "source": "eventManager.cgi",
                                "telegram_sent": telegram_sent,
                            },
                            is_resolved=not is_loss,
                        )
                        db.add(event)

                await db.commit()

            # 4. Push live event to SSE subscribers (Browser UI)
            await self.broadcast({
                "type": "video_loss_event",
                "nvr_id": nvr_id,
                "nvr_name": nvr_name,
                "channel_no": channel_no,
                "camera_name": cam_name,
                "action": action,
                "status": new_status,
                "is_online": is_online,
                "telegram_sent": telegram_sent,
                "timestamp": now.isoformat(),
            })

        except Exception as exc:
            logger.error("Failed to update camera state on event: %s", exc, exc_info=True)

    async def _handle_storage_event(
        self,
        nvr_id: int,
        nvr_name: str,
        event_code: str,
        disk_index: int,
        action: str,
        raw_line: str = "",
    ) -> None:
        """Persist and alert Telegram immediately on Dahua storage hardware events."""
        now = datetime.now(timezone.utc)
        code_lower = event_code.lower()
        is_start = (action == "Start")
        event_key = f"{code_lower}:{disk_index}"

        status_info = self._statuses.get(nvr_id)
        if status_info is not None:
            status_info["last_event_at"] = now.isoformat()
            active_set = status_info.setdefault("active_storage_events", set())
            if is_start:
                active_set.add(event_key)
            else:
                active_set.discard(event_key)

        code_meta = {
            "storagenotexist": (
                "Mất nhận diện ổ cứng (StorageNotExist)",
                f"Đầu ghi '{nvr_name}' báo không tìm thấy ổ cứng (Slot #{disk_index}). Có thể rớt cáp SATA hoặc hỏng ổ!",
                EventSeverity.CRITICAL,
            ),
            "storagefailure": (
                "Lỗi đọc/ghi ổ cứng (StorageFailure)",
                f"Đầu ghi '{nvr_name}' gặp lỗi phần cứng / bad sector khi ghi ổ đĩa #{disk_index}!",
                EventSeverity.CRITICAL,
            ),
            "storagelowspace": (
                "Ổ cứng sắp đầy (StorageLowSpace)",
                f"Đầu ghi '{nvr_name}' cảnh báo không gian lưu trữ trên ổ #{disk_index} xuống thấp.",
                EventSeverity.WARNING,
            ),
        }
        title, detail, severity = code_meta.get(
            code_lower,
            (
                f"Sự kiện ổ cứng ({event_code})",
                f"Đầu ghi '{nvr_name}' phát cảnh báo lưu trữ {event_code} trên ổ #{disk_index}.",
                EventSeverity.WARNING,
            ),
        )

        # Cooldown guard on repeated Start bursts
        cooldown_key = (nvr_id, event_key)
        last_sent = self._storage_alert_cooldown.get(cooldown_key)
        in_cooldown = is_start and last_sent is not None and (now - last_sent).total_seconds() < self._storage_cooldown_seconds

        telegram_sent = False
        try:
            session_ctx = self.session_factory() if self.session_factory else get_async_session()
            async with session_ctx as db:
                nvr = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one_or_none()
                if not nvr:
                    return
                if not getattr(nvr, "check_storage", True):
                    if status_info is not None:
                        status_info.setdefault("active_storage_events", set()).discard(event_key)
                    return

                tele_cfg = await SystemSettingsService.get_telegram_config(db=db)
                if is_start:
                    if code_lower in ("storagenotexist", "storagefailure"):
                        nvr.status = NVRStatus.ERROR
                    elif nvr.status == NVRStatus.ONLINE:
                        nvr.status = NVRStatus.WARNING

                    if not in_cooldown and tele_cfg.get("enabled"):
                        telegram_sent = await telegram_client.send_storage_anomaly_alert(
                            nvr_name=nvr.name,
                            ip=f"{nvr.ip}:{nvr.port}",
                            title=title,
                            detail=detail,
                            severity=severity.value,
                            location=nvr.location,
                            metrics={"disk_index": disk_index},
                            bot_token=tele_cfg.get("bot_token"),
                            chat_id=tele_cfg.get("chat_id"),
                        )
                        if telegram_sent:
                            self._storage_alert_cooldown[cooldown_key] = now

                    if not in_cooldown:
                        db.add(
                            EventLog(
                                nvr_id=nvr_id,
                                event_type=EventType.HDD_ERROR,
                                severity=severity,
                                message=detail,
                                details={
                                    "event_code": event_code,
                                    "disk_index": disk_index,
                                    "action": action,
                                    "source": "eventManager.cgi",
                                    "telegram_sent": telegram_sent,
                                    "raw": raw_line[:300],
                                },
                                is_resolved=False,
                            )
                        )
                else:
                    # Action=Stop -> resolve matching open HDD_ERROR events
                    open_stmt = select(EventLog).where(
                        EventLog.nvr_id == nvr_id,
                        EventLog.event_type == EventType.HDD_ERROR,
                        EventLog.is_resolved == False,
                    )
                    was_open = False
                    for ev in (await db.execute(open_stmt)).scalars().all():
                        ev_code = str((ev.details or {}).get("event_code", "")).lower()
                        if ev_code == code_lower:
                            ev.is_resolved = True
                            was_open = True

                    self._storage_alert_cooldown.pop(cooldown_key, None)
                    if was_open:
                        if tele_cfg.get("enabled"):
                            telegram_sent = await telegram_client.send_storage_recovered_alert(
                                nvr_name=nvr.name,
                                ip=f"{nvr.ip}:{nvr.port}",
                                title=title,
                                detail=f"Cảnh báo {event_code} trên ổ #{disk_index} đã được giải quyết.",
                                location=nvr.location,
                                bot_token=tele_cfg.get("bot_token"),
                                chat_id=tele_cfg.get("chat_id"),
                            )
                        db.add(
                            EventLog(
                                nvr_id=nvr_id,
                                event_type=EventType.HDD_NORMAL,
                                severity=EventSeverity.INFO,
                                message=f"Khôi phục ổ cứng trên '{nvr.name}': {event_code} (Slot #{disk_index}) đã hết.",
                                details={
                                    "event_code": event_code,
                                    "disk_index": disk_index,
                                    "action": action,
                                    "source": "eventManager.cgi",
                                    "telegram_sent": telegram_sent,
                                },
                                is_resolved=True,
                            )
                        )

                await db.commit()

            await self.broadcast({
                "type": "storage_anomaly_event",
                "nvr_id": nvr_id,
                "nvr_name": nvr_name,
                "event_code": event_code,
                "disk_index": disk_index,
                "action": action,
                "telegram_sent": telegram_sent,
                "timestamp": now.isoformat(),
            })
        except Exception as exc:
            logger.error("Failed to handle storage event '%s' for NVR #%d: %s", event_code, nvr_id, exc, exc_info=True)

    # =========================================================================
    # SSE PUB-SUB FOR FRONTEND REAL-TIME SYNC
    # =========================================================================
    async def subscribe(self) -> asyncio.Queue:
        """Subscribe to real-time events via an async queue."""
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        """Remove subscriber queue."""
        self._subscribers.discard(q)

    async def broadcast(self, data: Dict[str, Any]) -> None:
        """Broadcast event to all subscribed web clients (evicting oldest item on backpressure)."""
        dead_queues = set()
        for q in list(self._subscribers):
            try:
                q.put_nowait(data)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(data)
                except Exception:
                    dead_queues.add(q)
            except Exception:
                dead_queues.add(q)

        for q in dead_queues:
            self._subscribers.discard(q)

    def get_all_statuses(self) -> List[Dict[str, Any]]:
        """Return diagnostic health statuses of all NVR event streams."""
        results = []
        for nvr_id, st in self._statuses.items():
            results.append({
                "nvr_id": nvr_id,
                "name": st.get("name"),
                "connected": st.get("connected", False),
                "connected_at": st.get("connected_at"),
                "last_event_at": st.get("last_event_at"),
                "last_heartbeat_at": st.get("last_heartbeat_at"),
                "reconnect_count": st.get("reconnect_count", 0),
                "last_error": st.get("last_error"),
                "active_losses_count": len(st.get("active_losses", set())),
                "active_loss_channels": sorted(list(st.get("active_losses", set()))),
            })
        return results


# Global singleton instance
event_stream_manager = DahuaEventStreamManager()
