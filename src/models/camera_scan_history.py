from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, func
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base


class CameraScanHistory(Base):
    """Snapshot history of camera status scans across all NVRs or a single NVR."""

    __tablename__ = "camera_scan_histories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scan_type: Mapped[str] = mapped_column(String(20), default="all", nullable=False, index=True)  # all | single
    nvr_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("nvrs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    has_issues: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    nvr_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    nvr_online: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    nvr_offline: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cameras_online: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cameras_offline: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cameras_warning: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cameras_inactive: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    snapshot: Mapped[List[Dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)

    def __repr__(self) -> str:
        return (
            f"<CameraScanHistory(id={self.id}, type='{self.scan_type}', "
            f"online={self.cameras_online}, offline={self.cameras_offline})>"
        )
