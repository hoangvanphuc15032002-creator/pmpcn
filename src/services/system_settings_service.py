import json
import logging
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_async_session
from src.models.system_setting import SystemSetting

logger = logging.getLogger(__name__)

# Default system settings keys
SETTING_TELEGRAM_BOT_TOKEN = "telegram_bot_token"
SETTING_TELEGRAM_CHAT_ID = "telegram_chat_id"
SETTING_TELEGRAM_ENABLED = "telegram_enabled"
SETTING_TELEGRAM_SHIFT_ALERTS = "telegram_shift_alerts"
SETTING_TELEGRAM_EMERGENCY_ALERTS = "telegram_emergency_alerts"
SETTING_TELEGRAM_CAMERA_ALERTS = "telegram_camera_alerts"
SETTING_CAMERA_POLL_INTERVAL = "camera_poll_interval_seconds"
SETTING_NVR_POLL_INTERVAL = "nvr_poll_interval_minutes"
SETTING_UI_REFRESH_INTERVAL = "ui_refresh_interval_seconds"
SETTING_SHIFT_MORNING_START = "shift_morning_start"       # Default "07:00"
SETTING_SHIFT_AFTERNOON_START = "shift_afternoon_start"   # Default "14:00"
SETTING_NVR_BURN_RATES = "nvr_burn_rates"                 # JSON map {nvr_id: gb_per_hour}

_CACHE: Dict[str, str] = {}


