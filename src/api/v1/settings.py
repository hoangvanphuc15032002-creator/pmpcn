from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import (
    get_current_user,
    get_db,
    require_admin_or_super as require_admin_or_above,
    require_manager_or_above,
)
from src.integrations.telegram_client import telegram_client
from src.services.camera_monitor import camera_monitor_service
from src.services.shift_service import ShiftService
from src.services.storage_watchdog import storage_watchdog
from src.services.system_settings_service import SystemSettingsService

router = APIRouter(
    prefix="/settings",
    tags=["System & Telegram Settings"],
)


class PollingConfigRequest(BaseModel):
    camera_poll_interval_seconds: Optional[int] = Field(
        None, ge=15, le=3600, description="Camera Online/Offline background scan interval (seconds)"
    )
    nvr_poll_interval_minutes: Optional[int] = Field(
        None, ge=1, le=60, description="NVR HDD storage background scan interval (minutes)"
    )
    ui_refresh_interval_seconds: Optional[int] = Field(
        None, ge=10, le=300, description="Web Dashboard auto-refresh interval (seconds)"
    )


class TelegramConfigRequest(BaseModel):
    bot_token: Optional[str] = Field(None, description="Telegram Bot API Token from @BotFather")
    chat_id: Optional[str] = Field(None, description="Telegram Group or Channel Chat ID")
    enabled: Optional[bool] = Field(None, description="Master toggle for Telegram notifications")
    shift_alerts: Optional[bool] = Field(None, description="Send automatic shift start reports")
    emergency_alerts: Optional[bool] = Field(None, description="Send critical insufficient storage alerts")
    camera_alerts: Optional[bool] = Field(None, description="Send camera offline/restored alerts")
    camera_poll_interval_seconds: Optional[int] = Field(None, ge=15, le=3600, description="Camera poll interval in seconds")
    nvr_poll_interval_minutes: Optional[int] = Field(None, ge=1, le=60, description="NVR HDD poll interval in minutes")
    ui_refresh_interval_seconds: Optional[int] = Field(None, ge=10, le=300, description="Web UI refresh interval in seconds")
    morning_start: Optional[str] = Field(None, description="Morning shift start time (HH:MM)")
    afternoon_start: Optional[str] = Field(None, description="Afternoon shift start time (HH:MM)")
    burn_rates: Optional[Dict[str, float]] = Field(None, description="Custom burn rates per NVR ID in GB/h")


class TelegramTestRequest(BaseModel):
    bot_token: Optional[str] = Field(None, description="Optional override Bot Token to test")
    chat_id: Optional[str] = Field(None, description="Optional override Chat ID to test")


@router.get(
    "/polling",
    summary="Get Dynamic Scan & Auto-Refresh Intervals",
    dependencies=[Depends(get_current_user)],
)
async def get_polling_settings(
    db: AsyncSession = Depends(get_db),
) -> Dict[str, int]:
    """Retrieve current background scan intervals for Cameras, NVR HDDs, and Web UI."""
    return await SystemSettingsService.get_polling_config(db=db)


@router.post(
    "/polling",
    summary="Update Dynamic Scan & Auto-Refresh Intervals",
    dependencies=[Depends(require_manager_or_above)],
)
async def update_polling_settings(
    req: PollingConfigRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Update background scan & UI refresh intervals and wake active background pollers immediately."""
    updated = await SystemSettingsService.update_polling_config(
        camera_poll_interval_seconds=req.camera_poll_interval_seconds,
        nvr_poll_interval_minutes=req.nvr_poll_interval_minutes,
        ui_refresh_interval_seconds=req.ui_refresh_interval_seconds,
        db=db,
    )
    if req.camera_poll_interval_seconds is not None:
        camera_monitor_service.notify_config_changed()
    if req.nvr_poll_interval_minutes is not None:
        storage_watchdog.notify_config_changed()

    return {
        "success": True,
        "message": "Đã lưu và áp dụng chu kỳ quét mới ngay lập tức!",
        "config": updated,
    }


@router.get(
    "/telegram",
    summary="Get Telegram and Shift Alert Configuration",
    dependencies=[Depends(require_admin_or_above)],
)
async def get_telegram_settings(
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieve current Telegram configuration and status."""
    cfg = await SystemSettingsService.get_telegram_config(db=db)
    raw_token = cfg.get("bot_token", "")
    masked_token = (
        f"{raw_token[:6]}...{raw_token[-4:]}" if len(raw_token) > 12 else ("******" if raw_token else "")
    )

    return {
        **cfg,
        "bot_token_masked": masked_token,
    }


@router.post(
    "/telegram",
    summary="Update Telegram and Shift Alert Configuration",
    dependencies=[Depends(require_admin_or_above)],
)
async def update_telegram_settings(
    req: TelegramConfigRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Save Telegram credentials, shift hours, polling intervals, and alert preferences."""
    updated = await SystemSettingsService.update_telegram_config(
        bot_token=req.bot_token,
        chat_id=req.chat_id,
        enabled=req.enabled,
        shift_alerts=req.shift_alerts,
        emergency_alerts=req.emergency_alerts,
        camera_alerts=req.camera_alerts,
        camera_poll_interval_seconds=req.camera_poll_interval_seconds,
        nvr_poll_interval_minutes=req.nvr_poll_interval_minutes,
        ui_refresh_interval_seconds=req.ui_refresh_interval_seconds,
        morning_start=req.morning_start,
        afternoon_start=req.afternoon_start,
        burn_rates=req.burn_rates,
        db=db,
    )
    if req.camera_poll_interval_seconds is not None:
        camera_monitor_service.notify_config_changed()
    if req.nvr_poll_interval_minutes is not None:
        storage_watchdog.notify_config_changed()

    raw_token = updated.get("bot_token", "")
    masked_token = (
        f"{raw_token[:6]}...{raw_token[-4:]}" if len(raw_token) > 12 else ("******" if raw_token else "")
    )
    return {
        "success": True,
        "message": "Cấu hình Telegram & chu kỳ quét đã được cập nhật thành công!",
        "config": {
            **updated,
            "bot_token_masked": masked_token,
        },
    }


@router.post(
    "/telegram/test",
    summary="Test Telegram Bot Connection and Send Ping",
    dependencies=[Depends(require_admin_or_above)],
)
async def test_telegram_connection(
    req: TelegramTestRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Validate Bot Token and send a test message to the configured or provided Chat ID."""
    cfg = await SystemSettingsService.get_telegram_config(db=db)
    token = (req.bot_token.strip() if req.bot_token else None) or cfg.get("bot_token", "")
    chat = (req.chat_id.strip() if req.chat_id else None) or cfg.get("chat_id", "")

    if not token or not chat:
        return {
            "success": False,
            "message": "Vui lòng nhập Bot Token và Chat ID trước khi kiểm tra kết nối!",
        }

    return await telegram_client.test_connection(bot_token=token, chat_id=chat)


@router.post(
    "/telegram/send-test-report",
    summary="Send a Live Test Shift Report to Telegram",
    dependencies=[Depends(require_admin_or_above)],
)
async def send_test_shift_report(
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Execute shift audit and immediately dispatch the report to the Telegram group."""
    result = await ShiftService.perform_shift_inspection(db=db, send_telegram=True)
    return {
        "success": result.get("telegram_sent", False),
        "message": "Đã thực hiện kiểm tra và gửi báo cáo ca trực vào nhóm Telegram!"
        if result.get("telegram_sent")
        else "Đã kiểm tra nhưng chưa thể gửi Telegram (vui lòng kiểm tra lại Bot Token, Chat ID và quyền của bot trong nhóm).",
        "result": result,
    }
