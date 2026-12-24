from contextlib import asynccontextmanager
import asyncio
import json
import logging
import secrets
import time
from typing import Any, AsyncGenerator, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import get_current_user, get_db, require_admin_or_super
from src.core.database import get_async_session
from src.core.security import decode_access_token, decrypt_secret
from src.models.user import User
from src.services.event_stream import event_stream_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/events", tags=["Real-Time Event Streams"])

# Short-lived, single-use opaque tickets for browser EventSource (avoids putting long-lived JWT in URLs)
SSE_TICKET_TTL_SECONDS = 60
MAX_PENDING_SSE_TICKETS = 2000
_SSE_TICKETS: Dict[str, tuple[str, float]] = {}


def _prune_expired_sse_tickets(now: Optional[float] = None) -> None:
    current = now if now is not None else time.monotonic()
    expired = [tok for tok, (_, exp) in _SSE_TICKETS.items() if exp <= current]
    for tok in expired:
        _SSE_TICKETS.pop(tok, None)

    if len(_SSE_TICKETS) > MAX_PENDING_SSE_TICKETS:
        by_expiry = sorted(_SSE_TICKETS.items(), key=lambda kv: kv[1][1])
        excess = len(_SSE_TICKETS) - MAX_PENDING_SSE_TICKETS
        for tok, _ in by_expiry[:excess]:
            _SSE_TICKETS.pop(tok, None)


@asynccontextmanager
async def _open_sse_auth_session(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """Open a short-lived DB session strictly for SSE handshake auth and release it before streaming."""
    override = request.app.dependency_overrides.get(get_db)
    if override is not None:
        gen = override()
        session = await gen.__anext__()
        try:
            yield session
        except BaseException as exc:
            try:
                await gen.athrow(exc)
            except StopAsyncIteration:
                pass
            raise
        else:
            try:
                await gen.__anext__()
            except StopAsyncIteration:
                pass
        return

    async with get_async_session() as session:
        yield session


def issue_sse_ticket(username: str) -> str:
    """Create a short-lived, single-use opaque ticket bound to an authenticated user."""
    now = time.monotonic()
    ticket = secrets.token_urlsafe(32)
    _SSE_TICKETS[ticket] = (username, now + SSE_TICKET_TTL_SECONDS)
    _prune_expired_sse_tickets(now)
    return ticket


def consume_sse_ticket(ticket: str) -> Optional[str]:
    """Validate and consume a single-use SSE ticket, returning the username if valid."""
    now = time.monotonic()
    _prune_expired_sse_tickets(now)
    entry = _SSE_TICKETS.pop(ticket, None)
    if not entry:
        return None
    username, expires_at = entry
    if expires_at <= now:
        return None
    return username


@router.post(
    "/ticket",
    summary="Issue a Short-Lived Single-Use SSE Connection Ticket",
)
async def create_sse_ticket(
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """Issue a 60-second single-use ticket for establishing an authenticated EventSource stream."""
    ticket = issue_sse_ticket(current_user.username)
    return {
        "ticket": ticket,
        "expires_in": SSE_TICKET_TTL_SECONDS,
    }


async def _authenticate_sse_request(
    request: Request,
    ticket: Optional[str],
    db: AsyncSession,
) -> User:
    """Authenticate an SSE client via short-lived ?ticket= or Authorization: Bearer <jwt>."""
    username: Optional[str] = None

    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        bearer_token = auth_header[7:].strip()
        try:
            payload = decode_access_token(bearer_token)
            username = payload.get("sub")
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired Bearer token.",
            )
    elif ticket:
        username = consume_sse_ticket(ticket.strip())
        if not username:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired SSE connection ticket.",
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to connect to real-time event stream.",
        )

    stmt = select(User).where(User.username == username)
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive or no longer exists.",
        )
    return user


@router.get(
    "/stream",
    summary="Real-Time Server-Sent Events (SSE) Stream",
    response_class=StreamingResponse,
)
async def event_sse_stream(
    request: Request,
    ticket: Optional[str] = Query(None, description="Short-lived single-use ticket from POST /events/ticket"),
) -> StreamingResponse:
    """Stream real-time Dahua camera VideoLoss and NVR state transitions to authenticated web clients."""
    # Authenticate inside a short-lived DB session so connection returns to pool BEFORE long-lived SSE starts
    async with _open_sse_auth_session(request) as db:
        await _authenticate_sse_request(request, ticket, db)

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
    dependencies=[Depends(get_current_user)],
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
            password=decrypt_secret(nvr.password),
            scheme=getattr(nvr, "scheme", "http") or "http",
        )

    return {
        "success": True,
        "message": f"Reconnecting event stream for NVR #{nvr_id} ({nvr.name})",
    }

