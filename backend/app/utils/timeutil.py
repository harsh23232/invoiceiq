from datetime import datetime, timezone


def utcnow() -> datetime:
    """Naive UTC timestamp (SQLite DateTime columns do not keep tz info)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
