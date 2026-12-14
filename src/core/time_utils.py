from datetime import datetime, timezone
from typing import Annotated, Optional

from pydantic import AfterValidator


def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Attach UTC tzinfo to naive SQLite datetimes and normalize aware datetimes to UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_utc_iso(dt: Optional[datetime]) -> Optional[str]:
    """Serialize a datetime to an explicit RFC3339/ISO-8601 UTC string."""
    normalized = ensure_utc(dt)
    return normalized.isoformat() if normalized is not None else None


UTCDateTime = Annotated[datetime, AfterValidator(ensure_utc)]