class SystemSettingsService:
    """Service to read and update dynamic system settings stored in the database."""

    @classmethod
    async def get_value(
        cls,
        key: str,
        default: Optional[str] = None,
        db: Optional[AsyncSession] = None,
    ) -> Optional[str]:
        """Fetch setting value directly from DB (updating in-memory fallback cache)."""
        try:
            if db is not None:
                stmt = select(SystemSetting).where(SystemSetting.key == key)
                result = await db.execute(stmt)
                item = result.scalar_one_or_none()
                if item is not None:
                    _CACHE[key] = item.value
                    return item.value
                _CACHE.pop(key, None)
                return default
            else:
                async with get_async_session() as session:
                    stmt = select(SystemSetting).where(SystemSetting.key == key)
                    result = await session.execute(stmt)
                    item = result.scalar_one_or_none()
                    if item is not None:
                        _CACHE[key] = item.value
                        return item.value
                    _CACHE.pop(key, None)
                    return default
        except Exception as exc:
            logger.warning("Could not read setting '%s' from DB: %s", key, exc)
            if key in _CACHE:
                return _CACHE[key]

        return default

    @classmethod
    async def set_value(
        cls,
        key: str,
        value: str,
        description: Optional[str] = None,
        db: Optional[AsyncSession] = None,
    ) -> None:
        """Create or update a setting value in the database and cache."""
        _CACHE[key] = value
        try:
            if db is not None:
                stmt = select(SystemSetting).where(SystemSetting.key == key)
                result = await db.execute(stmt)
                item = result.scalar_one_or_none()
                if item:
                    item.value = value
                    if description:
                        item.description = description
                else:
                    item = SystemSetting(key=key, value=value, description=description)
                    db.add(item)
                await db.commit()
            else:
                async with get_async_session() as session:
                    stmt = select(SystemSetting).where(SystemSetting.key == key)
                    result = await session.execute(stmt)
                    item = result.scalar_one_or_none()
                    if item:
                        item.value = value
                        if description:
                            item.description = description
                    else:
                        item = SystemSetting(key=key, value=value, description=description)
                        session.add(item)
                    await session.commit()
        except Exception as exc:
            logger.error("Failed to save setting '%s': %s", key, exc)
            raise

    @classmethod
    async def get_telegram_config(cls, db: Optional[AsyncSession] = None) -> Dict[str, Any]:
        """Get consolidated Telegram configuration with fallback to settings.py/.env."""
        bot_token = await cls.get_value(SETTING_TELEGRAM_BOT_TOKEN, db=db) or settings.TELEGRAM_BOT_TOKEN or ""
        chat_id = await cls.get_value(SETTING_TELEGRAM_CHAT_ID, db=db) or settings.TELEGRAM_CHAT_ID or ""
        enabled_str = await cls.get_value(SETTING_TELEGRAM_ENABLED, db=db)
        enabled = (enabled_str.lower() == "true") if enabled_str is not None else settings.TELEGRAM_ENABLED
        shift_alerts_str = await cls.get_value(SETTING_TELEGRAM_SHIFT_ALERTS, "true", db=db)
        shift_alerts = shift_alerts_str.lower() == "true"
        emergency_alerts_str = await cls.get_value(SETTING_TELEGRAM_EMERGENCY_ALERTS, "true", db=db)
        emergency_alerts = emergency_alerts_str.lower() == "true"
        camera_alerts_str = await cls.get_value(SETTING_TELEGRAM_CAMERA_ALERTS, "true", db=db)
        camera_alerts = camera_alerts_str.lower() == "true"
        camera_poll_raw = await cls.get_value(
            SETTING_CAMERA_POLL_INTERVAL,
            str(settings.CAMERA_POLL_INTERVAL_SECONDS),
            db=db,
        )
        try:
            camera_poll_interval_seconds = max(15, min(3600, int(camera_poll_raw)))
        except Exception:
            camera_poll_interval_seconds = max(15, settings.CAMERA_POLL_INTERVAL_SECONDS)

        nvr_poll_raw = await cls.get_value(
            SETTING_NVR_POLL_INTERVAL,
            str(settings.NVR_POLL_INTERVAL_MINUTES),
            db=db,
        )
        try:
            nvr_poll_interval_minutes = max(1, min(60, int(nvr_poll_raw)))
        except Exception:
            nvr_poll_interval_minutes = max(1, settings.NVR_POLL_INTERVAL_MINUTES)

        ui_refresh_raw = await cls.get_value(
            SETTING_UI_REFRESH_INTERVAL,
            "30",
            db=db,
        )
        try:
            ui_refresh_interval_seconds = max(10, min(300, int(ui_refresh_raw)))
        except Exception:
            ui_refresh_interval_seconds = 30

        morning_start = await cls.get_value(SETTING_SHIFT_MORNING_START, "07:00", db=db)
        afternoon_start = await cls.get_value(SETTING_SHIFT_AFTERNOON_START, "14:00", db=db)

        # NVR custom burn rates
        burn_rates_raw = await cls.get_value(SETTING_NVR_BURN_RATES, "{}", db=db)
        try:
            burn_rates = json.loads(burn_rates_raw)
        except Exception:
            burn_rates = {}

        return {
            "bot_token": bot_token,
            "chat_id": chat_id,
            "enabled": enabled and bool(bot_token) and bool(chat_id),
            "shift_alerts": shift_alerts,
            "emergency_alerts": emergency_alerts,
            "camera_alerts": camera_alerts,
            "camera_poll_interval_seconds": camera_poll_interval_seconds,
            "nvr_poll_interval_minutes": nvr_poll_interval_minutes,
            "ui_refresh_interval_seconds": ui_refresh_interval_seconds,
            "morning_start": morning_start,
            "afternoon_start": afternoon_start,
            "burn_rates": burn_rates,
            "has_token": bool(bot_token),
            "has_chat_id": bool(chat_id),
        }

    @classmethod
    async def get_polling_config(cls, db: Optional[AsyncSession] = None) -> Dict[str, int]:
        """Return only the dynamic scan/refresh interval settings (safe for all authenticated roles)."""
        cfg = await cls.get_telegram_config(db=db)
        return {
            "camera_poll_interval_seconds": cfg["camera_poll_interval_seconds"],
            "nvr_poll_interval_minutes": cfg["nvr_poll_interval_minutes"],
            "ui_refresh_interval_seconds": cfg["ui_refresh_interval_seconds"],
        }

    @classmethod
    async def update_polling_config(
        cls,
        camera_poll_interval_seconds: Optional[int] = None,
        nvr_poll_interval_minutes: Optional[int] = None,
        ui_refresh_interval_seconds: Optional[int] = None,
        db: Optional[AsyncSession] = None,
    ) -> Dict[str, int]:
        """Update dynamic background scan and UI refresh intervals."""
        if camera_poll_interval_seconds is not None:
            clamped = max(15, min(3600, int(camera_poll_interval_seconds)))
            await cls.set_value(
                SETTING_CAMERA_POLL_INTERVAL,
                str(clamped),
                "Camera Status Background Poll Interval (seconds)",
                db=db,
            )
        if nvr_poll_interval_minutes is not None:
            clamped = max(1, min(60, int(nvr_poll_interval_minutes)))
            await cls.set_value(
                SETTING_NVR_POLL_INTERVAL,
                str(clamped),
                "NVR Storage Watchdog Background Poll Interval (minutes)",
                db=db,
            )
        if ui_refresh_interval_seconds is not None:
            clamped = max(10, min(300, int(ui_refresh_interval_seconds)))
            await cls.set_value(
                SETTING_UI_REFRESH_INTERVAL,
                str(clamped),
                "Web Dashboard Auto-Refresh Interval (seconds)",
                db=db,
            )
        return await cls.get_polling_config(db=db)

    @classmethod
    async def update_telegram_config(
        cls,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
        enabled: Optional[bool] = None,
        shift_alerts: Optional[bool] = None,
        emergency_alerts: Optional[bool] = None,
        camera_alerts: Optional[bool] = None,
        camera_poll_interval_seconds: Optional[int] = None,
        nvr_poll_interval_minutes: Optional[int] = None,
        ui_refresh_interval_seconds: Optional[int] = None,
        morning_start: Optional[str] = None,
        afternoon_start: Optional[str] = None,
        burn_rates: Optional[Dict[str, float]] = None,
        db: Optional[AsyncSession] = None,
    ) -> Dict[str, Any]:
        """Update Telegram and shift alert settings."""
        if bot_token is not None:
            await cls.set_value(SETTING_TELEGRAM_BOT_TOKEN, bot_token.strip(), "Telegram Bot API Token", db=db)
        if chat_id is not None:
            await cls.set_value(SETTING_TELEGRAM_CHAT_ID, chat_id.strip(), "Telegram Destination Chat or Group ID", db=db)
        if enabled is not None:
            await cls.set_value(SETTING_TELEGRAM_ENABLED, "true" if enabled else "false", "Master Telegram Alert Toggle", db=db)
        if shift_alerts is not None:
            await cls.set_value(SETTING_TELEGRAM_SHIFT_ALERTS, "true" if shift_alerts else "false", "Shift Report Broadcast Toggle", db=db)
        if emergency_alerts is not None:
            await cls.set_value(SETTING_TELEGRAM_EMERGENCY_ALERTS, "true" if emergency_alerts else "false", "Critical Low Storage Alert Toggle", db=db)
        if camera_alerts is not None:
            await cls.set_value(SETTING_TELEGRAM_CAMERA_ALERTS, "true" if camera_alerts else "false", "Camera Online/Offline Alert Toggle", db=db)
        if camera_poll_interval_seconds is not None:
            clamped = max(15, min(3600, int(camera_poll_interval_seconds)))
            await cls.set_value(SETTING_CAMERA_POLL_INTERVAL, str(clamped), "Camera Status Background Poll Interval (seconds)", db=db)
        if nvr_poll_interval_minutes is not None:
            clamped = max(1, min(60, int(nvr_poll_interval_minutes)))
            await cls.set_value(SETTING_NVR_POLL_INTERVAL, str(clamped), "NVR Storage Watchdog Background Poll Interval (minutes)", db=db)
        if ui_refresh_interval_seconds is not None:
            clamped = max(10, min(300, int(ui_refresh_interval_seconds)))
            await cls.set_value(SETTING_UI_REFRESH_INTERVAL, str(clamped), "Web Dashboard Auto-Refresh Interval (seconds)", db=db)
        if morning_start is not None:
            await cls.set_value(SETTING_SHIFT_MORNING_START, morning_start.strip(), "Morning Shift Start Time", db=db)
        if afternoon_start is not None:
            await cls.set_value(SETTING_SHIFT_AFTERNOON_START, afternoon_start.strip(), "Afternoon Shift Start Time", db=db)
        if burn_rates is not None:
            await cls.set_value(SETTING_NVR_BURN_RATES, json.dumps(burn_rates), "NVR Burn Rates (GB/h)", db=db)

        return await cls.get_telegram_config(db=db)
