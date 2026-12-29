"""One agent run per conversation at a time.

The worker handles jobs in parallel, so a customer who sends two messages
quickly used to get two runs racing on the same ticket and the same LangGraph
checkpoint. Redis rather than a Postgres lock: a waiting run must not hold one
of the few database connections.
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from redis.asyncio import Redis
from redis.asyncio.lock import Lock
from redis.exceptions import LockError, RedisError

from app.config import settings
from app.logging import get_logger

logger = get_logger(__name__)

# Short, and renewed while held: if the worker dies, the conversation is free
# again within a minute instead of being stuck for a whole job timeout.
LOCK_TTL_SECONDS = 60


async def _keep_alive(lock: Lock) -> None:
    while True:
        await asyncio.sleep(LOCK_TTL_SECONDS / 3)
        try:
            await lock.reacquire()
        except RedisError:  # LockError is a RedisError
            logger.warning("conversation_lock_renew_failed", exc_info=True)


@asynccontextmanager
async def conversation_lock(conversation_id: int) -> AsyncGenerator[None]:
    """Waits until no other run holds this conversation. Waiters are not
    strictly first-come-first-served."""
    redis = Redis.from_url(settings.redis_url)
    try:
        lock = redis.lock(
            f"lock:conversation:{conversation_id}", timeout=LOCK_TTL_SECONDS, sleep=0.2
        )
        await lock.acquire()
        renewer = asyncio.create_task(_keep_alive(lock))
        try:
            yield
        finally:
            renewer.cancel()
            try:
                await lock.release()
            except LockError:
                logger.warning("conversation_lock_lost", conversation_id=conversation_id)
    finally:
        await redis.aclose()
