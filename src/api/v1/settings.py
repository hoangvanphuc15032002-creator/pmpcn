from datetime import date
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import (
    get_current_user,
    get_db,
    require_admin_or_super as require_admin_or_above,
    require_manager_or_above,
)
from src.integrations.telegram_client import telegram_client
from src.models.nvr import NVR
from src.models.shift_inspection import ShiftType
from src.services.camera_monitor import camera_monitor_service, scan_all_nvrs_cameras
from src.services.google_sheets_service import (
    GoogleSheetsService,
    format_month_sheet_name,
    suggest_sheet_column_name,
)
from src.services.nvr_poller import poll_all_nvrs_storage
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


class GoogleSheetsConfigRequest(BaseModel):
    enabled: Optional[bool] = None
    secret_token: Optional[str] = None
    storage_enabled: Optional[bool] = None
    storage_webhook_url: Optional[str] = None
    camera_enabled: Optional[bool] = None
    camera_webhook_url: Optional[str] = None
    per_drive_multiline: Optional[bool] = None
    column_map: Optional[Dict[str, str]] = None


class GoogleSheetsTestRequest(BaseModel):
    target: str = Field(default="storage", description="storage | camera")
    webhook_url: Optional[str] = None
    secret_token: Optional[str] = None


class GoogleSheetsSyncNowRequest(BaseModel):
    shift_type: Optional[str] = Field(None, description="MORNING, AFTERNOON, or null for auto-detect")
    inspection_date: Optional[str] = Field(None, description="YYYY-MM-DD or null for today")
    poll_live: bool = Field(True, description="Refresh live HDD & Camera statuses before writing to Sheet")
    overwrite_note: bool = Field(False, description="Overwrite manual notes in Camera sheet if cell is non-empty")
    sync_storage: bool = Field(True)
    sync_camera: bool = Field(True)


class AppearanceConfigRequest(BaseModel):
    theme_id: Optional[str] = Field(None, description="Active UI theme preset: default | tet_2027")
    show_banner: Optional[bool] = Field(None, description="Show festive holiday banner & countdown")
    show_petals: Optional[bool] = Field(None, description="Show floating peach & apricot blossom petals")
    show_decorations: Optional[bool] = Field(None, description="Show peach & apricot branches, red lanterns, lì xì & bánh chưng")
    apply_wallboard: Optional[bool] = Field(None, description="Apply seasonal palette to Fullscreen TV Wallboard")
    greeting_text: Optional[str] = Field(None, max_length=140, description="Custom festive greeting message")
    default_color_mode: Optional[str] = Field(None, description="Preferred color mode: user | light | dark")


