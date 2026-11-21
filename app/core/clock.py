"""Current time as a naive UTC datetime - what the DateTime columns store."""
from datetime import datetime, timezone


def utcnow() -> datetime:
    """Replacement for datetime.utcnow(), which is deprecated; same naive-UTC value."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
