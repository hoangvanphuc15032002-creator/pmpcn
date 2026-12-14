from datetime import datetime
from enum import Enum as PyEnum
from typing import Any, Dict, Optional

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, JSON, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base


class EventType(str, PyEnum):
    """Categorization of system and device events."""
    NVR_ONLINE = "NVR_ONLINE"
    NVR_OFFLINE = "NVR_OFFLINE"
    HDD_ERROR = "HDD_ERROR"
    HDD_NORMAL = "HDD_NORMAL"
    VIDEO_LOSS = "VIDEO_LOSS"
    VIDEO_RESTORED = "VIDEO_RESTORED"
    CONFIG_ERROR = "CONFIG_ERROR"
    SYSTEM_ALERT = "SYSTEM_ALERT"


class EventSeverity(str, PyEnum):
    """Event severity levels."""
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class EventLog(Base):
    """Historical audit and alert log for NVR status changes, disk errors, and video loss."""

    __tablename__ = "event_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nvr_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("nvrs.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    event_type: Mapped[EventType] = mapped_column(
        Enum(EventType, name="event_type_enum", native_enum=False),
        nullable=False,
        index=True,
    )
    severity: Mapped[EventSeverity] = mapped_column(
        Enum(EventSeverity, name="event_severity_enum", native_enum=False),
        nullable=False,
        index=True,
    )
    message: Mapped[str] = mapped_column(String(500), nullable=False)
    details: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    is_resolved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )

    # Relationships
    nvr: Mapped[Optional["NVR"]] = relationship("NVR", back_populates="event_logs")

    def __repr__(self) -> str:
        return f"<EventLog(id={self.id}, nvr_id={self.nvr_id}, type='{self.event_type}', severity='{self.severity}')>"

