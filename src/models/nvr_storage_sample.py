from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Index, Integer
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base


class NVRStorageSample(Base):
    """Lightweight time-series snapshot of NVR HDD usage recorded on each storage poll.

    Powers real-time 24h area charts on the TV Wallboard and makes HDD freeze / sudden
    disk resets immediately visible alongside Telegram watchdog alerts.
    Auto-pruned beyond 48 hours to keep SQLite/PostgreSQL storage footprint negligible.
    """

    __tablename__ = "nvr_storage_samples"
    __table_args__ = (
        Index("ix_nvr_storage_samples_nvr_ts", "nvr_id", "sampled_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nvr_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("nvrs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sampled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        index=True,
    )
    total_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    free_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    used_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    def __repr__(self) -> str:
        return (
            f"<NVRStorageSample(nvr_id={self.nvr_id}, ts='{self.sampled_at}', "
            f"used_pct={self.used_pct:.1f}%)>"
        )