@router.get(
    "/appearance",
    summary="Get Active UI Theme & Seasonal Appearance Settings",
)
async def get_appearance_settings(
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return global non-sensitive UI theme settings (also applied to Login & TV Wallboard)."""
    return await SystemSettingsService.get_appearance_config(db=db)


@router.post(
    "/appearance",
    summary="Update Active UI Theme & Seasonal Appearance Settings",
    dependencies=[Depends(require_admin_or_above)],
)
async def update_appearance_settings(
    req: AppearanceConfigRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Update global UI theme preset and seasonal customization options (Admin / Super Admin)."""
    try:
        updated = await SystemSettingsService.update_appearance_config(
            theme_id=req.theme_id,
            show_banner=req.show_banner,
            show_petals=req.show_petals,
            show_decorations=req.show_decorations,
            apply_wallboard=req.apply_wallboard,
            greeting_text=req.greeting_text,
            default_color_mode=req.default_color_mode,
            db=db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    label = "Tết Đinh Mùi 2027" if updated.get("theme_id") == "tet_2027" else "Mặc định Doanh nghiệp"
    return {
        "success": True,
        "message": f"Đã lưu và áp dụng chủ đề '{label}' cho toàn hệ thống!",
        "config": updated,
    }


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
    safe_cfg = {k: v for k, v in cfg.items() if k != "bot_token"}

    return {
        **safe_cfg,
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
    safe_updated = {k: v for k, v in updated.items() if k != "bot_token"}
    return {
        "success": True,
        "message": "Cấu hình Telegram & chu kỳ quét đã được cập nhật thành công!",
        "config": {
            **safe_updated,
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


@router.get(
    "/google-sheets",
    summary="Get Google Sheets Webhook Configuration & NVR Column Mapping",
    dependencies=[Depends(require_admin_or_above)],
)
async def get_google_sheets_settings(
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieve Google Sheets integration settings along with current NVRs for column mapping."""
    cfg = await SystemSettingsService.get_google_sheets_config(db=db)
    nvrs = list((await db.execute(select(NVR).order_by(NVR.id.asc()))).scalars().all())
    saved_map = cfg.get("column_map") or {}

    nvr_mappings: List[Dict[str, Any]] = []
    for nvr in nvrs:
        key = str(nvr.id)
        suggested = suggest_sheet_column_name(nvr.name)
        current_col = saved_map[key] if key in saved_map else suggested
        nvr_mappings.append({
            "nvr_id": nvr.id,
            "nvr_name": nvr.name,
            "ip": nvr.ip,
            "check_storage": bool(getattr(nvr, "check_storage", True)),
            "suggested_column": suggested,
            "column_name": current_col,
        })

    return {
        **cfg,
        "current_month_sheet": format_month_sheet_name(date.today()),
        "nvr_mappings": nvr_mappings,
    }


@router.post(
    "/google-sheets",
    summary="Update Google Sheets Webhook Configuration",
    dependencies=[Depends(require_admin_or_above)],
)
async def update_google_sheets_settings(
    req: GoogleSheetsConfigRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Save Google Sheets Apps Script webhook URLs, secret token, and NVR-to-column mapping."""
    updated = await SystemSettingsService.update_google_sheets_config(
        enabled=req.enabled,
        secret_token=req.secret_token,
        storage_enabled=req.storage_enabled,
        storage_webhook_url=req.storage_webhook_url,
        camera_enabled=req.camera_enabled,
        camera_webhook_url=req.camera_webhook_url,
        per_drive_multiline=req.per_drive_multiline,
        column_map=req.column_map,
        db=db,
    )
    return {
        "success": True,
        "message": "Đã lưu cấu hình tích hợp Google Sheets thành công!",
        "config": updated,
    }


@router.get(
    "/google-sheets/scripts",
    summary="Get Ready-to-Paste Google Apps Script Code for Both Sheets",
    dependencies=[Depends(require_admin_or_above)],
)
async def get_google_sheets_scripts(
    secret_override: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return customized Google Apps Script source for File 1 (HDD Storage) and File 2 (Camera Outages)."""
    cfg = await SystemSettingsService.get_google_sheets_config(db=db)
    token = (secret_override or "").strip() or cfg.get("secret_token", "")
    return {
        "secret_token": token,
        "current_month_sheet": format_month_sheet_name(date.today()),
        "storage_script": GoogleSheetsService.generate_storage_apps_script(token),
        "camera_script": GoogleSheetsService.generate_camera_apps_script(token),
    }


@router.post(
    "/google-sheets/test",
    summary="Test Connection to a Google Apps Script Web App Webhook",
    dependencies=[Depends(require_admin_or_above)],
)
async def test_google_sheets_webhook(
    req: GoogleSheetsTestRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Send a ping request to verify deployment URL, 'Anyone' access level, and secret token."""
    cfg = await SystemSettingsService.get_google_sheets_config(db=db)
    kind = "camera" if (req.target or "").lower() == "camera" else "storage"
    url = (req.webhook_url or "").strip() or (
        cfg.get("camera_webhook_url", "") if kind == "camera" else cfg.get("storage_webhook_url", "")
    )
    token = (req.secret_token or "").strip() or cfg.get("secret_token", "")
    return await GoogleSheetsService.test_webhook(url, token, sheet_kind=kind)


@router.post(
    "/google-sheets/sync-now",
    summary="Sync Current (or Specified) Shift Data to Google Sheets Immediately",
    dependencies=[Depends(require_manager_or_above)],
)
async def sync_google_sheets_now(
    req: Optional[GoogleSheetsSyncNowRequest] = None,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Optionally poll live HDD & camera states, then write shift data directly to Google Sheets."""
    payload = req or GoogleSheetsSyncNowRequest()

    shift_enum: Optional[ShiftType] = None
    if payload.shift_type:
        upper = payload.shift_type.strip().upper()
        if upper in (ShiftType.MORNING.value, ShiftType.AFTERNOON.value):
            shift_enum = ShiftType(upper)

    target_date: Optional[date] = None
    if payload.inspection_date:
        try:
            target_date = date.fromisoformat(payload.inspection_date.strip())
        except ValueError:
            return {"success": False, "message": "Định dạng ngày không hợp lệ (cần YYYY-MM-DD)."}

    if payload.poll_live:
        if payload.sync_storage:
            try:
                await poll_all_nvrs_storage(db=db, send_alerts=False)
            except Exception:
                pass
        if payload.sync_camera:
            try:
                await scan_all_nvrs_cameras(
                    db=db,
                    refresh_meta=False,
                    send_alerts=False,
                    record_history=False,
                    is_background=False,
                )
            except Exception:
                pass

    return await GoogleSheetsService.sync_shift(
        db=db,
        shift_type=shift_enum,
        target_date=target_date,
        force=True,
        overwrite_note=payload.overwrite_note,
        sync_storage=payload.sync_storage,
        sync_camera=payload.sync_camera,
    )
