"""Redis cache helpers for Wallo.

Provides a thin wrapper around redis.asyncio so that:
- Cache misses fall back to executing the real fetch function.
- If Redis is unavailable the whole app keeps working (graceful degradation).
- Callers just need to call `cached_response()` — no Redis awareness required.

An answer computed before a change must never be stored after it. Each key has a
*generation*, a random value that every invalidation replaces: an answer is stored only
if the generation is still the one from before computing it. Redis compares and writes
in one script, so nothing can get in between.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import uuid
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging_utils import opaque_ref

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Longest a request waits for Redis to confirm a deletion, in seconds.
INVALIDATE_TIMEOUT = 1.0
# Longest it waits to read or write an entry. Computing the answer again costs
# less than waiting any longer than this for a cache that does not respond.
CACHE_TIMEOUT = 0.25

# Much longer than any answer takes. If a generation expires or is evicted meanwhile,
# the answer is not stored, which is always safe.
GENERATION_TTL = 24 * 60 * 60

# KEYS: generation. ARGV: value to use if there is none, its TTL.
OPEN_GENERATION_SCRIPT = """
local generation = redis.call('GET', KEYS[1])
if not generation then
  generation = ARGV[1]
  redis.call('SET', KEYS[1], generation, 'EX', ARGV[2])
end
return generation
"""

# KEYS: entry, generation. ARGV: expected generation, TTL of the entry, entry.
STORE_SCRIPT = """
if redis.call('GET', KEYS[2]) ~= ARGV[1] then
  return 0
end
redis.call('SET', KEYS[1], ARGV[3], 'EX', ARGV[2])
return 1
"""

# KEYS: entry, generation. ARGV: new generation, its TTL.
INVALIDATE_SCRIPT = """
local deleted = redis.call('DEL', KEYS[1])
redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[2])
return deleted
"""

# The same idea inside this process. It covers the clients without scripts (the test
# doubles) and the invalidations that Redis could not confirm.
_MAX_EPOCH_KEYS = 8192
_epochs = itertools.count(1)
_invalidation_epochs: dict[str, int] = {}
# Epoch of the keys that are not in the dictionary.
_default_epoch = 0


def _local_epoch(key: str) -> int:
    return _invalidation_epochs.get(key, _default_epoch)


def _bump_local_epoch(key: str) -> None:
    global _default_epoch
    if len(_invalidation_epochs) >= _MAX_EPOCH_KEYS and key not in _invalidation_epochs:
        # Forgetting a key must look like a change, never like nothing happened.
        _invalidation_epochs.clear()
        _default_epoch = next(_epochs)
    _invalidation_epochs[key] = next(_epochs)


def _generation_key(key: str) -> str:
    return f"{key}:gen"


def _supports_scripts(redis: Any) -> bool:
    return hasattr(redis, "eval")


async def _open_generation(redis: Any, key: str) -> Any:
    return await asyncio.wait_for(
        redis.eval(
            OPEN_GENERATION_SCRIPT,
            1,
            _generation_key(key),
            uuid.uuid4().hex,
            GENERATION_TTL,
        ),
        timeout=CACHE_TIMEOUT,
    )


async def _store(
    redis: Any, key: str, ttl: int, payload: str, generation: Any, epoch: int
) -> bool:
    """Write the entry unless the key was invalidated since ``generation``/``epoch``."""
    if _local_epoch(key) != epoch:
        return False
    if _supports_scripts(redis):
        stored = await asyncio.wait_for(
            redis.eval(
                STORE_SCRIPT, 2, key, _generation_key(key), generation, ttl, payload
            ),
            timeout=CACHE_TIMEOUT,
        )
        return bool(stored)
    await asyncio.wait_for(redis.setex(key, ttl, payload), timeout=CACHE_TIMEOUT)
    if _local_epoch(key) != epoch:
        # Invalidated while writing: the deletion may have come before the entry.
        await asyncio.wait_for(redis.delete(key), timeout=INVALIDATE_TIMEOUT)
        return False
    return True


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
                opaque_ref(key),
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
                    logger.debug("Incompatible cache entry key=%s", opaque_ref(key))
                else:
                    logger.debug("Cache HIT  key=%s", opaque_ref(key))
                    return value

    # Both before computing the answer: any later invalidation makes it stale.
    epoch = _local_epoch(key)
    generation: Any = None
    if redis is not None and _supports_scripts(redis):
        try:
            generation = await _open_generation(redis, key)
        except Exception as exc:
            logger.warning(
                "Redis generation failed (key=%s): %s",
                opaque_ref(key),
                type(exc).__name__,
            )
            redis = None

    result = await fetch_fn()

    if redis is not None and (should_cache is None or should_cache(result)):
        try:
            payload = encode(result) if encode else json.dumps(result, default=str)
            stored = await _store(redis, key, ttl, payload, generation, epoch)
            logger.debug(
                "Cache %s key=%s  ttl=%ds",
                "SET" if stored else "skipped as stale",
                opaque_ref(key),
                ttl,
            )
        except Exception as exc:
            logger.warning(
                "Redis SET failed (key=%s): %s", opaque_ref(key), type(exc).__name__
            )

    return result


async def invalidate_key(redis: Any | None, key: str) -> None:
    """Delete one known cache key. Call it only after committing the change.

    Never raises nor blocks for long: if Redis is unavailable or does not answer
    in time, the entry simply lives until its TTL expires.
    """
    _bump_local_epoch(key)
    if redis is None:
        return
    try:
        if _supports_scripts(redis):
            deletion = redis.eval(
                INVALIDATE_SCRIPT,
                2,
                key,
                _generation_key(key),
                uuid.uuid4().hex,
                GENERATION_TTL,
            )
        else:
            deletion = redis.delete(key)
        await asyncio.wait_for(deletion, timeout=INVALIDATE_TIMEOUT)
        logger.debug("Cache invalidated key=%s", opaque_ref(key))
    except Exception as exc:
        # Type only: connection errors can include the Redis URL or credentials.
        logger.warning(
            "Redis DEL failed (key=%s): %s", opaque_ref(key), type(exc).__name__
        )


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
