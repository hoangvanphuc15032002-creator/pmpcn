from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.core.time_utils import UTCDateTime


class CameraResponse(BaseModel):
    """Schema for a single camera channel."""
    id: int
    nvr_id: int
    channel_no: int
    slot_idx: int
    name: str
    ip: str
    device_type: Optional[str] = None
    vendor: Optional[str] = None
    serial_no: Optional[str] = None
    mac: Optional[str] = None
    http_port: int = 80
    rtsp_port: int = 554
    status: str  # ONLINE, OFFLINE, WARNING, DISABLED, UNASSIGNED
    raw_state: Optional[str] = None
    is_online: bool
    is_enabled: bool = True
    last_seen_at: Optional[UTCDateTime] = None
    last_polled_at: Optional[UTCDateTime] = None

    model_config = ConfigDict(from_attributes=True)


class NVRCameraMatrixResponse(BaseModel):
    """Full N-channel visual matrix representation for a Dahua NVR."""
    nvr_id: int
    nvr_name: str
    ip: str
    port: int
    scheme: str = "http"
    protocol: str = "auto"
    model: Optional[str] = None
    used_protocol: Optional[str] = None
    last_camera_scan_at: Optional[UTCDateTime] = None
    last_scan_latency_ms: Optional[int] = None
    last_camera_error: Optional[str] = None
    total_slots: int = 32
    total_configured: int
    online_count: int
    offline_count: int
    warning_count: int = 0
    disabled_count: int = 0
    unassigned_count: int
    channels: List[CameraResponse]

    model_config = ConfigDict(from_attributes=True)


class CameraOverviewItem(BaseModel):
    """Flattened camera record enriched with parent NVR metadata for global monitoring table & matrix."""
    id: Optional[int] = None
    nvr_id: int
    nvr_name: str
    nvr_ip: str
    nvr_port: int
    nvr_scheme: str = "http"
    nvr_status: str
    channel_no: int
    name: str
    camera_ip: str = ""
    device_type: Optional[str] = None
    vendor: Optional[str] = None
    status: str  # ONLINE | OFFLINE | WARNING | DISABLED | UNASSIGNED
    status_label: str
    raw_state: str = ""
    is_online: bool = False
    is_enabled: bool = True
    last_seen_at: Optional[UTCDateTime] = None
    last_polled_at: Optional[UTCDateTime] = None


class NVRCameraSummaryCard(BaseModel):
    """Compact per-NVR camera health summary for the Camera Monitor overview."""
    nvr_id: int
    name: str
    ip: str
    port: int
    scheme: str = "http"
    protocol: str = "auto"
    model: Optional[str] = None
    location: Optional[str] = None
    nvr_status: str
    used_protocol: Optional[str] = None
    latency_ms: Optional[int] = None
    last_camera_scan_at: Optional[UTCDateTime] = None
    error: Optional[str] = None
    total_slots: int = 32
    configured: int = 0
    online: int = 0
    offline: int = 0
    warning: int = 0
    disabled: int = 0
    empty: int = 0
    channels: List[CameraOverviewItem] = Field(default_factory=list)


class CameraOverviewTotals(BaseModel):
    """Aggregated system-wide camera monitoring KPIs."""
    nvr_total: int = 0
    nvr_online: int = 0
    nvr_offline: int = 0
    nvr_warning: int = 0
    total_slots: int = 0
    configured: int = 0
    online: int = 0
    offline: int = 0
    warning: int = 0
    disabled: int = 0
    empty: int = 0
    uptime_percentage: float = 0.0


class CameraOverviewResponse(BaseModel):
    """Global camera monitoring overview across all NVRs."""
    scanned_at: Optional[UTCDateTime] = None
    duration_ms: Optional[int] = None
    poll_interval_seconds: int = 60
    totals: CameraOverviewTotals
    nvrs: List[NVRCameraSummaryCard]
    cameras: List[CameraOverviewItem]


class CameraScanHistoryItem(BaseModel):
    """Serialized scan history snapshot."""
    id: int
    scan_type: str
    nvr_id: Optional[int] = None
    scanned_at: UTCDateTime
    duration_ms: int
    has_issues: bool
    totals: Dict[str, Any]
    nvrs: List[Dict[str, Any]]


class CameraScanHistoryResponse(BaseModel):
    """Paginated/filtered scan history list."""
    total_stored: int
    total_matched: int
    issue_count: int
    entries: List[CameraScanHistoryItem]
