from datetime import datetime, timedelta, timezone

from app.core.clock import utcnow


def test_utcnow_is_naive_and_in_utc():
    now = utcnow()
    assert now.tzinfo is None   # the DateTime columns store naive UTC
    assert abs(now - datetime.now(timezone.utc).replace(tzinfo=None)) < timedelta(seconds=5)
