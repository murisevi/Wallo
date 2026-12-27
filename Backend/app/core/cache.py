"""Redis cache helpers for Wallo.

Provides a thin wrapper around redis.asyncio so that:
- Cache misses fall back to executing the real fetch function.
- If Redis is unavailable the whole app keeps working (graceful degradation).
- Callers just need to call `cached_response()` — no Redis awareness required.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Longest a request waits for Redis to confirm a deletion, in seconds.
INVALIDATE_TIMEOUT = 1.0
# Longest it waits to read or write an entry. Computing the answer again costs
# less than waiting any longer than this for a cache that does not respond.
CACHE_TIMEOUT = 0.25


async def cached_response(
    redis: Any | None,
    key: str,
    ttl: int,
    fetch_fn: Callable[[], Coroutine[Any, Any, T]],
    *,
    should_cache: Callable[[T], bool] | None = None,
    decode: Callable[[str | bytes], T] = json.loads,
    encode: Callable[[T], str] | None = None,
) -> T:
    """Return a cached value from Redis, or fetch + cache it on miss.

    Args:
        redis: An active ``redis.asyncio.Redis`` client, or ``None`` when Redis
               is unavailable (the function degrades gracefully to a direct call).
        key:   Cache key string.
        ttl:   Time-to-live in seconds.
        fetch_fn: Async callable that returns the value to cache on miss.
        should_cache: Optional predicate; if provided and returns ``False`` for
                      the fetched value, the response is returned without
                      writing it to Redis (e.g. degraded fallback payloads).
        decode: Parse and validate a hit. ValueError means the entry is stale.
        encode: Serialize a fresh result, defaulting to JSON.

    Returns:
        The cached or freshly fetched value, deserialized from JSON.
    """
    if redis is not None:
        try:
            raw = await asyncio.wait_for(redis.get(key), timeout=CACHE_TIMEOUT)
        except Exception as exc:
            # Type only: connection errors can include the Redis URL or credentials.
            logger.warning(
                "Redis GET failed (key=%s): %s — falling back to DB",
                key,
                type(exc).__name__,
            )
            # It has just failed: do not wait for it a second time to write.
            redis = None
        else:
            if raw is not None:
                try:
                    value = decode(raw)
                except ValueError:
                    # Redis is healthy. Replace incompatible data on a fresh fetch.
                    logger.debug("Incompatible cache entry key=%s", key)
                else:
                    logger.debug("Cache HIT  key=%s", key)
                    return value

    result = await fetch_fn()

    if redis is not None and (should_cache is None or should_cache(result)):
        try:
            payload = encode(result) if encode else json.dumps(result, default=str)
            await asyncio.wait_for(
                redis.setex(key, ttl, payload), timeout=CACHE_TIMEOUT
            )
            logger.debug("Cache SET  key=%s  ttl=%ds", key, ttl)
        except Exception as exc:
            logger.warning("Redis SET failed (key=%s): %s", key, type(exc).__name__)

    return result


async def invalidate_key(redis: Any | None, key: str) -> None:
    """Delete one known cache key. Call it only after committing the change.

    Never raises nor blocks for long: if Redis is unavailable or does not answer
    in time, the entry simply lives until its TTL expires.
    """
    if redis is None:
        return
    try:
        await asyncio.wait_for(redis.delete(key), timeout=INVALIDATE_TIMEOUT)
        logger.debug("Cache invalidated key=%s", key)
    except Exception as exc:
        # Type only: connection errors can include the Redis URL or credentials.
        logger.warning("Redis DEL failed (key=%s): %s", key, type(exc).__name__)


async def commit_and_invalidate_dashboard(
    db: AsyncSession, redis: Any | None, user_id: uuid.UUID
) -> None:
    """Commit the request's changes, then drop the user's cached dashboard.

    ``get_db`` commits only once the endpoint has returned. Deleting the key
    before that commit would let a concurrent GET /dashboard cache the old data
    again. If the commit fails, the error propagates, ``get_db`` rolls back and
    the cache is left alone.
    """
    await db.commit()
    await invalidate_key(redis, f"dashboard:{user_id}")
