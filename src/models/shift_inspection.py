from datetime import date, datetime
from enum import Enum as PyEnum
from typing import Optional

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base


class ShiftType(str, PyEnum):
    """Surveillance operational shift type."""
    MORNING = "MORNING"       # 07:00 - 14:00 (7 hours)
    AFTERNOON = "AFTERNOON"   # 14:00 - 07:00 next day (17 hours)


class ShiftStorageStatus(str, PyEnum):
    """Storage sufficiency evaluation status for the shift duration."""
    SAFE = "SAFE"                                   # Plenty of storage to last shift
    WARNING_LOW = "WARNING_LOW"                     # Storage low but meets shift duration
    CRITICAL_INSUFFICIENT = "CRITICAL_INSUFFICIENT" # Will exhaust before next shift starts


class ShiftInspection(Base):
    """Records HDD capacity checks and shift sufficiency predictions for each NVR."""

    __tablename__ = "shift_inspections"
    __table_args__ = (
        Index("uq_shift_date_type_nvr", "inspection_date", "shift_type", "nvr_id", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inspection_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    shift_type: Mapped[ShiftType] = mapped_column(
        Enum(ShiftType, name="shift_type_enum", native_enum=False),
        nullable=False,
        index=True,
    )
    shift_label: Mapped[str] = mapped_column(String(50), nullable=False)  # "Ca Sáng (07h-14h)" / "Ca Chiều (14h-07h)"
    shift_duration_hours: Mapped[float] = mapped_column(Float, nullable=False)  # 7.0 or 17.0

    nvr_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("nvrs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    nvr_name: Mapped[str] = mapped_column(String(100), nullable=False)
    nvr_ip: Mapped[str] = mapped_column(String(45), nullable=False)
    inspector_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    total_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    free_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)

    # Consumption & sufficiency metrics
    burn_rate_gb_per_hour: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    required_gb_for_shift: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    is_sufficient: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    shortfall_gb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    estimated_hours_remaining: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    status: Mapped[ShiftStorageStatus] = mapped_column(
        Enum(ShiftStorageStatus, name="shift_storage_status_enum", native_enum=False),
        default=ShiftStorageStatus.SAFE,
        nullable=False,
        index=True,
    )

    telegram_sent: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    telegram_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    # Relationship
    nvr: Mapped["NVR"] = relationship("NVR", back_populates="shift_inspections")

    def __repr__(self) -> str:
        return (
            f"<ShiftInspection(id={self.id}, date='{self.inspection_date}', "
            f"shift='{self.shift_type}', nvr='{self.nvr_name}', is_sufficient={self.is_sufficient})>"
        )
