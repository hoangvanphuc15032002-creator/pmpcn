from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base


class Camera(Base):
    """Camera channel configured on a Dahua NVR."""

    __tablename__ = "cameras"
    __table_args__ = (
        Index("uq_cameras_nvr_channel", "nvr_id", "channel_no", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nvr_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("nvrs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel_no: Mapped[int] = mapped_column(Integer, nullable=False, index=True)  # 1 to 32
    slot_idx: Mapped[int] = mapped_column(Integer, default=0, nullable=False)     # 0 to 31
    name: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    ip: Mapped[str] = mapped_column(String(45), default="", nullable=False, index=True)
    device_type: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)  # IPC model
    vendor: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)       # Vendor / protocol (Private/ONVIF)
    serial_no: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    mac: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    http_port: Mapped[int] = mapped_column(Integer, default=80, nullable=False)
    rtsp_port: Mapped[int] = mapped_column(Integer, default=554, nullable=False)

    # Status: ONLINE | OFFLINE | WARNING | DISABLED | UNASSIGNED
    status: Mapped[str] = mapped_column(String(20), default="UNASSIGNED", nullable=False, index=True)
    raw_state: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)     # Raw Dahua state (Connected, Unconnect, Disable, Empty...)
    is_online: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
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

    # Relationship
    nvr: Mapped["NVR"] = relationship("NVR", back_populates="cameras")

    def __repr__(self) -> str:
        return f"<Camera(id={self.id}, nvr_id={self.nvr_id}, ch={self.channel_no}, name='{self.name}', status='{self.status}')>"

