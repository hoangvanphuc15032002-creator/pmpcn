import asyncio
import base64
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.models.nvr import NVRStatus

logger = logging.getLogger(__name__)

META_CACHE_TTL_SECONDS = 600.0  # 10 minutes cache for Camera Names & IPs
IPV4_REGEX = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"
)

# Per-NVR runtime caches:
# - _PROTOCOL_CACHE remembers fast working protocol & scheme (RPC2 vs CGI, http vs https)
# - _META_CACHE remembers ChannelTitle & RemoteDevice/getCameraAll for 10 mins
_PROTOCOL_CACHE: Dict[int, Dict[str, Any]] = {}
_META_CACHE: Dict[int, Dict[str, Any]] = {}


def clear_nvr_cache(nvr_id: Optional[int] = None) -> None:
    """Clear protocol and camera metadata cache for one NVR or all NVRs."""
    if nvr_id is None:
        _PROTOCOL_CACHE.clear()
        _META_CACHE.clear()
        return
    _PROTOCOL_CACHE.pop(nvr_id, None)
    _META_CACHE.pop(nvr_id, None)


def _md5_upper(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest().upper()


def _sha256_upper(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest().upper()


def _is_valid_camera_ip(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    s = val.strip()
    if not s or s in ("0.0.0.0", "127.0.0.1", "255.255.255.255"):
        return False
    return bool(IPV4_REGEX.search(s))


def _find_ip_in_object(obj: Any, depth: int = 0) -> str:
    """Recursively locate a valid camera IP/host inside Dahua DeviceInfo/RemoteDevice structures."""
    if obj is None or not isinstance(obj, (dict, list)) or depth > 4:
        return ""
    if isinstance(obj, list):
        for item in obj:
            found = _find_ip_in_object(item, depth + 1)
            if found:
                return found
        return ""

    for key in ("Address", "address", "IpAddress", "ipAddress", "IP", "ip", "Host", "host", "Domain"):
        val = obj.get(key)
        if isinstance(val, str):
            s = val.strip()
            if s and s not in ("0.0.0.0", "127.0.0.1", "255.255.255.255"):
                return s

    for k, v in obj.items():
        if isinstance(v, (dict, list)):
            found = _find_ip_in_object(v, depth + 1)
            if found:
                return found
        elif isinstance(v, str) and re.search(r"url|rtsp|addr|ip|host", str(k), re.IGNORECASE) and _is_valid_camera_ip(v):
            m = IPV4_REGEX.search(v)
            if m:
                return m.group(0)
    return ""


def _pick_address(obj: Any, fallback_obj: Any = None) -> str:
    return _find_ip_in_object(obj) or _find_ip_in_object(fallback_obj) or ""


def _set_nested_field(target: Dict[str, Any], path_parts: List[str], raw_val: str) -> None:
    if not path_parts:
        return
    if raw_val == "true":
        val: Any = True
    elif raw_val == "false":
        val = False
    else:
        val = raw_val
    curr: Any = target
    for part in path_parts[:-1]:
        if part not in curr or not isinstance(curr[part], dict):
            curr[part] = {}
        curr = curr[part]
    curr[path_parts[-1]] = val


def normalize_connection_state(raw_state: Any) -> Dict[str, str]:
    """Normalize Dahua connectionState strings into unified statuses."""
    val = str(raw_state or "").strip()
    lower = val.lower()

    if lower in ("connected", "online", "normal"):
        return {"status": "ONLINE", "raw_state": val or "Connected", "label": "Online"}
    if lower in ("empty", "none", "unconfigured", "notconfigured"):
        return {"status": "UNASSIGNED", "raw_state": val or "Empty", "label": "Kênh trống"}
    if lower in ("disable", "disabled"):
        return {"status": "DISABLED", "raw_state": val or "Disable", "label": "Đã tắt"}
    if lower in ("hibernation", "sleep"):
        return {"status": "WARNING", "raw_state": val, "label": "Ngủ đông"}
    if lower == "connecting":
        return {"status": "OFFLINE", "raw_state": val, "label": "Đang kết nối lại"}
    if lower in ("unconnect", "unconnected", "offline", "disconnected", "changed", "error", "connectfailed"):
        return {"status": "OFFLINE", "raw_state": val or "Unconnect", "label": "Offline"}
    if not val:
        return {"status": "UNASSIGNED", "raw_state": "Unknown", "label": "Không rõ"}
    return {"status": "OFFLINE", "raw_state": val, "label": val}


def status_to_label(status: str, raw_state: Optional[str] = None) -> str:
    """Human-friendly Vietnamese label for persisted camera status."""
    st = (status or "").upper()
    if st == "ONLINE":
        return "Online"
    if st == "OFFLINE":
        if raw_state and raw_state.lower() == "connecting":
            return "Đang kết nối lại"
        return "Offline"
    if st == "WARNING":
        return "Ngủ đông" if raw_state and raw_state.lower() in ("hibernation", "sleep") else "Cảnh báo"
    if st == "DISABLED":
        return "Đã tắt"
    return "Kênh trống"


def summarize_channels(channels: List[Dict[str, Any]]) -> Dict[str, int]:
    """Compute per-NVR camera status summary counts."""
    counts = {
        "total_slots": len(channels),
        "configured": 0,
        "online": 0,
        "offline": 0,
        "warning": 0,
        "disabled": 0,
        "empty": 0,
    }
    for ch in channels:
        st = str(ch.get("status") or "").upper()
        if st == "ONLINE":
            counts["online"] += 1
            counts["configured"] += 1
        elif st == "OFFLINE":
            counts["offline"] += 1
            counts["configured"] += 1
        elif st == "WARNING":
            counts["warning"] += 1
            counts["configured"] += 1
        elif st == "DISABLED":
            counts["disabled"] += 1
        else:
            counts["empty"] += 1
    return counts


class DahuaProtocolError(Exception):
    """Internal exception carrying Dahua protocol/auth error classification."""

    def __init__(
        self,
        message: str,
        code: str = "ERROR",
        status_code: Optional[int] = None,
        redirect_location: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.redirect_location = redirect_location


@dataclass
class CameraScanResult:
    """Result of scanning all camera channels on a Dahua NVR via RPC2 or CGI."""
    is_online: bool
    nvr_status: str  # online | offline | auth_error | permission_denied
    used_protocol: Optional[str] = None  # RPC2 | CGI
    used_scheme: Optional[str] = None    # http | https
    latency_ms: int = 0
    cached_meta: bool = False
    channels: List[Dict[str, Any]] = field(default_factory=list)
    summary: Dict[str, int] = field(default_factory=lambda: summarize_channels([]))
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    scanned_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class DahuaPollResult:
    """Structured report returned after polling a Dahua NVR."""
    is_online: bool
    status: NVRStatus
    device_info: Dict[str, Any] = field(default_factory=dict)
    hdd_status: List[Dict[str, Any]] = field(default_factory=list)
    hdd_errors: List[Dict[str, Any]] = field(default_factory=list)
    channel_count: int = 0
    offline_channels: List[int] = field(default_factory=list)
    cameras: List[Dict[str, Any]] = field(default_factory=list)
    cameras_scanned: bool = False
    used_protocol: Optional[str] = None
    used_scheme: Optional[str] = None
    latency_ms: int = 0
    camera_error: Optional[str] = None
    error_message: Optional[str] = None
    storage_status_code: Optional[int] = None
    storage_error: Optional[str] = None
    storage_timed_out: bool = False
    polled_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class DahuaClient:
    """Async Dahua NVR Client supporting both Web RPC2 (/RPC2_Login) and HTTP CGI (Digest Auth)."""

    def __init__(
        self,
        ip: str,
        port: int = 80,
        username: str = "admin",
        password: str = "",
        timeout_seconds: int = 10,
        use_https: bool = False,
        scheme: Optional[str] = None,
        protocol: str = "auto",
        total_channels: int = 32,
        nvr_id: Optional[int] = None,
    ) -> None:
        self.ip = str(ip or "").strip()
        if self.ip.lower().startswith("https://"):
            self.ip = self.ip[8:].split("/", 1)[0]
            use_https = True
        elif self.ip.lower().startswith("http://"):
            self.ip = self.ip[7:].split("/", 1)[0]
        self.port = int(port or 80)
        self.username = username
        self.password = password
        self.timeout_seconds = timeout_seconds
        resolved_scheme = (scheme or ("https" if use_https or self.port == 443 else "http")).lower()
        self.scheme = "https" if resolved_scheme == "https" else "http"
        proto_lower = (protocol or "auto").lower()
        self.protocol = proto_lower if proto_lower in ("auto", "rpc2", "cgi") else "auto"
        self.total_channels = max(1, min(256, int(total_channels or 32)))
        self.nvr_id = nvr_id
        self.base_url = f"{self.scheme}://{self.ip}:{self.port}"

    def _build_base_url(self, scheme: Optional[str] = None) -> str:
        sc = (scheme or self.scheme).lower()
        return f"{sc}://{self.ip}:{self.port}"

    def _create_client(self, scheme: Optional[str] = None, timeout_seconds: Optional[float] = None) -> httpx.AsyncClient:
        tout = timeout_seconds if timeout_seconds is not None else self.timeout_seconds
        return httpx.AsyncClient(
            auth=httpx.DigestAuth(self.username, self.password),
            timeout=httpx.Timeout(tout, connect=min(5.0, float(tout))),
            verify=False,
            follow_redirects=True,
        )

    def _create_rpc_client(self, timeout_seconds: Optional[float] = None) -> httpx.AsyncClient:
        tout = timeout_seconds if timeout_seconds is not None else self.timeout_seconds
        return httpx.AsyncClient(
            timeout=httpx.Timeout(tout, connect=min(5.0, float(tout))),
            verify=False,
            follow_redirects=False,
        )

    @staticmethod
    def parse_cgi_response(text: str) -> Dict[str, str]:
        """Parse Dahua plain-text CGI response into key-value dictionary."""
        result: Dict[str, str] = {}
        for line in str(text or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, val = line.split("=", 1)
                result[key.strip()] = val.strip().strip('"\'')
        return result

    # =========================================================================
    # CAMERA METADATA & STATE PARSERS (RPC2 + CGI, 4KS2 + -EI FIRMWARE)
    # =========================================================================
    @staticmethod
    def _extract_titles_from_rpc(table: Any) -> Dict[int, str]:
        title_map: Dict[int, str] = {}
        if isinstance(table, list):
            for idx, item in enumerate(table):
                if isinstance(item, dict):
                    name = item.get("Name")
                    if isinstance(name, str) and name.strip():
                        title_map[idx + 1] = name.strip()
        return title_map

    @staticmethod
    def parse_cgi_camera_states(body: str) -> List[Dict[str, Any]]:
        """Parse CGI getCameraState response (supports both JSON and key=value text)."""
        trimmed = str(body or "").strip()
        if not trimmed:
            return []

        if trimmed.startswith("{") or trimmed.startswith("["):
            try:
                parsed = json.loads(trimmed)
                if isinstance(parsed, list):
                    raw_list = parsed
                elif isinstance(parsed, dict):
                    raw_list = (
                        parsed.get("states")
                        or (parsed.get("params") or {}).get("states")
                        or (parsed.get("params") or {}).get("cameraStates")
                        or []
                    )
                else:
                    raw_list = []
                entries = []
                for s in raw_list:
                    if not isinstance(s, dict):
                        continue
                    ch = s.get("channel")
                    if ch is None:
                        ch = s.get("uniqueChannel")
                    if ch is None:
                        ch = s.get("UniqueChannel")
                    conn_state = (
                        s.get("connectionState")
                        if s.get("connectionState") is not None
                        else (
                            s.get("ConnectionState")
                            if s.get("ConnectionState") is not None
                            else s.get("connection", "")
                        )
                    )
                    if ch is not None:
                        entries.append({"channel": ch, "connectionState": conn_state})
                return entries
            except Exception:
                pass

        kv = DahuaClient.parse_cgi_response(trimmed)
        grouped: Dict[int, Dict[str, Any]] = {}
        pat = re.compile(r"states\[(\d+)\]\.(channel|uniqueChannel|connectionState|connection)$", re.IGNORECASE)
        for k, v in kv.items():
            m = pat.search(k)
            if not m:
                continue
            idx = int(m.group(1))
            fld = m.group(2).lower()
            entry = grouped.setdefault(idx, {})
            if fld in ("channel", "uniquechannel"):
                try:
                    entry["channel"] = int(v)
                except ValueError:
                    pass
            else:
                entry["connectionState"] = v
        return [item for item in grouped.values() if "channel" in item]

    @staticmethod
    def parse_cgi_camera_all(body: str) -> Optional[List[Dict[str, Any]]]:
        """Parse CGI LogicDeviceManager.getCameraAll response (JSON or key=value)."""
        trimmed = str(body or "").strip()
        if not trimmed:
            return None

        if trimmed.startswith("{") or trimmed.startswith("["):
            try:
                parsed = json.loads(trimmed)
                if isinstance(parsed, list):
                    return parsed
                if isinstance(parsed, dict):
                    params = parsed.get("params") if isinstance(parsed.get("params"), dict) else {}
                    for cand in (
                        parsed.get("camera"),
                        parsed.get("cameras"),
                        parsed.get("cameraList"),
                        params.get("camera"),
                        params.get("cameras"),
                        params.get("table"),
                    ):
                        if isinstance(cand, list):
                            return cand
            except Exception:
                pass

        kv = DahuaClient.parse_cgi_response(trimmed)
        by_idx: Dict[int, Dict[str, Any]] = {}
        pat = re.compile(r"(?:^|\.)cameras?\[(\d+)\]\.(.+)$", re.IGNORECASE)
        for k, v in kv.items():
            m = pat.search(k)
            if not m:
                continue
            idx = int(m.group(1))
            obj = by_idx.setdefault(idx, {})
            parts = [p for p in re.sub(r"\[(\d+)\]", r".\1", m.group(2)).split(".") if p]
            if parts:
                _set_nested_field(obj, parts, v)
        if not by_idx:
            return None
        return [by_idx[i] for i in sorted(by_idx.keys())]

    @staticmethod
    def parse_cgi_remote_device_table(body: str) -> Dict[str, Dict[str, Any]]:
        """Parse RemoteDevice CGI response supporting both 4KS2 ([uuid:0]) and -EI (.uuid:System_CONFIG_NETCAMERA_INFO_0)."""
        kv = DahuaClient.parse_cgi_response(body)
        remote_table: Dict[str, Dict[str, Any]] = {}
        pat = re.compile(r"RemoteDevice(?:\[([^\]]+)\]|\.([^.]+))\.(.+)$", re.IGNORECASE)
        for k, v in kv.items():
            m = pat.search(k)
            if not m:
                continue
            dev_key = m.group(1) or m.group(2)
            parts = [p for p in re.sub(r"\[(\d+)\]", r".\1", m.group(3)).split(".") if p]
            if not parts:
                continue
            dev_obj = remote_table.setdefault(dev_key, {})
            _set_nested_field(dev_obj, parts, v)
        return remote_table

    @staticmethod
    def extract_remote_map(
        remote_table: Any,
        camera_all_list: Optional[List[Dict[str, Any]]],
        total_channels: int = 32,
        is_zero_based: bool = True,
    ) -> Dict[int, Dict[str, Any]]:
        """Combine getCameraAll / secGetCameraAll with RemoteDevice config into a 1-based channel map."""
        remote_map: Dict[int, Dict[str, Any]] = {}
        max_ch = max(1, int(total_channels or 32))

        remote_by_key: Dict[str, Dict[str, Any]] = {}
        if isinstance(remote_table, dict):
            for k, v in remote_table.items():
                if isinstance(v, dict):
                    remote_by_key[k] = v
                    if k.startswith("uuid:"):
                        remote_by_key[k[5:]] = v

        def _extract_dev_meta(dev: Dict[str, Any], linked: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            l_ref = linked or {}
            http_p = 80
            rtsp_p = 554
            for src in (dev, l_ref):
                try:
                    if src.get("HttpPort") is not None:
                        http_p = int(src.get("HttpPort"))
                        break
                except (TypeError, ValueError):
                    pass
            for src in (dev, l_ref):
                try:
                    if src.get("RtspPort") is not None:
                        rtsp_p = int(src.get("RtspPort"))
                        break
                except (TypeError, ValueError):
                    pass
            return {
                "device_type": str(dev.get("DeviceType") or l_ref.get("DeviceType") or "").strip(),
                "serial_no": str(dev.get("SerialNo") or l_ref.get("SerialNo") or "").strip(),
                "mac": str(dev.get("Mac") or l_ref.get("Mac") or "").strip(),
                "vendor": str(dev.get("Vendor") or dev.get("ProtocolType") or l_ref.get("Vendor") or l_ref.get("ProtocolType") or "").strip(),
                "http_port": http_p,
                "rtsp_port": rtsp_p,
            }

        # 1. From LogicDeviceManager.getCameraAll / secGetCameraAll
        if isinstance(camera_all_list, list) and camera_all_list:
            use_zero = is_zero_based or any(
                isinstance(c, dict) and str(c.get("UniqueChannel")) == "0" for c in camera_all_list
            )
            for cam in camera_all_list:
                if not isinstance(cam, dict):
                    continue
                raw_ch = cam.get("UniqueChannel")
                if raw_ch is None:
                    raw_ch = cam.get("Channel")
                if raw_ch is None and cam.get("ControlID") is not None:
                    try:
                        raw_ch = int(cam["ControlID"]) - 1
                    except (TypeError, ValueError):
                        raw_ch = None
                if raw_ch is None:
                    continue
                try:
                    raw_ch_int = int(raw_ch)
                except (TypeError, ValueError):
                    continue
                ch = raw_ch_int + 1 if use_zero else raw_ch_int
                if ch < 1:
                    continue

                dev = cam.get("DeviceInfo") or cam.get("RemoteDevice") or {}
                if not isinstance(dev, dict):
                    dev = {}
                ref_id = (
                    cam.get("DeviceID")
                    or cam.get("RemoteDeviceID")
                    or cam.get("RemoteDeviceId")
                    or dev.get("ID")
                    or dev.get("DeviceID")
                    or ""
                )
                linked_remote = remote_by_key.get(str(ref_id)) if ref_id else None
                if not linked_remote and isinstance(ref_id, str) and ref_id.startswith("uuid:"):
                    linked_remote = remote_by_key.get(ref_id[5:])

                video_name = ""
                v_inputs = dev.get("VideoInputs")
                if isinstance(v_inputs, list) and v_inputs and isinstance(v_inputs[0], dict):
                    video_name = str(v_inputs[0].get("Name") or "")
                elif isinstance(v_inputs, dict) and isinstance(v_inputs.get("0"), dict):
                    video_name = str(v_inputs["0"].get("Name") or "")

                address = _pick_address(dev, linked_remote) or _pick_address(cam)
                enable_val = cam.get("Enable")
                if enable_val is None and linked_remote is not None:
                    enable_val = linked_remote.get("Enable")
                is_enabled = enable_val is not False and str(enable_val).lower() != "false"
                meta = _extract_dev_meta(dev, linked_remote)
                remote_map[ch] = {
                    "address": address,
                    "enable": is_enabled,
                    "name": str(video_name or dev.get("Name") or (linked_remote or {}).get("Name") or "").strip(),
                    **meta,
                }

        # 2. Supplement from configManager.getConfig(RemoteDevice)
        if isinstance(remote_table, list):
            for idx, dev in enumerate(remote_table):
                if not isinstance(dev, dict):
                    continue
                ch = idx + 1
                if ch > max_ch:
                    continue
                existing = remote_map.get(ch)
                addr = _pick_address(dev)
                if (not existing or not existing.get("address")) and (addr or "Enable" in dev):
                    meta = _extract_dev_meta(dev, None)
                    dev_enable = dev.get("Enable") is not False and str(dev.get("Enable", "true")).lower() != "false"
                    remote_map[ch] = {
                        "address": addr or (existing or {}).get("address", ""),
                        "enable": existing["enable"] if existing else dev_enable,
                        "name": (existing or {}).get("name") or str(dev.get("Name") or "").strip(),
                        "device_type": (existing or {}).get("device_type") or meta["device_type"],
                        "serial_no": (existing or {}).get("serial_no") or meta["serial_no"],
                        "mac": (existing or {}).get("mac") or meta["mac"],
                        "vendor": (existing or {}).get("vendor") or meta["vendor"],
                        "http_port": (existing or {}).get("http_port") or meta["http_port"],
                        "rtsp_port": (existing or {}).get("rtsp_port") or meta["rtsp_port"],
                    }
        elif isinstance(remote_table, dict):
            has_uuid_zero = any(re.search(r"(?:^|[:_])0$", str(k)) for k in remote_table.keys())
            for key, dev in remote_table.items():
                if not isinstance(dev, dict):
                    continue
                ch: Optional[int] = None
                if dev.get("UniqueChannel") is not None:
                    try:
                        ch = int(dev["UniqueChannel"]) + 1
                    except (TypeError, ValueError):
                        ch = None
                elif dev.get("Channel") is not None:
                    try:
                        ch = int(dev["Channel"]) + (1 if has_uuid_zero else 0)
                    except (TypeError, ValueError):
                        ch = None
                else:
                    m = re.search(r"(\d+)$", str(key))
                    if m:
                        idx = int(m.group(1))
                        ch = idx + 1 if has_uuid_zero else idx

                if not ch or ch < 1 or ch > max_ch:
                    continue
                existing = remote_map.get(ch)
                addr = _pick_address(dev)
                if (not existing or not existing.get("address")) and (addr or "Enable" in dev):
                    meta = _extract_dev_meta(dev, None)
                    dev_enable = dev.get("Enable") is not False and str(dev.get("Enable", "true")).lower() != "false"
                    v_inputs = dev.get("VideoInputs")
                    vid_name = ""
                    if isinstance(v_inputs, dict) and isinstance(v_inputs.get("0"), dict):
                        vid_name = str(v_inputs["0"].get("Name") or "")
                    elif isinstance(v_inputs, list) and v_inputs and isinstance(v_inputs[0], dict):
                        vid_name = str(v_inputs[0].get("Name") or "")
                    remote_map[ch] = {
                        "address": addr or (existing or {}).get("address", ""),
                        "enable": existing["enable"] if existing else dev_enable,
                        "name": (existing or {}).get("name") or vid_name or str(dev.get("Name") or "").strip(),
                        "device_type": (existing or {}).get("device_type") or meta["device_type"],
                        "serial_no": (existing or {}).get("serial_no") or meta["serial_no"],
                        "mac": (existing or {}).get("mac") or meta["mac"],
                        "vendor": (existing or {}).get("vendor") or meta["vendor"],
                        "http_port": (existing or {}).get("http_port") or meta["http_port"],
                        "rtsp_port": (existing or {}).get("rtsp_port") or meta["rtsp_port"],
                    }

        return remote_map

    @staticmethod
    def build_channel_list(
        total_channels: int,
        state_entries: List[Dict[str, Any]],
        title_map: Dict[int, str],
        remote_map: Dict[int, Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Merge channel titles, remote device metadata, and live camera states into a 1..N channel list."""
        channel_numbers: List[int] = []
        for s in state_entries:
            try:
                channel_numbers.append(int(s.get("channel")))
            except (TypeError, ValueError):
                pass
        is_zero_based = 0 in channel_numbers

        state_by_one_based: Dict[int, Dict[str, Any]] = {}
        for entry in state_entries:
            try:
                raw_num = int(entry.get("channel"))
            except (TypeError, ValueError):
                continue
            ch_num = raw_num + 1 if is_zero_based else raw_num
            if ch_num >= 1:
                state_by_one_based[ch_num] = entry

        max_active_ch = 0
        for ch_num, entry in state_by_one_based.items():
            st = normalize_connection_state(entry.get("connectionState"))["status"]
            if st in ("ONLINE", "OFFLINE", "WARNING"):
                max_active_ch = max(max_active_ch, ch_num)

        max_channel = max(int(total_channels or 32), max_active_ch, 1)
        channels: List[Dict[str, Any]] = []

        for ch in range(1, max_channel + 1):
            state_entry = state_by_one_based.get(ch)
            remote = remote_map.get(ch)
            title = title_map.get(ch) or (remote.get("name") if remote else "") or ""

            if state_entry is not None:
                normalized = normalize_connection_state(state_entry.get("connectionState"))
                if normalized["status"] == "OFFLINE" and remote and remote.get("enable") is False:
                    normalized = {"status": "DISABLED", "raw_state": "Disable", "label": "Đã tắt"}
                elif normalized["status"] == "UNASSIGNED" and remote and remote.get("enable") is False and remote.get("address"):
                    normalized = {"status": "DISABLED", "raw_state": "Disable", "label": "Đã tắt"}
            elif remote:
                if remote.get("enable") is False:
                    normalized = {"status": "DISABLED", "raw_state": "Disable", "label": "Đã tắt"}
                elif remote.get("address"):
                    normalized = {"status": "OFFLINE", "raw_state": "Unconnect", "label": "Offline"}
                else:
                    normalized = {"status": "UNASSIGNED", "raw_state": "Empty", "label": "Kênh trống"}
            else:
                normalized = {"status": "UNASSIGNED", "raw_state": "Empty", "label": "Kênh trống"}

            status_val = normalized["status"]
            is_configured = status_val in ("ONLINE", "OFFLINE", "WARNING")
            is_enabled = status_val != "DISABLED" and (remote.get("enable", True) if remote else True)

            channels.append({
                "channel_no": ch,
                "slot_idx": ch - 1,
                "name": title or f"Camera {ch:02d}",
                "ip": (remote.get("address") or "") if remote else "",
                "device_type": (remote.get("device_type") or "") if remote else "",
                "vendor": (remote.get("vendor") or "") if remote else "",
                "serial_no": (remote.get("serial_no") or "") if remote else "",
                "mac": (remote.get("mac") or "") if remote else "",
                "http_port": int(remote.get("http_port", 80)) if remote else 80,
                "rtsp_port": int(remote.get("rtsp_port", 554)) if remote else 554,
                "is_configured": is_configured,
                "is_enabled": is_enabled,
                "status": status_val,
                "status_label": normalized["label"],
                "raw_state": normalized["raw_state"],
                "is_online": status_val == "ONLINE",
            })

        return channels

    # =========================================================================
    # METADATA CACHE HELPERS
    # =========================================================================
    def _get_valid_meta_cache(self, force_refresh: bool = False) -> Optional[Dict[str, Any]]:
        if force_refresh or not self.nvr_id:
            return None
        entry = _META_CACHE.get(self.nvr_id)
        if not entry:
            return None
        if entry["host"] != self.ip or entry["port"] != self.port:
            _META_CACHE.pop(self.nvr_id, None)
            return None
        if time.monotonic() - entry["fetched_at"] > META_CACHE_TTL_SECONDS:
            return None
        return entry

    def _set_meta_cache(self, title_map: Dict[int, str], remote_map: Dict[int, Dict[str, Any]]) -> None:
        if not self.nvr_id:
            return
        _META_CACHE[self.nvr_id] = {
            "host": self.ip,
            "port": self.port,
            "title_map": title_map,
            "remote_map": remote_map,
            "fetched_at": time.monotonic(),
        }

    # =========================================================================
    # WEB RPC2 CAMERA SCANNER (/RPC2_Login + /RPC2)
    # =========================================================================
    async def scan_cameras_via_rpc2(
        self,
        scheme: Optional[str] = None,
        refresh_meta: bool = False,
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Scan all camera channel states via Dahua Web RPC2 protocol."""
        target_scheme = (scheme or self.scheme).lower()
        base_url = self._build_base_url(target_scheme)
        rpc_id = 0

        async with self._create_rpc_client(timeout_seconds=timeout_seconds) as client:
            async def post_rpc(endpoint: str, payload: Dict[str, Any], req_timeout: Optional[float] = None) -> Dict[str, Any]:
                nonlocal rpc_id
                rpc_id += 1
                body = dict(payload)
                body["id"] = rpc_id
                kwargs: Dict[str, Any] = {
                    "json": body,
                    "headers": {"Content-Type": "application/json", "Accept": "application/json"},
                }
                if req_timeout is not None:
                    kwargs["timeout"] = req_timeout
                res = await client.post(f"{base_url}{endpoint}", **kwargs)

                if 300 <= res.status_code < 400 and res.headers.get("location"):
                    loc = res.headers["location"]
                    raise DahuaProtocolError(
                        f"Đầu ghi chuyển hướng sang {loc}",
                        code="REDIRECT",
                        status_code=res.status_code,
                        redirect_location=loc,
                    )
                if res.status_code == 404:
                    raise DahuaProtocolError(
                        "Endpoint /RPC2_Login không tồn tại (404)",
                        code="RPC2_UNSUPPORTED",
                        status_code=404,
                    )
                try:
                    data = res.json()
                except Exception:
                    raise DahuaProtocolError(
                        f"Phản hồi không phải JSON từ {endpoint} (HTTP {res.status_code})",
                        code="INVALID_JSON",
                        status_code=res.status_code,
                    )
                if not isinstance(data, dict):
                    raise DahuaProtocolError("Phản hồi JSON RPC2 không hợp lệ", code="INVALID_JSON")
                return data

            # Step 1: Challenge
            challenge_res = await post_rpc(
                "/RPC2_Login",
                {
                    "method": "global.login",
                    "params": {
                        "userName": self.username,
                        "password": "",
                        "clientType": "Web3.0",
                        "loginType": "Direct",
                    },
                },
            )
            session = challenge_res.get("session")
            challenge_params = challenge_res.get("params") or {}
            realm = str(challenge_params.get("realm") or "")
            random_str = str(challenge_params.get("random") or "")
            encryption = str(challenge_params.get("encryption") or "Default")

            if not session:
                err_msg = (challenge_res.get("error") or {}).get("message") or "Không lấy được phiên đăng nhập RPC2"
                raise DahuaProtocolError(err_msg, code="RPC2_LOGIN_FAILED")

            # Step 2: Hash password
            enc_upper = encryption.upper()
            if "256" in enc_upper:
                ha1 = _sha256_upper(f"{self.username}:{realm}:{self.password}")
                hashed_password = _sha256_upper(f"{self.username}:{random_str}:{ha1}")
            elif enc_upper == "BASIC":
                hashed_password = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
            else:
                ha1 = _md5_upper(f"{self.username}:{realm}:{self.password}")
                hashed_password = _md5_upper(f"{self.username}:{random_str}:{ha1}")

            login_res = await post_rpc(
                "/RPC2_Login",
                {
                    "method": "global.login",
                    "params": {
                        "userName": self.username,
                        "password": hashed_password,
                        "clientType": "Web3.0",
                        "loginType": "Direct",
                        "authorityType": encryption,
                    },
                    "session": session,
                },
            )
            if not login_res.get("result"):
                err_obj = login_res.get("error") or {}
                err_code = err_obj.get("code")
                err_msg = err_obj.get("message") or "Sai tài khoản hoặc mật khẩu"
                suffix = f" #{err_code}" if err_code else ""
                raise DahuaProtocolError(
                    f"Đăng nhập RPC2 thất bại ({err_msg}{suffix})",
                    code="AUTH_FAILED",
                    status_code=401,
                )

            try:
                cached_meta = self._get_valid_meta_cache(force_refresh=refresh_meta)
                tasks = [
                    post_rpc(
                        "/RPC2",
                        {
                            "method": "LogicDeviceManager.getCameraState",
                            "params": {"uniqueChannels": [-1]},
                            "session": session,
                        },
                    )
                ]
                if not cached_meta:
                    tasks.extend([
                        post_rpc(
                            "/RPC2",
                            {
                                "method": "configManager.getConfig",
                                "params": {"name": "ChannelTitle"},
                                "session": session,
                            },
                        ),
                        post_rpc(
                            "/RPC2",
                            {
                                "method": "LogicDeviceManager.getCameraAll",
                                "params": {},
                                "session": session,
                            },
                        ),
                        post_rpc(
                            "/RPC2",
                            {
                                "method": "configManager.getConfig",
                                "params": {"name": "RemoteDevice"},
                                "session": session,
                            },
                        ),
                    ])

                settled = await asyncio.gather(*tasks, return_exceptions=True)
                state_res = settled[0]
                state_json = state_res if isinstance(state_res, dict) else None
                params_obj = (state_json or {}).get("params") or {}
                raw_states = (
                    params_obj.get("states")
                    or params_obj.get("cameraStates")
                    or (state_json or {}).get("states")
                    or []
                )

                if not isinstance(raw_states, list) or len(raw_states) == 0:
                    if isinstance(state_res, Exception):
                        raise DahuaProtocolError(f"RPC2 getCameraState lỗi: {state_res}", code="RPC2_STATE_FAILED")
                    if state_json and state_json.get("error"):
                        err_info = state_json["error"]
                        msg = err_info.get("message") if isinstance(err_info, dict) else str(err_info)
                        raise DahuaProtocolError(f"RPC2 getCameraState lỗi: {msg}", code="RPC2_STATE_FAILED")

                state_entries = []
                for s in raw_states:
                    if not isinstance(s, dict):
                        continue
                    ch = s.get("channel")
                    if ch is None:
                        ch = s.get("uniqueChannel")
                    if ch is None:
                        ch = s.get("UniqueChannel")
                    conn = (
                        s.get("connectionState")
                        if s.get("connectionState") is not None
                        else (
                            s.get("ConnectionState")
                            if s.get("ConnectionState") is not None
                            else s.get("connection", "")
                        )
                    )
                    if ch is not None:
                        state_entries.append({"channel": ch, "connectionState": conn})

                if cached_meta:
                    title_map = cached_meta["title_map"]
                    remote_map = cached_meta["remote_map"]
                else:
                    title_res = settled[1] if len(settled) > 1 and isinstance(settled[1], dict) else None
                    cam_all_res = settled[2] if len(settled) > 2 and isinstance(settled[2], dict) else None
                    remote_res = settled[3] if len(settled) > 3 and isinstance(settled[3], dict) else None

                    title_table = ((title_res or {}).get("params") or {}).get("table")
                    title_map = self._extract_titles_from_rpc(title_table)

                    cam_all_params = (cam_all_res or {}).get("params") or {}
                    camera_all_list = (
                        cam_all_params.get("camera")
                        or cam_all_params.get("cameras")
                        or cam_all_params.get("table")
                        or None
                    )

                    # Some -EI firmware uses secGetCameraAll instead of getCameraAll
                    if not isinstance(camera_all_list, list) or len(camera_all_list) == 0:
                        try:
                            sec_res = await post_rpc(
                                "/RPC2",
                                {
                                    "method": "LogicDeviceManager.secGetCameraAll",
                                    "params": {},
                                    "session": session,
                                },
                            )
                            sec_params = (sec_res or {}).get("params") or {}
                            sec_list = sec_params.get("camera") or sec_params.get("cameras") or sec_params.get("table")
                            if isinstance(sec_list, list) and len(sec_list) > 0:
                                camera_all_list = sec_list
                        except Exception:
                            pass

                    remote_table = ((remote_res or {}).get("params") or {}).get("table")
                    remote_map = self.extract_remote_map(remote_table, camera_all_list, self.total_channels)
                    self._set_meta_cache(title_map, remote_map)

                channels = self.build_channel_list(
                    total_channels=self.total_channels,
                    state_entries=state_entries,
                    title_map=title_map,
                    remote_map=remote_map,
                )
                return {
                    "used_protocol": "RPC2",
                    "used_scheme": target_scheme,
                    "cached_meta": bool(cached_meta),
                    "channels": channels,
                }
            finally:
                # Always logout cleanly so NVR doesn't hit concurrent session limit
                try:
                    await post_rpc(
                        "/RPC2",
                        {"method": "global.logout", "params": None, "session": session},
                        req_timeout=2.0,
                    )
                except Exception:
                    pass

    # =========================================================================
    # HTTP CGI CAMERA SCANNER (Digest Auth)
    # =========================================================================
    async def scan_cameras_via_cgi(
        self,
        scheme: Optional[str] = None,
        refresh_meta: bool = False,
        timeout_seconds: Optional[float] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        """Scan all camera channel states via Dahua HTTP CGI (Digest Auth)."""
        target_scheme = (scheme or self.scheme).lower()
        base_url = self._build_base_url(target_scheme)

        async def _execute(http_client: httpx.AsyncClient) -> Dict[str, Any]:
            state_res = await http_client.get(
                f"{base_url}/cgi-bin/logicDeviceManager.cgi?action=getCameraState&uniqueChannels=[-1]"
            )
            if state_res.status_code == 401:
                raise DahuaProtocolError("Sai tài khoản hoặc mật khẩu (HTTP 401)", code="AUTH_FAILED", status_code=401)
            if state_res.status_code == 403 or "authority:check failure" in state_res.text.lower():
                raise DahuaProtocolError(
                    "HTTP 403 (Tài khoản không đủ quyền đọc trạng thái camera)",
                    code="PERMISSION_DENIED",
                    status_code=403,
                )

            state_entries = self.parse_cgi_camera_states(state_res.text) if state_res.status_code == 200 else []

            if not state_entries:
                post_res = await http_client.post(
                    f"{base_url}/cgi-bin/api/LogicDeviceManager/getCameraState",
                    json={"uniqueChannels": [-1]},
                    headers={"Content-Type": "application/json"},
                )
                if post_res.status_code == 401:
                    raise DahuaProtocolError("Sai tài khoản hoặc mật khẩu (HTTP 401)", code="AUTH_FAILED", status_code=401)
                if post_res.status_code == 403 or "authority:check failure" in post_res.text.lower():
                    raise DahuaProtocolError(
                        "HTTP 403 (Tài khoản không đủ quyền đọc trạng thái camera)",
                        code="PERMISSION_DENIED",
                        status_code=403,
                    )
                if post_res.status_code == 200:
                    state_entries = self.parse_cgi_camera_states(post_res.text)
                elif state_res.status_code != 200:
                    raise DahuaProtocolError(
                        f"HTTP CGI trả về mã lỗi {state_res.status_code} / {post_res.status_code}",
                        code="CGI_STATE_FAILED",
                        status_code=post_res.status_code,
                    )

            cached_meta = self._get_valid_meta_cache(force_refresh=refresh_meta)
            if cached_meta:
                title_map = cached_meta["title_map"]
                remote_map = cached_meta["remote_map"]
            else:
                r_title, r_remote, r_cam_all = await asyncio.gather(
                    http_client.get(f"{base_url}/cgi-bin/configManager.cgi?action=getConfig&name=ChannelTitle"),
                    http_client.get(f"{base_url}/cgi-bin/configManager.cgi?action=getConfig&name=RemoteDevice"),
                    http_client.get(f"{base_url}/cgi-bin/logicDeviceManager.cgi?action=getCameraAll"),
                    return_exceptions=True,
                )

                title_map: Dict[int, str] = {}
                if isinstance(r_title, httpx.Response) and r_title.status_code == 200:
                    kv = self.parse_cgi_response(r_title.text)
                    pat_title = re.compile(r"ChannelTitle\[(\d+)\]\.Name$", re.IGNORECASE)
                    for k, v in kv.items():
                        m = pat_title.search(k)
                        if m and v:
                            title_map[int(m.group(1)) + 1] = v

                cgi_cam_all_list = (
                    self.parse_cgi_camera_all(r_cam_all.text)
                    if isinstance(r_cam_all, httpx.Response) and r_cam_all.status_code == 200
                    else None
                )
                if not cgi_cam_all_list:
                    try:
                        post_cam_all = await http_client.post(
                            f"{base_url}/cgi-bin/api/LogicDeviceManager/getCameraAll",
                            json={},
                            headers={"Content-Type": "application/json"},
                        )
                        if post_cam_all.status_code == 200:
                            cgi_cam_all_list = self.parse_cgi_camera_all(post_cam_all.text)
                    except Exception:
                        pass

                remote_table_obj: Dict[str, Dict[str, Any]] = {}
                if isinstance(r_remote, httpx.Response) and r_remote.status_code == 200:
                    remote_table_obj = self.parse_cgi_remote_device_table(r_remote.text)

                remote_map = self.extract_remote_map(remote_table_obj, cgi_cam_all_list, self.total_channels)
                self._set_meta_cache(title_map, remote_map)

            channels = self.build_channel_list(
                total_channels=self.total_channels,
                state_entries=state_entries,
                title_map=title_map,
                remote_map=remote_map,
            )
            return {
                "used_protocol": "CGI",
                "used_scheme": target_scheme,
                "cached_meta": bool(cached_meta),
                "channels": channels,
            }

        if client is not None:
            return await _execute(client)
        async with self._create_client(scheme=target_scheme, timeout_seconds=timeout_seconds) as new_client:
            return await _execute(new_client)

    def _format_friendly_error(self, exc: Exception) -> Tuple[str, str]:
        """Convert network/protocol exception into (nvr_status, actionable Vietnamese message)."""
        if isinstance(exc, DahuaProtocolError):
            if exc.code == "AUTH_FAILED":
                return "auth_error", f"{exc}. Kiểm tra lại tài khoản/mật khẩu của đầu ghi."
            if exc.code == "PERMISSION_DENIED":
                return "permission_denied", str(exc)
            return "offline", str(exc)

        if isinstance(exc, (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.TimeoutException)):
            return (
                "offline",
                f"Quá thời gian kết nối ({self.ip}:{self.port}). Đầu ghi có thể đang mất mạng hoặc cổng bị chặn.",
            )
        if isinstance(exc, httpx.ConnectError):
            return (
                "offline",
                f"Không thể kết nối tới {self.ip}:{self.port}. Kiểm tra lại IP, cổng Web HTTP/HTTPS hoặc trạng thái đầu ghi.",
            )
        if isinstance(exc, httpx.RemoteProtocolError):
            return (
                "offline",
                f"Cổng {self.port} không phản hồi HTTP hợp lệ — có thể đây là cổng TCP SmartPSS (37777) hoặc đầu ghi đang dùng HTTPS.",
            )
        return "offline", f"Lỗi kết nối đầu ghi: {exc}"

    async def scan_cameras(
        self,
        refresh_meta: bool = False,
        timeout_seconds: Optional[float] = None,
    ) -> CameraScanResult:
        """Scan camera statuses using configured protocol (auto: RPC2 -> HTTPS redirect -> CGI fallback)."""
        started = time.monotonic()

        if not self.password:
            return CameraScanResult(
                is_online=False,
                nvr_status="auth_error",
                error_message="Chưa nhập mật khẩu đầu ghi.",
                error_code="NO_PASSWORD",
            )

        async def _try_protocol() -> Dict[str, Any]:
            if self.protocol == "cgi":
                return await self.scan_cameras_via_cgi(
                    scheme=self.scheme,
                    refresh_meta=refresh_meta,
                    timeout_seconds=timeout_seconds,
                )
            if self.protocol == "rpc2":
                return await self.scan_cameras_via_rpc2(
                    scheme=self.scheme,
                    refresh_meta=refresh_meta,
                    timeout_seconds=timeout_seconds,
                )

            # Auto mode: check cached working protocol/scheme first
            hint = _PROTOCOL_CACHE.get(self.nvr_id) if self.nvr_id else None
            if hint and hint["host"] == self.ip and hint["port"] == self.port:
                try:
                    if hint["protocol"] == "CGI":
                        return await self.scan_cameras_via_cgi(
                            scheme=hint["scheme"],
                            refresh_meta=refresh_meta,
                            timeout_seconds=timeout_seconds,
                        )
                    return await self.scan_cameras_via_rpc2(
                        scheme=hint["scheme"],
                        refresh_meta=refresh_meta,
                        timeout_seconds=timeout_seconds,
                    )
                except DahuaProtocolError as hint_err:
                    if hint_err.code in ("AUTH_FAILED", "PERMISSION_DENIED"):
                        raise
                    if self.nvr_id:
                        _PROTOCOL_CACHE.pop(self.nvr_id, None)
                except Exception:
                    if self.nvr_id:
                        _PROTOCOL_CACHE.pop(self.nvr_id, None)

            # Full auto discovery: RPC2 first, HTTPS redirect if hinted, then CGI fallback
            result: Optional[Dict[str, Any]] = None
            try:
                result = await self.scan_cameras_via_rpc2(
                    scheme=self.scheme,
                    refresh_meta=refresh_meta,
                    timeout_seconds=timeout_seconds,
                )
            except DahuaProtocolError as rpc_err:
                if rpc_err.code == "AUTH_FAILED":
                    raise
                if rpc_err.redirect_location and rpc_err.redirect_location.lower().startswith("https://") and self.scheme == "http":
                    result = await self.scan_cameras_via_rpc2(
                        scheme="https",
                        refresh_meta=refresh_meta,
                        timeout_seconds=timeout_seconds,
                    )
                else:
                    try:
                        result = await self.scan_cameras_via_cgi(
                            scheme=self.scheme,
                            refresh_meta=refresh_meta,
                            timeout_seconds=timeout_seconds,
                        )
                    except DahuaProtocolError as cgi_err:
                        if cgi_err.code in ("AUTH_FAILED", "PERMISSION_DENIED"):
                            raise
                        raise rpc_err
            except Exception as rpc_net_err:
                # If connection itself failed (timeout/refused), CGI on same host:port will also fail — only try CGI on protocol parse errors
                if isinstance(rpc_net_err, (httpx.ConnectTimeout, httpx.ConnectError)):
                    raise
                try:
                    result = await self.scan_cameras_via_cgi(
                        scheme=self.scheme,
                        refresh_meta=refresh_meta,
                        timeout_seconds=timeout_seconds,
                    )
                except DahuaProtocolError as cgi_err:
                    if cgi_err.code in ("AUTH_FAILED", "PERMISSION_DENIED"):
                        raise
                    raise rpc_net_err
                except Exception:
                    raise rpc_net_err

            if self.nvr_id and result and result.get("used_protocol"):
                _PROTOCOL_CACHE[self.nvr_id] = {
                    "host": self.ip,
                    "port": self.port,
                    "protocol": result["used_protocol"],
                    "scheme": result.get("used_scheme") or self.scheme,
                }
            return result

        try:
            res = await _try_protocol()
            latency_ms = int((time.monotonic() - started) * 1000)
            channels = res["channels"]
            return CameraScanResult(
                is_online=True,
                nvr_status="online",
                used_protocol=res["used_protocol"],
                used_scheme=res["used_scheme"],
                latency_ms=latency_ms,
                cached_meta=bool(res.get("cached_meta")),
                channels=channels,
                summary=summarize_channels(channels),
            )
        except Exception as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            nvr_st, friendly = self._format_friendly_error(exc)
            err_code = exc.code if isinstance(exc, DahuaProtocolError) else type(exc).__name__
            return CameraScanResult(
                is_online=False,
                nvr_status=nvr_st,
                latency_ms=latency_ms,
                error_message=friendly,
                error_code=err_code,
            )

    # =========================================================================
    # SYSTEM INFO, STORAGE & CONNECTION TESTING
    # =========================================================================
    async def test_connection(self) -> bool:
        """Test reachability and authentication of Dahua NVR."""
        url = f"{self.base_url}/cgi-bin/magicBox.cgi?action=getSystemInfo"
        try:
            async with self._create_client() as client:
                resp = await client.get(url)
                if resp.status_code == 200:
                    return True
                logger.warning("Dahua connection test failed for %s:%s - HTTP %d", self.ip, self.port, resp.status_code)
                return False
        except Exception as exc:
            logger.warning("Dahua connection exception for %s:%s - %s", self.ip, self.port, exc)
            return False

    async def test_connection_detailed(self) -> Dict[str, Any]:
        """Comprehensive diagnostic test covering Camera Scan (RPC2/CGI), System Info, and HDD access."""
        cam_scan = await self.scan_cameras(refresh_meta=True, timeout_seconds=min(8.0, float(self.timeout_seconds)))
        effective_scheme = cam_scan.used_scheme or self.scheme

        sys_info: Dict[str, str] = {}
        hdd_drives: List[Dict[str, Any]] = []
        storage_code: Optional[int] = None
        storage_err: Optional[str] = None
        cgi_http_status: Optional[int] = None

        try:
            async with self._create_client(scheme=effective_scheme, timeout_seconds=min(8.0, float(self.timeout_seconds))) as client:
                sys_resp = await client.get(f"{self._build_base_url(effective_scheme)}/cgi-bin/magicBox.cgi?action=getSystemInfo")
                cgi_http_status = sys_resp.status_code
                if sys_resp.status_code == 200:
                    sys_info = self.parse_cgi_response(sys_resp.text)
                if sys_resp.status_code in (200, 403) or cam_scan.is_online:
                    hdd_drives, storage_code, storage_err = await self.get_storage_info_with_status(client)
        except Exception as exc:
            logger.debug("Detailed test CGI probe exception on %s:%s: %s", self.ip, self.port, exc)

        detected_model = sys_info.get("deviceType") or sys_info.get("machineName") or ""
        overall_success = cam_scan.is_online or (cgi_http_status == 200)

        if overall_success:
            parts = [f"Kết nối thành công tới {self.ip}:{self.port}"]
            if cam_scan.is_online:
                parts.append(
                    f"Camera ({cam_scan.used_protocol}, {cam_scan.latency_ms}ms): "
                    f"{cam_scan.summary['online']} Online, {cam_scan.summary['offline']} Offline, "
                    f"{cam_scan.summary['empty'] + cam_scan.summary['disabled']} Trống/Tắt"
                )
            elif cam_scan.error_message:
                parts.append(f"Cảnh báo đọc camera: {cam_scan.error_message}")
            if hdd_drives:
                tot_gb = sum(int(d.get("total_bytes") or 0) for d in hdd_drives) / (1024 ** 3)
                parts.append(f"Ổ cứng: {len(hdd_drives)} HDD ({tot_gb:.1f} GB)")
            elif storage_err:
                parts.append(f"Ổ cứng: {storage_err}")

            return {
                "success": True,
                "status_code": 200,
                "message": " | ".join(parts),
                "detected_model": detected_model or None,
                "used_protocol": cam_scan.used_protocol,
                "used_scheme": effective_scheme,
                "latency_ms": cam_scan.latency_ms,
                "camera_ok": cam_scan.is_online,
                "camera_error": cam_scan.error_message,
                "camera_summary": cam_scan.summary,
                "storage_ok": bool(hdd_drives),
                "storage_status_code": storage_code,
                "storage_error": storage_err,
                "hdd_count": len(hdd_drives),
            }

        # Failed completely
        status_code = 401 if (cam_scan.nvr_status == "auth_error" or cgi_http_status == 401) else (
            403 if cam_scan.nvr_status == "permission_denied" else 503
        )
        return {
            "success": False,
            "status_code": status_code,
            "message": cam_scan.error_message or f"Không thể kết nối tới {self.ip}:{self.port}.",
            "detected_model": detected_model or None,
            "used_protocol": None,
            "used_scheme": effective_scheme,
            "latency_ms": cam_scan.latency_ms,
            "camera_ok": False,
            "camera_error": cam_scan.error_message,
            "camera_summary": cam_scan.summary,
            "storage_ok": False,
            "storage_status_code": storage_code,
            "storage_error": storage_err,
            "hdd_count": 0,
        }

    async def get_system_info(self, client: httpx.AsyncClient, scheme: Optional[str] = None) -> Dict[str, str]:
        """Fetch general system and hardware information."""
        url = f"{self._build_base_url(scheme)}/cgi-bin/magicBox.cgi?action=getSystemInfo"
        try:
            resp = await client.get(url)
            if resp.status_code == 200:
                return self.parse_cgi_response(resp.text)
        except Exception as exc:
            logger.debug("Failed to get system info from %s: %s", self.ip, exc)
        return {}

    async def get_storage_info_with_status(
        self,
        client: httpx.AsyncClient,
        scheme: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], Optional[int], Optional[str]]:
        """Fetch HDD info and distinguish HTTP 403/401 permission denial from empty/no-disk states."""
        candidate_endpoints = [
            "/cgi-bin/storageDevice.cgi?action=getDeviceAllInfo",
            "/cgi-bin/storageDevice.cgi?action=factory.getDeviceAllInfo",
            "/cgi-bin/storageDevice.cgi?action=factory.getPortInfo",
            "/cgi-bin/storageDevice.cgi?action=getDeviceState",
            "/cgi-bin/storageDevice.cgi?action=factory.getCollect",
            "/cgi-bin/configManager.cgi?action=getConfig&name=StorageGroup",
            "/cgi-bin/configManager.cgi?action=getConfig&name=Storage",
        ]

        seen_codes: List[int] = []
        saw_authority_failure = False
        saw_timeout = False
        base = self._build_base_url(scheme)

        for endpoint in candidate_endpoints:
            url = f"{base}{endpoint}"
            try:
                resp = await client.get(url)
                seen_codes.append(resp.status_code)
                body = resp.text.strip()
                if "authority:check failure" in body.lower() or resp.status_code == 403:
                    saw_authority_failure = True
                if resp.status_code == 200 and body:
                    drives = self._parse_storage_response(resp.text)
                    if drives:
                        logger.info("Found %d storage device(s) on %s via %s", len(drives), self.ip, endpoint)
                        return drives, 200, None
            except httpx.TimeoutException as exc:
                saw_timeout = True
                logger.debug("Storage probe timed out on %s [%s]: %s", self.ip, endpoint, exc)
            except Exception as exc:
                logger.debug("Storage probe failed on %s [%s]: %s", self.ip, endpoint, exc)

        if saw_authority_failure:
            err_msg = "HTTP 403 (Thiếu quyền đọc ổ cứng trên đầu ghi)"
            logger.warning("Storage access denied on NVR %s: %s", self.ip, err_msg)
            return [], 403, err_msg

        if 401 in seen_codes:
            err_msg = "HTTP 401 (Không đủ quyền xác thực đọc ổ cứng trên đầu ghi)"
            logger.warning("Storage authentication rejected on NVR %s: %s", self.ip, err_msg)
            return [], 401, err_msg

        if saw_timeout and not seen_codes:
            logger.warning("All storage CGI probes timed out on NVR %s (possible HDD I/O hang).", self.ip)
            return [], 408, None

        logger.warning("Could not retrieve storage information for NVR %s from any CGI endpoint.", self.ip)
        last_code = seen_codes[-1] if seen_codes else None
        return [], last_code, None

    async def get_storage_info(self, client: httpx.AsyncClient) -> List[Dict[str, Any]]:
        """Fetch Hard Disk Drive (HDD) status and details with multi-endpoint fallback."""
        drives, _, _ = await self.get_storage_info_with_status(client)
        return drives

    def _parse_storage_response(self, text: str) -> List[Dict[str, Any]]:
        """Extract HDD drive entries, statuses, capacities, and error states from CGI response."""
        text = text.strip()
        if not text:
            return []

        # 1. Check if response is JSON (modern Dahua firmware 4.0+)
        if text.startswith("{") and text.endswith("}"):
            try:
                json_data = json.loads(text)
                json_drives = self._parse_json_storage(json_data)
                if json_drives:
                    return json_drives
            except Exception:
                pass

        data = self.parse_cgi_response(text)
        pattern = re.compile(r".*?\[(\d+)\](?:\.Detail\[(\d+)\])?\.(\w+)$", re.IGNORECASE)

        records: Dict[Any, Dict[str, Any]] = {}
        top_level_names: Dict[str, str] = {}
        top_level_states: Dict[str, str] = {}

        for key, val in data.items():
            match = pattern.match(key)
            if match:
                dev_idx, detail_idx, prop = match.groups()
                prop_lower = prop.lower()
                rec_key = (dev_idx, detail_idx)
                if rec_key not in records:
                    records[rec_key] = {}
                records[rec_key][prop_lower] = val

                if detail_idx is None:
                    if prop_lower in ("name", "path"):
                        top_level_names[dev_idx] = val
                    elif prop_lower == "state":
                        top_level_states[dev_idx] = val

        disks: Dict[str, Dict[str, Any]] = {}

        for (dev_idx, detail_idx), props in records.items():
            has_details = any(d_idx is not None for (d_i, d_idx) in records.keys() if d_i == dev_idx)
            if detail_idx is None and has_details:
                continue

            path = props.get("path") or ""
            state = props.get("state") or top_level_states.get(dev_idx) or "Normal"
            is_err_val = props.get("iserror", "false").lower() in ("true", "1", "yes")
            is_err = is_err_val or (
                state.lower() not in ("normal", "ok", "success", "idle", "busy", "sleeping", "true", "1")
            )

            total_raw = props.get("totalbytes") or props.get("capacity") or 0
            used_raw = props.get("usedbytes") or 0
            free_raw = props.get("freebytes") or props.get("freespace") or props.get("remainbytes") or 0

            try:
                num = int(float(total_raw))
                total_bytes = num if num > 100_000_000 else num * 1024 * 1024
            except (ValueError, TypeError):
                total_bytes = 0

            try:
                num = int(float(used_raw))
                used_bytes = num if num > 100_000_000 else num * 1024 * 1024
            except (ValueError, TypeError):
                used_bytes = 0

            try:
                num = int(float(free_raw))
                free_bytes = num if num > 100_000_000 else num * 1024 * 1024
            except (ValueError, TypeError):
                free_bytes = max(0, total_bytes - used_bytes)

            m_sd_part = re.search(r"(/dev/sd[a-z])(\d+)$", path, re.IGNORECASE) or re.search(
                r"\b(sd[a-z])(\d+)$", path, re.IGNORECASE
            )
            m_sd_drive = re.search(r"(/dev/sd[a-z])$", path, re.IGNORECASE) or re.search(
                r"\b(sd[a-z])$", path, re.IGNORECASE
            )

            if m_sd_part:
                base_drive = m_sd_part.group(1).lower()
                if not base_drive.startswith("/dev/"):
                    base_drive = f"/dev/{base_drive}"
                is_part = True
            elif m_sd_drive:
                base_drive = m_sd_drive.group(1).lower()
                if not base_drive.startswith("/dev/"):
                    base_drive = f"/dev/{base_drive}"
                is_part = False
            else:
                if top_level_names.get(dev_idx) and re.match(r"^(/dev/sd[a-z])", top_level_names[dev_idx], re.IGNORECASE):
                    base_drive = top_level_names[dev_idx]
                    is_part = detail_idx is not None
                else:
                    idx_val = int(detail_idx) if detail_idx is not None else int(dev_idx)
                    letter = chr(97 + (idx_val % 26))
                    base_drive = f"/dev/sd{letter}"
                    is_part = False

            op_raw = props.get("type") or "Read-Write"
            if op_raw.lower() in ("readwrite", "rw"):
                disk_op = "Read-Write"
            elif op_raw.lower() in ("readonly", "ro"):
                disk_op = "Read-Only"
            else:
                disk_op = op_raw

            if base_drive not in disks:
                top_state = top_level_states.get(dev_idx) or state
                disks[base_drive] = {
                    "id": f"dev_{base_drive.replace('/dev/', '')}",
                    "name": base_drive,
                    "path": base_drive,
                    "device_index": int(dev_idx),
                    "detail_index": int(detail_idx) if detail_idx is not None else 0,
                    "state": top_state,
                    "operation": disk_op,
                    "is_error": False,
                    "total_bytes": 0,
                    "used_bytes": 0,
                    "free_bytes": 0,
                    "partitions": [],
                }
            elif disk_op != "Read-Write":
                disks[base_drive]["operation"] = disk_op

            disk = disks[base_drive]
            if is_err:
                disk["is_error"] = True
                disk["state"] = state

            if is_part:
                disk["partitions"].append({
                    "id": f"{disk['id']}_part_{len(disk['partitions'])}",
                    "path": path or f"{base_drive}{len(disk['partitions'])}",
                    "device_index": int(dev_idx),
                    "detail_index": int(detail_idx) if detail_idx is not None else len(disk["partitions"]),
                    "state": state,
                    "is_error": is_err,
                    "total_bytes": total_bytes,
                    "used_bytes": used_bytes,
                    "free_bytes": free_bytes,
                })
            else:
                disk["total_bytes"] += total_bytes
                disk["used_bytes"] += used_bytes
                disk["free_bytes"] += free_bytes

        drives_list: List[Dict[str, Any]] = []
        for disk_idx, disk in enumerate(disks.values()):
            if disk["partitions"]:
                disk["total_bytes"] = sum(p["total_bytes"] for p in disk["partitions"])
                disk["used_bytes"] = sum(p["used_bytes"] for p in disk["partitions"])
                disk["free_bytes"] = max(0, disk["total_bytes"] - disk["used_bytes"])
            else:
                disk["free_bytes"] = max(0, disk["total_bytes"] - disk["used_bytes"])

            disk["device_name"] = f"HDD{disk_idx + 1}"
            disk["operation"] = disk.get("operation") or "Read-Write"
            raw_st = disk.get("state") or "Normal"
            if not disk["is_error"] and raw_st.lower() in ("normal", "ok", "success", "idle", "busy", "sleeping"):
                disk["status_text"] = "Disk Normal"
            else:
                disk["status_text"] = f"Disk {raw_st}"

            tot_g = round(disk["total_bytes"] / (1024 ** 3), 2)
            free_g = round(disk["free_bytes"] / (1024 ** 3), 2)
            used_g = round(disk["used_bytes"] / (1024 ** 3), 2)
            disk["total_space_g"] = tot_g
            disk["free_space_g"] = free_g
            disk["used_space_g"] = used_g
            disk["free_total_space"] = f"{free_g:.2f}G/{tot_g:.2f}G"
            drives_list.append(disk)

        if drives_list:
            return drives_list

        # 3. Match factory.getPortInfo
        if "info.Total" in data:
            try:
                total_ports = int(data.get("info.Total", 0))
                plugged_ports = int(data.get("info.Plug", total_ports))
                bad_count = int(data.get("info.Bad", 0))
                for i in range(max(1, plugged_ports)):
                    letter = chr(97 + i)
                    is_bad = i < bad_count
                    drives_list.append({
                        "id": f"port_sata_{i}",
                        "name": f"/dev/sd{letter}",
                        "device_index": i,
                        "detail_index": 0,
                        "state": "Error" if is_bad else "Normal",
                        "is_error": is_bad,
                        "total_bytes": 0,
                        "used_bytes": 0,
                        "free_bytes": 0,
                        "path": f"/dev/sd{letter} (Cổng SATA {i + 1})",
                        "partitions": [],
                    })
                if drives_list:
                    return drives_list
            except Exception as exc:
                logger.debug("PortInfo parse error: %s", exc)

        # 4. Match factory.getCollect
        collect_pattern = re.compile(r"^list\[(\d+)\]$", re.IGNORECASE)
        for key, val in data.items():
            m = collect_pattern.match(key)
            if m and val and ("/dev/" in val or "/mnt/" in val):
                idx = int(m.group(1))
                drives_list.append({
                    "id": f"collect_disk_{idx}",
                    "name": val,
                    "device_index": idx,
                    "detail_index": 0,
                    "state": "Normal",
                    "is_error": False,
                    "total_bytes": 0,
                    "used_bytes": 0,
                    "free_bytes": 0,
                    "path": val,
                    "partitions": [],
                })
        if drives_list:
            return drives_list

        # 5. Match StorageGroup paths
        for key, val in data.items():
            if "path" in key.lower() and ("/dev/" in val or "/mnt/" in val):
                drives_list.append({
                    "id": f"disk_{len(drives_list)}",
                    "name": val,
                    "device_index": len(drives_list),
                    "detail_index": 0,
                    "state": "Normal",
                    "is_error": False,
                    "total_bytes": 0,
                    "used_bytes": 0,
                    "free_bytes": 0,
                    "path": val,
                    "partitions": [],
                })
        return drives_list

    def _parse_json_storage(self, node: Any) -> List[Dict[str, Any]]:
        """Recursively search JSON dictionary for storage disk objects."""
        found: List[Dict[str, Any]] = []
        if isinstance(node, dict):
            if any(k in node for k in ("TotalBytes", "Capacity", "Path", "IsError", "State")):
                state_val = str(node.get("State", "Normal"))
                is_err = bool(node.get("IsError", False)) or state_val.lower() not in (
                    "normal", "ok", "success", "idle", "busy", "sleeping"
                )
                total = int(node.get("TotalBytes") or node.get("Capacity") or 0)
                used = int(node.get("UsedBytes") or 0)
                path = str(node.get("Path") or node.get("Name") or f"/dev/sd{chr(97 + len(found))}")
                found.append({
                    "id": f"json_disk_{len(found)}",
                    "path": path,
                    "state": state_val,
                    "is_error": is_err,
                    "total_bytes": total if total > 100_000_000 else total * 1024 * 1024,
                    "used_bytes": used if used > 100_000_000 else used * 1024 * 1024,
                })
            else:
                for v in node.values():
                    found.extend(self._parse_json_storage(v))
        elif isinstance(node, list):
            for item in node:
                found.extend(self._parse_json_storage(item))
        return found

    # =========================================================================
    # UNIFIED POLL METHODS
    # =========================================================================
    async def poll_all(self, refresh_meta: bool = False) -> DahuaPollResult:
        """Execute full health check: live RPC2/CGI Camera Status + System Info + Storage HDD."""
        started = time.monotonic()

        # 1. Scan real camera Online/Offline statuses (RPC2 -> CGI auto fallback)
        cam_scan = await self.scan_cameras(refresh_meta=refresh_meta)
        effective_scheme = cam_scan.used_scheme or self.scheme

        # 2. Fetch System Info & Storage via HTTP CGI
        sys_info: Dict[str, str] = {}
        hdd_info: List[Dict[str, Any]] = []
        storage_code: Optional[int] = None
        storage_err: Optional[str] = None
        cgi_error: Optional[str] = None

        try:
            async with self._create_client(scheme=effective_scheme) as client:
                sys_info = await self.get_system_info(client, scheme=effective_scheme)
                if sys_info or cam_scan.is_online:
                    hdd_info, storage_code, storage_err = await self.get_storage_info_with_status(
                        client, scheme=effective_scheme
                    )
        except httpx.ConnectTimeout:
            cgi_error = f"Hết thời gian chờ kết nối sau {self.timeout_seconds} giây."
        except httpx.ConnectError as exc:
            cgi_error = f"Lỗi kết nối mạng: {exc}"
        except Exception as exc:
            cgi_error = str(exc)

        is_online = cam_scan.is_online or bool(sys_info) or bool(hdd_info)
        latency_ms = cam_scan.latency_ms or int((time.monotonic() - started) * 1000)

        if not is_online:
            return DahuaPollResult(
                is_online=False,
                status=NVRStatus.OFFLINE,
                latency_ms=latency_ms,
                camera_error=cam_scan.error_message,
                error_message=cam_scan.error_message or cgi_error or "Không thể kết nối NVR hoặc sai thông tin đăng nhập.",
            )

        cameras = cam_scan.channels if cam_scan.is_online else []
        configured_cams = [c for c in cameras if c.get("status") in ("ONLINE", "OFFLINE", "WARNING")]
        ch_count = len(configured_cams)
        offline_channels = sorted(c["channel_no"] for c in cameras if c.get("status") == "OFFLINE")

        hdd_errors = [d for d in hdd_info if d.get("is_error")]
        storage_timed_out = (storage_code == 408)

        status = NVRStatus.ONLINE
        if hdd_errors:
            status = NVRStatus.ERROR
        elif offline_channels or storage_err or storage_timed_out or (not cam_scan.is_online and cam_scan.error_message):
            status = NVRStatus.WARNING

        return DahuaPollResult(
            is_online=True,
            status=status,
            device_info=sys_info,
            hdd_status=hdd_info,
            hdd_errors=hdd_errors,
            channel_count=ch_count,
            offline_channels=offline_channels,
            cameras=cameras,
            cameras_scanned=cam_scan.is_online,
            used_protocol=cam_scan.used_protocol,
            used_scheme=effective_scheme,
            latency_ms=latency_ms,
            camera_error=cam_scan.error_message if not cam_scan.is_online else None,
            storage_status_code=storage_code,
            storage_error=storage_err,
            storage_timed_out=storage_timed_out,
        )

    async def poll_storage_only(self) -> DahuaPollResult:
        """Fast lightweight poll strictly for connectivity and HDD storage capacity/health."""
        async with self._create_client() as client:
            try:
                sys_info = await self.get_system_info(client)
                hdd_info, storage_code, storage_err = await self.get_storage_info_with_status(client)

                if not sys_info and not hdd_info:
                    return DahuaPollResult(
                        is_online=False,
                        status=NVRStatus.OFFLINE,
                        error_message="Không thể kết nối NVR hoặc sai thông tin đăng nhập.",
                    )

                storage_timed_out = (storage_code == 408)
                hdd_errors = [d for d in hdd_info if d.get("is_error")]
                if hdd_errors:
                    status = NVRStatus.ERROR
                elif storage_err or storage_timed_out:
                    status = NVRStatus.WARNING
                else:
                    status = NVRStatus.ONLINE

                return DahuaPollResult(
                    is_online=True,
                    status=status,
                    device_info=sys_info,
                    hdd_status=hdd_info,
                    hdd_errors=hdd_errors,
                    storage_status_code=storage_code,
                    storage_error=storage_err,
                    storage_timed_out=storage_timed_out,
                )

            except httpx.ConnectTimeout:
                return DahuaPollResult(
                    is_online=False,
                    status=NVRStatus.OFFLINE,
                    error_message=f"Hết thời gian chờ kết nối sau {self.timeout_seconds} giây.",
                )
            except httpx.ConnectError as exc:
                return DahuaPollResult(
                    is_online=False,
                    status=NVRStatus.OFFLINE,
                    error_message=f"Lỗi kết nối mạng: {exc}",
                )
            except Exception as exc:
                logger.error("Unexpected error polling storage on Dahua NVR %s: %s", self.ip, exc, exc_info=True)
                return DahuaPollResult(
                    is_online=False,
                    status=NVRStatus.ERROR,
                    error_message=str(exc),
                )
