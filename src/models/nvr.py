from datetime import datetime
from enum import Enum as PyEnum
from typing import Any, Dict, List, Optional

from sqlalchemy import Boolean, DateTime, Enum, Index, Integer, String, JSON, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base


class NVRStatus(str, PyEnum):
    """Operational status of the NVR."""
    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"
    WARNING = "WARNING"
    ERROR = "ERROR"
    UNKNOWN = "UNKNOWN"


class NVR(Base):
    """Dahua NVR configuration and operational state."""

    __tablename__ = "nvrs"
    __table_args__ = (
        Index("uq_nvrs_ip_port", "ip", "port", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    ip: Mapped[str] = mapped_column(String(45), nullable=False, index=True)
    port: Mapped[int] = mapped_column(Integer, default=80, nullable=False)
    scheme: Mapped[str] = mapped_column(String(10), default="http", server_default="http", nullable=False)
    protocol: Mapped[str] = mapped_column(String(16), default="auto", server_default="auto", nullable=False)
    model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    total_channels: Mapped[int] = mapped_column(Integer, default=32, server_default="32", nullable=False)
    username: Mapped[str] = mapped_column(String(50), nullable=False)
    password: Mapped[str] = mapped_column(String(255), nullable=False)
    location: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    check_storage: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )

    status: Mapped[NVRStatus] = mapped_column(
        Enum(NVRStatus, name="nvr_status_enum", native_enum=False),
        default=NVRStatus.UNKNOWN,
        nullable=False,
        index=True,
    )
    channel_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    offline_channels: Mapped[List[int]] = mapped_column(JSON, default=list, nullable=False)
    hdd_status: Mapped[List[Dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    used_protocol: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    last_camera_scan_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_scan_latency_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_camera_error: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    last_polled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    cameras: Mapped[List["Camera"]] = relationship(
        "Camera",
        back_populates="nvr",
        cascade="all, delete-orphan",
        order_by="Camera.channel_no.asc()",
    )
    event_logs: Mapped[List["EventLog"]] = relationship(
        "EventLog",
        back_populates="nvr",
        cascade="all, delete-orphan",
        order_by="desc(EventLog.created_at)",
    )
    shift_inspections: Mapped[List["ShiftInspection"]] = relationship(
        "ShiftInspection",
        back_populates="nvr",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<NVR(id={self.id}, name='{self.name}', ip='{self.ip}:{self.port}', status='{self.status}')>"

    @property
    def storage_error(self) -> Optional[str]:
        """Return permission/access error message if the last HDD poll was denied (e.g. HTTP 403)."""
        if not getattr(self, "check_storage", True):
            return None
        if isinstance(self.hdd_status, list):
            for drive in self.hdd_status:
                if isinstance(drive, dict) and drive.get("permission_denied"):
                    return (
                        drive.get("error_message")
                        or drive.get("status_text")
                        or "HTTP 403 (Thiếu quyền đọc ổ cứng)"
                    )
        return None

