import asyncio
import json
import logging
from typing import Any, AsyncGenerator, Dict, List

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import StreamingResponse

from src.api.dependencies import get_db, require_admin_or_super
from src.services.event_stream import event_stream_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/events", tags=["Real-Time Event Streams"])


@router.get(
    "/stream",
    summary="Real-Time Server-Sent Events (SSE) Stream",
    response_class=StreamingResponse,
)
async def event_sse_stream(request: Request) -> StreamingResponse:
    """Stream real-time Dahua camera VideoLoss and NVR state transitions to web clients.

    This connection delivers instant push notifications (sub-second) when cameras go offline
    or come back online, eliminating the need for frontend polling.
    """
    queue = await event_stream_manager.subscribe()

    async def event_generator() -> AsyncGenerator[str, None]:
        try:
            # Send initial greeting & active stream states
            initial_data = {
                "type": "init",
                "message": "Connected to Dahua Real-Time Event Stream",
                "streams": event_stream_manager.get_all_statuses(),
            }
            yield f"event: init\ndata: {json.dumps(initial_data)}\n\n"

            while True:
                # If client disconnected, exit cleanly
                if await request.is_disconnected():
                    break

                try:
                    # Wait for next event or timeout after 15s to send keepalive ping
                    data = await asyncio.wait_for(queue.get(), timeout=15.0)
                    ev_type = data.get("type", "message")
                    yield f"event: {ev_type}\ndata: {json.dumps(data)}\n\n"
                except asyncio.TimeoutError:
                    # Keep-alive comment
                    yield ": keepalive ping\n\n"

        except asyncio.CancelledError:
            pass
        finally:
            event_stream_manager.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Content-Type": "text/event-stream; charset=utf-8",
        },
    )


@router.get(
    "/status",
    summary="Get Status of All Active NVR Event Streams",
    response_model=List[Dict[str, Any]],
)
async def get_streams_status() -> List[Dict[str, Any]]:
    """Return live connection state and metrics for all active NVR event streams."""
    return event_stream_manager.get_all_statuses()


@router.post(
    "/reconnect/{nvr_id}",
    summary="Force Reconnect Event Stream for NVR",
    dependencies=[Depends(require_admin_or_super)],
)
async def reconnect_nvr_stream(nvr_id: int) -> Dict[str, Any]:
    """Force restart the background event listener for a specific NVR."""
    from sqlalchemy import select
    from src.core.database import get_async_session
    from src.models.nvr import NVR

    async with get_async_session() as db:
        stmt = select(NVR).where(NVR.id == nvr_id)
        res = await db.execute(stmt)
        nvr = res.scalar_one_or_none()
        if not nvr:
            return {"success": False, "message": f"NVR #{nvr_id} not found"}

        await event_stream_manager.start_stream(
            nvr_id=nvr.id,
            name=nvr.name,
            ip=nvr.ip,
            port=nvr.port,
            username=nvr.username,
            password=nvr.password,
            scheme=getattr(nvr, "scheme", "http") or "http",
        )

    return {
        "success": True,
        "message": f"Reconnecting event stream for NVR #{nvr_id} ({nvr.name})",
    }

