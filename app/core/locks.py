"""
Redis-backed mutual exclusion for Celery tasks.

Beat fires every 15-30 minutes regardless of whether the previous run finished.
Without a lock, two overlapping tailor/apply runs pick up the same rows and
tailor twice or - worse - submit an application twice.
"""
import logging
from contextlib import contextmanager

import redis

from app.core.config import settings

logger = logging.getLogger(__name__)

_client = None


def _redis():
    global _client
    if _client is None:
        _client = redis.Redis.from_url(settings.redis_url)
    return _client


@contextmanager
def task_lock(name: str, ttl: int | None = None):
    """
    Yields True if the lock was acquired, False if another run holds it.
    The TTL guarantees a crashed worker can't block the task forever.
    """
    key = f"job_hunter:lock:{name}"
    ttl = ttl or settings.task_lock_ttl_seconds
    try:
        client = _redis()
        acquired = bool(client.set(key, "1", nx=True, ex=ttl))
    except redis.RedisError as e:
        # Fail closed: running unlocked risks double-applying, skipping one run doesn't.
        logger.error(f"Could not reach Redis for lock '{name}': {e} - skipping run")
        yield False
        return

    try:
        if not acquired:
            logger.info(f"Task '{name}' already running - skipping this run")
        yield acquired
    finally:
        if acquired:
            try:
                client.delete(key)
            except redis.RedisError:
                pass  # TTL will clear it
