import html
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

import httpx

from src.core.config import settings

logger = logging.getLogger(__name__)


class TelegramClient:
    """Async client for sending operational alerts and shift reports to Telegram."""

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> None:
        self._static_bot_token = bot_token
        self._static_chat_id = chat_id
        self._static_enabled = enabled

    async def get_credentials(self) -> Dict[str, Any]:
        """Resolve current active credentials from dynamic DB settings, falling back to static/env."""
        try:
            from src.services.system_settings_service import SystemSettingsService
            cfg = await SystemSettingsService.get_telegram_config()
            bot_token = cfg.get("bot_token") or self._static_bot_token or settings.TELEGRAM_BOT_TOKEN or ""
            chat_id = cfg.get("chat_id") or self._static_chat_id or settings.TELEGRAM_CHAT_ID or ""
            enabled = cfg.get("enabled", False)
            shift_alerts = cfg.get("shift_alerts", True)
            emergency_alerts = cfg.get("emergency_alerts", True)
            return {
                "bot_token": bot_token,
                "chat_id": chat_id,
                "enabled": enabled,
                "shift_alerts": shift_alerts,
                "emergency_alerts": emergency_alerts,
            }
        except Exception as exc:
            logger.warning("Could not load dynamic Telegram settings from DB: %s", exc)
            bot_token = self._static_bot_token or settings.TELEGRAM_BOT_TOKEN or ""
            chat_id = self._static_chat_id or settings.TELEGRAM_CHAT_ID or ""
            enabled = (
                self._static_enabled
                if self._static_enabled is not None
                else (settings.TELEGRAM_ENABLED and bool(bot_token) and bool(chat_id))
            )
            return {
                "bot_token": bot_token,
                "chat_id": chat_id,
                "enabled": enabled,
                "shift_alerts": True,
                "emergency_alerts": True,
            }

    async def send_message(
        self,
        text: str,
        parse_mode: str = "HTML",
        custom_bot_token: Optional[str] = None,
        custom_chat_id: Optional[str] = None,
    ) -> bool:
        """Send formatted message to configured Telegram chat."""
        if custom_bot_token and custom_chat_id:
            bot_token = custom_bot_token
            chat_id = custom_chat_id
            is_enabled = True
        else:
            creds = await self.get_credentials()
            bot_token = custom_bot_token or creds["bot_token"]
            chat_id = custom_chat_id or creds["chat_id"]
            is_enabled = creds["enabled"] if not custom_bot_token else True

        if not is_enabled:
            logger.debug("Telegram alerting is disabled or not configured; skipping notification.")
            return False

        if not bot_token or not chat_id:
            logger.warning("Telegram bot token or chat ID is missing; cannot send alert.")
            return False

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(url, json=payload)
                if response.status_code == 200:
                    logger.info("Telegram alert sent successfully.")
                    return True
                else:
                    logger.error(
                        "Failed to send Telegram alert: HTTP %d - %s",
                        response.status_code,
                        response.text,
                    )
                    return False
        except Exception as exc:
            logger.error("Exception occurred while sending Telegram alert: %s", exc)
            return False

    async def test_connection(
        self,
        bot_token: str,
        chat_id: str,
    ) -> Dict[str, Any]:
        """Test Telegram bot connection and send test ping message."""
        if not bot_token or not chat_id:
            return {"success": False, "message": "Bot Token và Chat ID không được để trống!"}

        # 1. Check Bot validity via getMe
        bot_info = {}
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(f"https://api.telegram.org/bot{bot_token}/getMe")
                if resp.status_code != 200:
                    return {
                        "success": False,
                        "message": f"Bot Token không hợp lệ! HTTP {resp.status_code}: {resp.text}",
                    }
                bot_data = resp.json()
                if bot_data.get("ok"):
                    bot_info = bot_data.get("result", {})
        except Exception as exc:
            return {"success": False, "message": f"Không thể kết nối Telegram API: {exc}"}

        # 2. Send test message to Chat ID
        bot_name = bot_info.get("first_name", "NVR SOC Bot")
        bot_username = bot_info.get("username", "bot")
        time_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

        test_msg = (
            "🤖 <b>THÔNG BÁO KIỂM TRA KẾT NỐI TELEGRAM BOT</b>\n"
            "────────────────────────\n"
            f"✅ <b>Hệ thống:</b> NVR SOC Surveillance Center\n"
            f"👤 <b>Bot:</b> {html.escape(bot_name)} (@{html.escape(bot_username)})\n"
            f"🆔 <b>Chat/Group ID:</b> <code>{html.escape(chat_id)}</code>\n"
            f"⏰ <b>Thời gian:</b> <code>{time_str}</code>\n"
            "────────────────────────\n"
            "🎉 <i>Kết nối thành công! Hệ thống sẵn sàng gửi báo cáo ca trực và cảnh báo dung lượng ổ cứng.</i>"
        )

        sent = await self.send_message(
            text=test_msg,
            custom_bot_token=bot_token,
            custom_chat_id=chat_id,
        )

        if sent:
            return {
                "success": True,
                "message": f"Kết nối thành công! Đã gửi tin nhắn thử nghiệm tới nhóm (Bot: @{bot_username}).",
                "bot": bot_info,
            }
        else:
            return {
                "success": False,
                "message": "Bot Token hợp lệ nhưng không thể gửi tin nhắn tới Chat ID. Hãy chắc chắn bạn đã thêm bot vào nhóm và cấp quyền gửi tin nhắn!",
            }

    async def send_shift_overview_report(
        self,
        shift_label: str,
        shift_duration_hours: float,
        date_str: str,
        nvr_reports: List[Dict[str, Any]],
        total_nvrs: int,
        safe_count: int,
        warning_count: int,
    ) -> bool:
        """Send comprehensive shift start storage report for all NVRs to Telegram group."""
        creds = await self.get_credentials()
        if not creds.get("shift_alerts", True):
            logger.info("Shift alerts are disabled in settings; skipping broadcast.")
            return False

        header_icon = "📋" if warning_count == 0 else "⚠️"
        msg_lines = [
            f"{header_icon} <b>BÁO CÁO DUNG LƯỢNG ĐẦU CA TRỰC</b>",
            "────────────────────────",
            f"📅 <b>Ngày kiểm tra:</b> <code>{date_str}</code>",
            f"⏰ <b>Ca trực:</b> <b>{html.escape(shift_label)}</b> ({shift_duration_hours:.0f} tiếng)",
            "────────────────────────",
        ]

        for item in nvr_reports:
            name = item["name"]
            ip = item["ip"]
            free_g = item["free_gb"]
            tot_g = item["total_gb"]
            pct_free = item["pct_free"]
            burn = item["burn_rate_gb_h"]
            req = item["required_gb"]
            is_ok = item["is_sufficient"]
            rem_h = item["hours_remaining"]

            icon = "✅" if is_ok else "❌"
            eval_text = "ĐỦ DUNG LƯỢNG" if is_ok else f"THIẾU {item['shortfall_gb']:.1f} GB ⚠️"

            rem_str = f"{rem_h:.1f}h" if rem_h < 999 else ">1000h"

            msg_lines.append(
                f"{icon} <b>{html.escape(name)}</b> (<code>{html.escape(ip)}</code>):\n"
                f"   • Trống: <b>{free_g:.1f} GB</b> / {tot_g:.1f} GB ({pct_free:.1f}%)\n"
                f"   • Tiêu hao: ~{burn:.1f} GB/h | Cần ca: {req:.1f} GB\n"
                f"   • Đánh giá: <b>{eval_text}</b> (Còn ~{rem_str})"
            )

        msg_lines.append("────────────────────────")
        if warning_count == 0:
            msg_lines.append(f"🟢 <b>Kết luận:</b> <b>{safe_count}/{total_nvrs}</b> đầu ghi ĐỦ dung lượng cho ca trực này.")
        else:
            msg_lines.append(
                f"🔴 <b>CẢNH BÁO:</b> Có <b>{warning_count}/{total_nvrs}</b> đầu ghi NGUY CƠ KHÔNG ĐỦ DUNG LƯỢNG!\n"
                f"<i>(Xem thông báo cảnh báo chi tiết bên dưới để xử lý ngay)</i>"
            )

        full_message = "\n".join(msg_lines)
        return await self.send_message(full_message)

    async def send_shift_insufficient_alert(
        self,
        shift_label: str,
        shift_duration_hours: float,
        date_str: str,
        nvr_name: str,
        ip: str,
        port: int,
        location: Optional[str],
        free_gb: float,
        total_gb: float,
        burn_rate_gb_h: float,
        required_gb: float,
        shortfall_gb: float,
        hours_remaining: float,
    ) -> bool:
        """Send dedicated critical warning alert when an NVR lacks sufficient storage for the shift."""
        creds = await self.get_credentials()
        if not creds.get("emergency_alerts", True):
            logger.info("Emergency alerts are disabled in settings; skipping insufficient alert.")
            return False

        loc_str = f"📍 <b>Vị trí:</b> {html.escape(location)}\n" if location else ""

        msg = (
            "🚨 <b>CẢNH BÁO NGUY CƠ: ĐẦU GHI KHÔNG ĐỦ DUNG LƯỢNG CHO CA TRỰC!</b>\n"
            "────────────────────────\n"
            f"📹 <b>Thiết bị:</b> <b>{html.escape(nvr_name)}</b>\n"
            f"🌐 <b>Địa chỉ:</b> <code>{html.escape(ip)}:{port}</code>\n"
            f"{loc_str}"
            f"⏰ <b>Ca trực:</b> <b>{html.escape(shift_label)}</b> ({shift_duration_hours:.0f} tiếng)\n"
            f"📅 <b>Thời gian kiểm tra:</b> <code>{date_str}</code>\n"
            "────────────────────────\n"
            f"💾 <b>Dung lượng còn trống:</b> <pre>{free_gb:.1f} GB</pre> (Tổng: {total_gb:.1f} GB)\n"
            f"⚡ <b>Tốc độ tiêu hao dự kiến:</b> ~{burn_rate_gb_h:.1f} GB/giờ\n"
            f"📊 <b>Dung lượng cần cho ca:</b> ~{required_gb:.1f} GB\n"
            f"❌ <b>Dự kiến thiếu hụt:</b> <b>{shortfall_gb:.1f} GB</b>\n"
            f"⏱️ <b>Thời gian ghi còn lại:</b> <b>Chỉ ~{hours_remaining:.1f} giờ</b> (Sẽ đầy trước khi hết ca!)\n"
            "────────────────────────\n"
            "⚠️ <b>YÊU CẦU XỬ LÝ:</b>\n"
            "<i>Kỹ thuật viên ca trực cần kiểm tra ngay cấu hình ghi đè (Overwrite / FIFO), backup dữ liệu hoặc bổ sung ổ cứng trước khi mất dữ liệu giám sát!</i>"
        )
        return await self.send_message(msg)

    async def send_nvr_offline_alert(
        self,
        nvr_name: str,
        ip: str,
        port: int,
        location: Optional[str],
        error_detail: Optional[str] = None,
    ) -> bool:
        """Send alert when an NVR becomes unreachable."""
        loc_str = f"📍 <b>Location:</b> {html.escape(location)}\n" if location else ""
        err_str = f"⚠️ <b>Error:</b> {html.escape(error_detail)}\n" if error_detail else ""
        msg = (
            "🚨 <b>CRITICAL: NVR OFFLINE DETECTED</b>\n\n"
            f"📹 <b>Device:</b> {html.escape(nvr_name)}\n"
            f"🌐 <b>Address:</b> <code>{html.escape(ip)}:{port}</code>\n"
            f"{loc_str}"
            f"{err_str}"
            "⏱️ <i>Action: Please verify physical network connection and power supply.</i>"
        )
        return await self.send_message(msg)

    async def send_nvr_restored_alert(
        self,
        nvr_name: str,
        ip: str,
        port: int,
        location: Optional[str],
    ) -> bool:
        """Send notification when an NVR recovers online."""
        loc_str = f"📍 <b>Location:</b> {html.escape(location)}\n" if location else ""
        msg = (
            "✅ <b>RESOLVED: NVR BACK ONLINE</b>\n\n"
            f"📹 <b>Device:</b> {html.escape(nvr_name)}\n"
            f"🌐 <b>Address:</b> <code>{html.escape(ip)}:{port}</code>\n"
            f"{loc_str}"
            "⏱️ <i>Device is responding normally to CGI health queries.</i>"
        )
        return await self.send_message(msg)

    async def send_hdd_error_alert(
        self,
        nvr_name: str,
        ip: str,
        errors: List[Dict[str, Any]],
        location: Optional[str] = None,
    ) -> bool:
        """Send alert when storage drive failures or degradation are detected."""
        loc_str = f"📍 <b>Location:</b> {html.escape(location)}\n" if location else ""
        error_lines = []
        for err in errors:
            drive_id = err.get("id") or err.get("path") or "Unknown"
            state = err.get("state", "Error")
            error_lines.append(f"• Drive <code>{html.escape(str(drive_id))}</code>: State <b>{html.escape(str(state))}</b>")

        details_str = "\n".join(error_lines)
        msg = (
            "💾 <b>CRITICAL: NVR STORAGE (HDD) ERROR</b>\n\n"
            f"📹 <b>Device:</b> {html.escape(nvr_name)}\n"
            f"🌐 <b>Address:</b> <code>{html.escape(ip)}</code>\n"
            f"{loc_str}\n"
            f"<b>Failed Disks:</b>\n{details_str}\n\n"
            "⚠️ <i>Action: Storage degradation may cause loss of surveillance recording! Immediate inspection recommended.</i>"
        )
        return await self.send_message(msg)

    async def send_video_loss_alert(
        self,
        nvr_name: str,
        ip: str,
        offline_channels: List[int],
        location: Optional[str] = None,
        camera_name: Optional[str] = None,
        camera_ip: Optional[str] = None,
        source_label: Optional[str] = None,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        """Send alert when video loss is detected on one or more camera channels."""
        loc_str = f"📍 <b>Vị trí:</b> {html.escape(location)}\n" if location else ""
        channels_str = ", ".join(f"CH-{ch:02d}" for ch in offline_channels)
        cam_str = f" ({html.escape(camera_name)})" if camera_name else ""
        cam_ip_str = f"🔗 <b>IP Camera:</b> <code>{html.escape(camera_ip)}</code>\n" if camera_ip else ""
        src_str = html.escape(source_label or "Đầu ghi đẩy sự kiện trực tiếp (eventManager.cgi)")
        time_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        msg = (
            "🚨 <b>CẢNH BÁO: CAMERA MẤT TÍN HIỆU (VIDEO LOSS)</b>\n"
            "────────────────────────\n"
            f"📹 <b>Đầu ghi:</b> <b>{html.escape(nvr_name)}</b>\n"
            f"🌐 <b>Địa chỉ IP:</b> <code>{html.escape(ip)}</code>\n"
            f"{loc_str}"
            f"📷 <b>Kênh mất tín hiệu:</b> <code>{html.escape(channels_str)}</code>{cam_str}\n"
            f"{cam_ip_str}"
            f"⏰ <b>Thời gian:</b> <code>{time_str}</code>\n"
            "────────────────────────\n"
            f"🔍 <i>Nguồn: {src_str}. Vui lòng kiểm tra nguồn, switch PoE hoặc dây tín hiệu camera!</i>"
        )
        return await self.send_message(msg, custom_bot_token=bot_token, custom_chat_id=chat_id)

    async def send_video_restored_alert(
        self,
        nvr_name: str,
        ip: str,
        restored_channels: List[int],
        location: Optional[str] = None,
        camera_name: Optional[str] = None,
        camera_ip: Optional[str] = None,
        source_label: Optional[str] = None,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        """Send notification when camera channels recover from video loss."""
        loc_str = f"📍 <b>Vị trí:</b> {html.escape(location)}\n" if location else ""
        channels_str = ", ".join(f"CH-{ch:02d}" for ch in restored_channels)
        cam_str = f" ({html.escape(camera_name)})" if camera_name else ""
        cam_ip_str = f"🔗 <b>IP Camera:</b> <code>{html.escape(camera_ip)}</code>\n" if camera_ip else ""
        time_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        msg = (
            "✅ <b>KHÔI PHỤC TÍN HIỆU CAMERA</b>\n"
            "────────────────────────\n"
            f"📹 <b>Đầu ghi:</b> <b>{html.escape(nvr_name)}</b>\n"
            f"🌐 <b>Địa chỉ IP:</b> <code>{html.escape(ip)}</code>\n"
            f"{loc_str}"
            f"📷 <b>Kênh đã có hình lại:</b> <code>{html.escape(channels_str)}</code>{cam_str}\n"
            f"{cam_ip_str}"
            f"⏰ <b>Thời gian:</b> <code>{time_str}</code>"
        )
        return await self.send_message(msg, custom_bot_token=bot_token, custom_chat_id=chat_id)

    async def send_storage_anomaly_alert(
        self,
        nvr_name: str,
        ip: str,
        title: str,
        detail: str,
        severity: str = "CRITICAL",
        location: Optional[str] = None,
        metrics: Optional[Dict[str, Any]] = None,
        recommendation: Optional[str] = None,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        """Send immediate alert when HDD freeze, erratic writing, or Dahua storage failure occurs."""
        creds = await self.get_credentials()
        if not creds.get("emergency_alerts", True):
            logger.info("Emergency alerts are disabled in settings; skipping storage anomaly alert.")
            return False

        icon = "🚨" if severity == "CRITICAL" else "⚠️"
        loc_str = f"📍 <b>Vị trí:</b> {html.escape(location)}\n" if location else ""
        time_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

        metric_lines: List[str] = []
        if metrics:
            if metrics.get("free_gb") is not None and metrics.get("total_gb") is not None:
                metric_lines.append(
                    f"💾 <b>Dung lượng trống:</b> <code>{metrics['free_gb']:.2f} GB</code> / {metrics['total_gb']:.2f} GB"
                )
            if metrics.get("stagnant_minutes") is not None:
                metric_lines.append(
                    f"⏱️ <b>Thời gian đứng yên:</b> <b>{metrics['stagnant_minutes']:.0f} phút</b> (không ghi thêm dữ liệu)"
                )
            if metrics.get("actual_gb_h") is not None and metrics.get("expected_gb_h") is not None:
                metric_lines.append(
                    f"📉 <b>Tốc độ ghi thực tế:</b> <code>{metrics['actual_gb_h']:.2f} GB/h</code> "
                    f"(Chuẩn: ~{metrics['expected_gb_h']:.1f} GB/h)"
                )
            if metrics.get("disk_index") is not None:
                metric_lines.append(f"💿 <b>Ổ đĩa / Slot:</b> <code>#{metrics['disk_index']}</code>")
            if metrics.get("prev_disks") is not None and metrics.get("curr_disks") is not None:
                metric_lines.append(
                    f"💿 <b>Số ổ nhận diện:</b> <code>{metrics['curr_disks']}</code> (Trước đó: {metrics['prev_disks']})"
                )

        metrics_block = ("\n" + "\n".join(metric_lines)) if metric_lines else ""
        rec_text = recommendation or (
            "Đội ngũ IT vui lòng truy cập đầu ghi kiểm tra trạng thái HDD Manager, cáp nguồn/SATA hoặc khởi động lại đầu ghi nếu ổ bị treo I/O!"
        )

        msg = (
            f"{icon} <b>CẢNH BÁO BẤT THƯỜNG Ổ CỨNG: {html.escape(title)}</b>\n"
            "────────────────────────\n"
            f"📹 <b>Đầu ghi:</b> <b>{html.escape(nvr_name)}</b>\n"
            f"🌐 <b>Địa chỉ:</b> <code>{html.escape(ip)}</code>\n"
            f"{loc_str}"
            f"⏰ <b>Thời gian:</b> <code>{time_str}</code>\n"
            f"📝 <b>Chi tiết:</b> {html.escape(detail)}"
            f"{metrics_block}\n"
            "────────────────────────\n"
            f"🛠️ <i>Khuyến nghị IT: {html.escape(rec_text)}</i>"
        )
        return await self.send_message(msg, custom_bot_token=bot_token, custom_chat_id=chat_id)

    async def send_storage_recovered_alert(
        self,
        nvr_name: str,
        ip: str,
        title: str,
        detail: str,
        location: Optional[str] = None,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        """Send recovery notification when NVR storage returns to normal recording."""
        creds = await self.get_credentials()
        if not creds.get("emergency_alerts", True):
            return False

        loc_str = f"📍 <b>Vị trí:</b> {html.escape(location)}\n" if location else ""
        time_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        msg = (
            f"✅ <b>KHÔI PHỤC Ổ CỨNG: {html.escape(title)}</b>\n"
            "────────────────────────\n"
            f"📹 <b>Đầu ghi:</b> <b>{html.escape(nvr_name)}</b>\n"
            f"🌐 <b>Địa chỉ:</b> <code>{html.escape(ip)}</code>\n"
            f"{loc_str}"
            f"⏰ <b>Thời gian:</b> <code>{time_str}</code>\n"
            f"📝 <b>Trạng thái:</b> {html.escape(detail)}"
        )
        return await self.send_message(msg, custom_bot_token=bot_token, custom_chat_id=chat_id)


# Global singleton instance
telegram_client = TelegramClient()
