from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.core.time_utils import UTCDateTime
from src.models.nvr import NVRStatus


def _clean_host(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    cleaned = v.strip()
    if cleaned.lower().startswith("https://"):
        cleaned = cleaned[8:]
    elif cleaned.lower().startswith("http://"):
        cleaned = cleaned[7:]
    cleaned = cleaned.split("/", 1)[0].strip()
    return cleaned


class NVRBase(BaseModel):
    """Base fields for Dahua NVR configuration."""
    name: str = Field(..., min_length=1, max_length=100, examples=["Main Entrance NVR"])
    ip: str = Field(..., min_length=3, max_length=45, examples=["192.168.1.100"])
    port: int = Field(default=80, ge=1, le=65535, examples=[80])
    scheme: Literal["http", "https"] = Field(default="http")
    protocol: Literal["auto", "rpc2", "cgi"] = Field(default="auto")
    model: Optional[str] = Field(default=None, max_length=100, examples=["DHI-NVR5232-EI"])
    total_channels: int = Field(default=32, ge=1, le=256)
    username: str = Field(default="admin", min_length=1, max_length=50, examples=["admin"])
    location: Optional[str] = Field(None, max_length=255, examples=["Building A - 1st Floor Server Room"])
    check_storage: bool = Field(
        default=True,
        description="Enable HDD storage polling, watchdog, and shift audits (disable for camera-only NVRs)",
    )

    @field_validator("ip", mode="before")
    @classmethod
    def normalize_ip(cls, v: Any) -> Any:
        return _clean_host(v) if isinstance(v, str) else v

    @field_validator("scheme", mode="before")
    @classmethod
    def normalize_scheme(cls, v: Any) -> str:
        if isinstance(v, str) and v.strip().lower() == "https":
            return "https"
        return "http"

    @field_validator("protocol", mode="before")
    @classmethod
    def normalize_protocol(cls, v: Any) -> str:
        if isinstance(v, str) and v.strip().lower() in ("auto", "rpc2", "cgi"):
            return v.strip().lower()
        return "auto"


class NVRCreate(NVRBase):
    """Schema for adding a new Dahua NVR."""
    password: str = Field(..., min_length=1, max_length=255, examples=["admin123456"])


class NVRUpdate(BaseModel):
    """Schema for updating an existing Dahua NVR."""
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    ip: Optional[str] = Field(None, min_length=3, max_length=45)
    port: Optional[int] = Field(None, ge=1, le=65535)
    scheme: Optional[Literal["http", "https"]] = None
    protocol: Optional[Literal["auto", "rpc2", "cgi"]] = None
    model: Optional[str] = Field(None, max_length=100)
    total_channels: Optional[int] = Field(None, ge=1, le=256)
    username: Optional[str] = Field(None, min_length=1, max_length=50)
    password: Optional[str] = Field(None, min_length=1, max_length=255)
    location: Optional[str] = Field(None, max_length=255)
    check_storage: Optional[bool] = None

    @field_validator("ip", mode="before")
    @classmethod
    def normalize_ip(cls, v: Any) -> Any:
        return _clean_host(v) if isinstance(v, str) else v

    @field_validator("scheme", mode="before")
    @classmethod
    def normalize_scheme(cls, v: Any) -> Optional[str]:
        if v is None or v == "":
            return None
        return "https" if str(v).strip().lower() == "https" else "http"

    @field_validator("protocol", mode="before")
    @classmethod
    def normalize_protocol(cls, v: Any) -> Optional[str]:
        if v is None or v == "":
            return None
        val = str(v).strip().lower()
        return val if val in ("auto", "rpc2", "cgi") else "auto"


class NVRResponse(NVRBase):
    """Full NVR response schema including operational status, camera summary, and drive metrics."""
    id: int
    status: NVRStatus
    channel_count: int
    offline_channels: List[int]
    hdd_status: List[Dict[str, Any]]
    storage_error: Optional[str] = None
    used_protocol: Optional[str] = None
    last_camera_scan_at: Optional[UTCDateTime] = None
    last_scan_latency_ms: Optional[int] = None
    last_camera_error: Optional[str] = None
    last_polled_at: Optional[UTCDateTime]
    created_at: UTCDateTime
    updated_at: UTCDateTime

    model_config = ConfigDict(from_attributes=True)


class NVRListResponse(BaseModel):
    """Paginated or listed NVR collection."""
    total: int
    items: List[NVRResponse]


class NVRManualPollResponse(BaseModel):
    """Response returned when an immediate manual poll is triggered on an NVR."""
    success: bool
    nvr_id: int
    nvr_name: str
    status: NVRStatus
    is_online: bool
    offline_channels: List[int]
    hdd_errors: List[Dict[str, Any]]
    storage_error: Optional[str] = None
    used_protocol: Optional[str] = None
    online_cameras: int = 0
    offline_cameras: int = 0
    message: str
    polled_at: UTCDateTime


class NVRTestConnectionRequest(BaseModel):
    """Payload for testing connection, camera scanning, and storage access before saving."""
    ip: str = Field(..., min_length=3, max_length=45)
    port: int = Field(default=80, ge=1, le=65535)
    scheme: Literal["http", "https"] = Field(default="http")
    protocol: Literal["auto", "rpc2", "cgi"] = Field(default="auto")
    total_channels: int = Field(default=32, ge=1, le=256)
    username: str = Field(default="admin", min_length=1, max_length=50)
    password: Optional[str] = Field(default=None, max_length=255)
    nvr_id: Optional[int] = Field(default=None)

    @field_validator("ip", mode="before")
    @classmethod
    def normalize_ip(cls, v: Any) -> Any:
        return _clean_host(v) if isinstance(v, str) else v

    @field_validator("scheme", mode="before")
    @classmethod
    def normalize_scheme(cls, v: Any) -> str:
        return "https" if isinstance(v, str) and v.strip().lower() == "https" else "http"

    @field_validator("protocol", mode="before")
    @classmethod
    def normalize_protocol(cls, v: Any) -> str:
        if isinstance(v, str) and v.strip().lower() in ("auto", "rpc2", "cgi"):
            return v.strip().lower()
        return "auto"


class NVRBulkCredentialsRequest(BaseModel):
    """Bulk update credentials / scheme / protocol across selected NVRs."""
    nvr_ids: Optional[List[int]] = Field(default=None, description="Target NVR IDs; empty/None applies to all")
    username: Optional[str] = Field(default=None, max_length=50)
    password: Optional[str] = Field(default=None, max_length=255)
    scheme: Optional[Literal["http", "https"]] = None
    protocol: Optional[Literal["auto", "rpc2", "cgi"]] = None
    rescan_after: bool = Field(default=False, description="Trigger immediate camera+storage rescan after saving")
