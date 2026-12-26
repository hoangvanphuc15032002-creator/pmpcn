import json
import logging
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_async_session
from src.core.security import decrypt_secret, encrypt_secret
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

# Google Sheets Webhook Sync settings keys
SETTING_GSHEET_ENABLED = "gsheet_enabled"
SETTING_GSHEET_SECRET_TOKEN = "gsheet_secret_token"
SETTING_GSHEET_STORAGE_ENABLED = "gsheet_storage_enabled"
SETTING_GSHEET_STORAGE_WEBHOOK_URL = "gsheet_storage_webhook_url"
SETTING_GSHEET_CAMERA_ENABLED = "gsheet_camera_enabled"
SETTING_GSHEET_CAMERA_WEBHOOK_URL = "gsheet_camera_webhook_url"
SETTING_GSHEET_COLUMN_MAP = "gsheet_column_map"           # JSON map {str(nvr_id): sheet_col_header}
SETTING_GSHEET_PER_DRIVE_MULTILINE = "gsheet_per_drive_multiline"
SETTING_GSHEET_LAST_SYNC = "gsheet_last_sync"             # JSON metadata of most recent sync attempt

# UI Theme & Seasonal Appearance settings
SETTING_UI_APPEARANCE = "ui_appearance_config"            # JSON object: theme_id, show_banner, show_petals, etc.
ALLOWED_UI_THEMES = ("default", "tet_2027")
ALLOWED_UI_COLOR_MODES = ("user", "light", "dark")
DEFAULT_TET_2027_GREETING = "Xuân Đinh Mùi 2027 · An Khang Thịnh Vượng · Vạn Sự Như Ý"

_CACHE: Dict[str, str] = {}


