from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict

from src.core.time_utils import UTCDateTime
from src.models.event_log import EventSeverity, EventType


class EventLogResponse(BaseModel):
    """Event log audit record response."""
    id: int
    nvr_id: Optional[int]
    nvr_name: Optional[str] = None
    event_type: EventType
    severity: EventSeverity
    message: str
    details: Dict[str, Any]
    is_resolved: bool
    created_at: UTCDateTime

    model_config = ConfigDict(from_attributes=True)


class NVRStorageStat(BaseModel):
    """Storage metrics breakdown for an individual NVR device."""
    nvr_id: int
    nvr_name: str
    ip: str
    port: int
    location: Optional[str] = None
    status: str
    check_storage: bool = True
    channel_count: int = 0
    total_bytes: int = 0
    used_bytes: int = 0
    free_bytes: int = 0
    total_space_g: str = "0.00G"
    free_space_g: str = "0.00G"
    free_total_space: str = "0.00G/0.00G"
    used_pct: float = 0.0
    burn_rate_gb_h: float = 0.0
    hours_remaining: float = 0.0
    days_remaining: float = 0.0
    morning_required_gb: float = 0.0
    afternoon_required_gb: float = 0.0
    can_last_morning: bool = True
    can_last_afternoon: bool = True
    drives: List[Dict[str, Any]] = []
    storage_error: Optional[str] = None
    cameras_online: int = 0
    cameras_offline: int = 0
    cameras_warning: int = 0
    cameras_configured: int = 0
    cameras_total_slots: int = 32
    offline_camera_list: List[Dict[str, Any]] = []
    camera_channels: List[Dict[str, Any]] = []

    model_config = ConfigDict(from_attributes=True)


class DashboardStatsResponse(BaseModel):
    """Aggregated operational metrics for the web dashboard."""
    total_nvrs: int
    online_nvrs: int
    offline_nvrs: int
    warning_nvrs: int
    error_nvrs: int
    total_channels: int
    online_cameras: int = 0
    offline_cameras: int
    warning_cameras: int = 0
    hdd_error_count: int
    system_uptime_percentage: float
    recent_alerts: List[EventLogResponse]
    nvr_storage_breakdown: List[NVRStorageStat] = []