class SystemSettingsService:
    """Service to read and update dynamic system settings stored in the database."""

    @classmethod
    async def get_all_values(
        cls,
        db: Optional[AsyncSession] = None,
    ) -> Dict[str, str]:
        """Fetch all system settings in a single SELECT query (avoiding N+1 key lookups)."""
        try:
            if db is not None:
                result = await db.execute(select(SystemSetting))
                items = result.scalars().all()
            else:
                async with get_async_session() as session:
                    result = await session.execute(select(SystemSetting))
                    items = result.scalars().all()
            values = {item.key: item.value for item in items}
            _CACHE.clear()
            _CACHE.update(values)
            return values
        except Exception as exc:
            logger.warning("Could not read system_settings batch from DB: %s", exc)
            return dict(_CACHE)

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
        """Create or update a setting value in the database and cache.

        When an external AsyncSession `db` is supplied, changes are flushed (not committed)
        so callers keep multi-key updates inside a single atomic request transaction.
        """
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
                await db.flush()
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
                    await session.flush()
        except Exception as exc:
            logger.error("Failed to save setting '%s': %s", key, exc)
            raise

    @classmethod
    async def get_telegram_config(cls, db: Optional[AsyncSession] = None) -> Dict[str, Any]:
        """Get consolidated Telegram configuration in a single DB query with fallback to settings.py/.env."""
        all_vals = await cls.get_all_values(db=db)

        stored_token = all_vals.get(SETTING_TELEGRAM_BOT_TOKEN)
        bot_token = decrypt_secret(stored_token) if stored_token else (settings.TELEGRAM_BOT_TOKEN or "")
        chat_id = all_vals.get(SETTING_TELEGRAM_CHAT_ID) or settings.TELEGRAM_CHAT_ID or ""
        enabled_str = all_vals.get(SETTING_TELEGRAM_ENABLED)
        enabled = (enabled_str.lower() == "true") if enabled_str is not None else settings.TELEGRAM_ENABLED
        shift_alerts_str = all_vals.get(SETTING_TELEGRAM_SHIFT_ALERTS, "true")
        shift_alerts = shift_alerts_str.lower() == "true"
        emergency_alerts_str = all_vals.get(SETTING_TELEGRAM_EMERGENCY_ALERTS, "true")
        emergency_alerts = emergency_alerts_str.lower() == "true"
        camera_alerts_str = all_vals.get(SETTING_TELEGRAM_CAMERA_ALERTS, "true")
        camera_alerts = camera_alerts_str.lower() == "true"
        camera_poll_raw = all_vals.get(
            SETTING_CAMERA_POLL_INTERVAL,
            str(settings.CAMERA_POLL_INTERVAL_SECONDS),
        )
        try:
            camera_poll_interval_seconds = max(15, min(3600, int(camera_poll_raw)))
        except Exception:
            camera_poll_interval_seconds = max(15, settings.CAMERA_POLL_INTERVAL_SECONDS)

        nvr_poll_raw = all_vals.get(
            SETTING_NVR_POLL_INTERVAL,
            str(settings.NVR_POLL_INTERVAL_MINUTES),
        )
        try:
            nvr_poll_interval_minutes = max(1, min(60, int(nvr_poll_raw)))
        except Exception:
            nvr_poll_interval_minutes = max(1, settings.NVR_POLL_INTERVAL_MINUTES)

        ui_refresh_raw = all_vals.get(SETTING_UI_REFRESH_INTERVAL, "30")
        try:
            ui_refresh_interval_seconds = max(10, min(300, int(ui_refresh_raw)))
        except Exception:
            ui_refresh_interval_seconds = 30

        morning_start = all_vals.get(SETTING_SHIFT_MORNING_START, "07:00")
        afternoon_start = all_vals.get(SETTING_SHIFT_AFTERNOON_START, "14:00")

        # NVR custom burn rates
        burn_rates_raw = all_vals.get(SETTING_NVR_BURN_RATES, "{}")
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
        if bot_token is not None and bot_token.strip():
            await cls.set_value(
                SETTING_TELEGRAM_BOT_TOKEN,
                encrypt_secret(bot_token.strip()),
                "Telegram Bot API Token (Encrypted)",
                db=db,
            )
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

    @classmethod
    async def get_google_sheets_config(cls, db: Optional[AsyncSession] = None) -> Dict[str, Any]:
        """Get consolidated Google Sheets Apps Script Webhook configuration in a single DB query."""
        import secrets

        all_vals = await cls.get_all_values(db=db)

        enabled_str = all_vals.get(SETTING_GSHEET_ENABLED, "false")
        enabled = (enabled_str or "false").lower() == "true"

        stored_secret = all_vals.get(SETTING_GSHEET_SECRET_TOKEN, "") or ""
        secret_token = decrypt_secret(stored_secret) if stored_secret else ""
        if not secret_token:
            secret_token = secrets.token_urlsafe(18)
            try:
                await cls.set_value(
                    SETTING_GSHEET_SECRET_TOKEN,
                    encrypt_secret(secret_token),
                    "Shared Secret Token for Google Apps Script Webhooks (Encrypted)",
                    db=db,
                )
            except Exception:
                pass

        storage_enabled_str = all_vals.get(SETTING_GSHEET_STORAGE_ENABLED, "true")
        storage_enabled = (storage_enabled_str or "true").lower() == "true"
        storage_url = (all_vals.get(SETTING_GSHEET_STORAGE_WEBHOOK_URL, "") or "").strip()

        camera_enabled_str = all_vals.get(SETTING_GSHEET_CAMERA_ENABLED, "true")
        camera_enabled = (camera_enabled_str or "true").lower() == "true"
        camera_url = (all_vals.get(SETTING_GSHEET_CAMERA_WEBHOOK_URL, "") or "").strip()

        per_drive_str = all_vals.get(SETTING_GSHEET_PER_DRIVE_MULTILINE, "true")
        per_drive_multiline = (per_drive_str or "true").lower() == "true"

        col_map_raw = all_vals.get(SETTING_GSHEET_COLUMN_MAP, "{}") or "{}"
        try:
            column_map = json.loads(col_map_raw)
            if not isinstance(column_map, dict):
                column_map = {}
        except Exception:
            column_map = {}

        last_sync_raw = all_vals.get(SETTING_GSHEET_LAST_SYNC, "") or ""
        last_sync: Optional[Dict[str, Any]] = None
        if last_sync_raw:
            try:
                parsed = json.loads(last_sync_raw)
                if isinstance(parsed, dict):
                    last_sync = parsed
            except Exception:
                last_sync = None

        return {
            "enabled": enabled,
            "secret_token": secret_token,
            "storage_enabled": storage_enabled,
            "storage_webhook_url": storage_url,
            "camera_enabled": camera_enabled,
            "camera_webhook_url": camera_url,
            "per_drive_multiline": per_drive_multiline,
            "column_map": {str(k): str(v) for k, v in column_map.items()},
            "has_storage_url": bool(storage_url),
            "has_camera_url": bool(camera_url),
            "is_configured": bool(enabled and ((storage_enabled and storage_url) or (camera_enabled and camera_url))),
            "last_sync": last_sync,
        }

    @classmethod
    async def update_google_sheets_config(
        cls,
        enabled: Optional[bool] = None,
        secret_token: Optional[str] = None,
        storage_enabled: Optional[bool] = None,
        storage_webhook_url: Optional[str] = None,
        camera_enabled: Optional[bool] = None,
        camera_webhook_url: Optional[str] = None,
        per_drive_multiline: Optional[bool] = None,
        column_map: Optional[Dict[str, str]] = None,
        last_sync: Optional[Dict[str, Any]] = None,
        db: Optional[AsyncSession] = None,
    ) -> Dict[str, Any]:
        """Persist Google Sheets webhook settings and column mappings."""
        if enabled is not None:
            await cls.set_value(
                SETTING_GSHEET_ENABLED,
                "true" if enabled else "false",
                "Master Toggle for Google Sheets Auto-Sync",
                db=db,
            )
        if secret_token is not None and secret_token.strip():
            await cls.set_value(
                SETTING_GSHEET_SECRET_TOKEN,
                encrypt_secret(secret_token.strip()),
                "Shared Secret Token for Google Apps Script Webhooks (Encrypted)",
                db=db,
            )
        if storage_enabled is not None:
            await cls.set_value(
                SETTING_GSHEET_STORAGE_ENABLED,
                "true" if storage_enabled else "false",
                "Enable HDD Storage Google Sheet Sync",
                db=db,
            )
        if storage_webhook_url is not None:
            await cls.set_value(
                SETTING_GSHEET_STORAGE_WEBHOOK_URL,
                storage_webhook_url.strip(),
                "Apps Script Web App URL for HDD Storage Sheet",
                db=db,
            )
        if camera_enabled is not None:
            await cls.set_value(
                SETTING_GSHEET_CAMERA_ENABLED,
                "true" if camera_enabled else "false",
                "Enable Camera Outage Google Sheet Sync",
                db=db,
            )
        if camera_webhook_url is not None:
            await cls.set_value(
                SETTING_GSHEET_CAMERA_WEBHOOK_URL,
                camera_webhook_url.strip(),
                "Apps Script Web App URL for Camera Daily Status Sheet",
                db=db,
            )
        if per_drive_multiline is not None:
            await cls.set_value(
                SETTING_GSHEET_PER_DRIVE_MULTILINE,
                "true" if per_drive_multiline else "false",
                "Format each physical HDD drive on its own line (free/total)",
                db=db,
            )
        if column_map is not None:
            clean_map = {str(k): str(v).strip() for k, v in column_map.items()}
            await cls.set_value(
                SETTING_GSHEET_COLUMN_MAP,
                json.dumps(clean_map, ensure_ascii=False),
                "Mapping of NVR ID to Google Sheet column header",
                db=db,
            )
        if last_sync is not None:
            await cls.set_value(
                SETTING_GSHEET_LAST_SYNC,
                json.dumps(last_sync, ensure_ascii=False),
                "Most recent Google Sheets shift sync result",
                db=db,
            )

        return await cls.get_google_sheets_config(db=db)

    @classmethod
    async def get_appearance_config(cls, db: Optional[AsyncSession] = None) -> Dict[str, Any]:
        """Retrieve global UI theme & seasonal appearance settings (safe defaults on cold start)."""
        defaults: Dict[str, Any] = {
            "theme_id": "default",
            "show_banner": True,
            "show_petals": True,
            "show_decorations": True,
            "apply_wallboard": True,
            "greeting_text": DEFAULT_TET_2027_GREETING,
            "default_color_mode": "user",
        }
        raw = await cls.get_value(SETTING_UI_APPEARANCE, default=None, db=db)
        if not raw:
            return defaults
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return defaults
        except Exception:
            return defaults

        theme_id = str(parsed.get("theme_id", "default")).strip().lower()
        if theme_id not in ALLOWED_UI_THEMES:
            theme_id = "default"

        color_mode = str(parsed.get("default_color_mode", "user")).strip().lower()
        if color_mode not in ALLOWED_UI_COLOR_MODES:
            color_mode = "user"

        greeting = str(parsed.get("greeting_text") or DEFAULT_TET_2027_GREETING).strip()[:140]
        if not greeting:
            greeting = DEFAULT_TET_2027_GREETING

        return {
            "theme_id": theme_id,
            "show_banner": bool(parsed.get("show_banner", True)),
            "show_petals": bool(parsed.get("show_petals", True)),
            "show_decorations": bool(parsed.get("show_decorations", True)),
            "apply_wallboard": bool(parsed.get("apply_wallboard", True)),
            "greeting_text": greeting,
            "default_color_mode": color_mode,
        }

    @classmethod
    async def update_appearance_config(
        cls,
        theme_id: Optional[str] = None,
        show_banner: Optional[bool] = None,
        show_petals: Optional[bool] = None,
        show_decorations: Optional[bool] = None,
        apply_wallboard: Optional[bool] = None,
        greeting_text: Optional[str] = None,
        default_color_mode: Optional[str] = None,
        db: Optional[AsyncSession] = None,
    ) -> Dict[str, Any]:
        """Persist global UI theme & seasonal appearance configuration."""
        current = await cls.get_appearance_config(db=db)

        if theme_id is not None:
            cand = str(theme_id).strip().lower()
            if cand not in ALLOWED_UI_THEMES:
                raise ValueError(f"Unsupported theme_id '{cand}'. Allowed: {', '.join(ALLOWED_UI_THEMES)}")
            current["theme_id"] = cand

        if show_banner is not None:
            current["show_banner"] = bool(show_banner)
        if show_petals is not None:
            current["show_petals"] = bool(show_petals)
        if show_decorations is not None:
            current["show_decorations"] = bool(show_decorations)
        if apply_wallboard is not None:
            current["apply_wallboard"] = bool(apply_wallboard)
        if greeting_text is not None:
            clean_txt = str(greeting_text).strip()[:140]
            current["greeting_text"] = clean_txt or DEFAULT_TET_2027_GREETING
        if default_color_mode is not None:
            cand_mode = str(default_color_mode).strip().lower()
            if cand_mode in ALLOWED_UI_COLOR_MODES:
                current["default_color_mode"] = cand_mode

        await cls.set_value(
            SETTING_UI_APPEARANCE,
            json.dumps(current, ensure_ascii=False),
            "Global UI theme & seasonal holiday appearance configuration",
            db=db,
        )
        return current
