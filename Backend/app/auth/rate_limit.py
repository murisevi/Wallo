"""T3.6 — Configurable rate limiting with Redis and bounded in-memory fallback."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
from collections import OrderedDict
from typing import Any

from fastapi import HTTPException, status

from app.config import settings
from app.core.cache import CACHE_TIMEOUT

logger = logging.getLogger(__name__)

MAX_MEMORY_BUCKETS = 4096

# KEYS: counter. ARGV: window in seconds. Returns the attempts and the seconds left.
# Counting and setting the deadline cannot be separated: a counter without one would
# block the account forever. One left like that, or by a longer window, is repaired.
COUNT_ATTEMPT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 or ttl > tonumber(ARGV[1]) then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
  ttl = tonumber(ARGV[1])
end
return {count, ttl}
"""

# key -> (count, window_expires_monotonic)
_memory_buckets: OrderedDict[str, tuple[int, float]] = OrderedDict()


def reset_memory_rate_limits() -> None:
    """Clear in-memory buckets (used in tests)."""
    _memory_buckets.clear()


def _bucket_key(action: str, scope: str, identifier: str) -> str:
    digest = hashlib.sha256(
        f"{action}:{scope}:{identifier.strip().casefold()}".encode()
    ).hexdigest()[:24]
    return f"rl:{action}:{scope}:{digest}"


def _check_memory(key: str, max_attempts: int, window_seconds: int) -> tuple[bool, int]:
    now = time.monotonic()
    # Prune oldest expired buckets if approaching cap
    if len(_memory_buckets) >= MAX_MEMORY_BUCKETS:
        expired = [k for k, (_c, exp) in _memory_buckets.items() if exp <= now]
        for k in expired:
            _memory_buckets.pop(k, None)
        while len(_memory_buckets) >= MAX_MEMORY_BUCKETS:
            _memory_buckets.popitem(last=False)

    entry = _memory_buckets.get(key)
    if entry is None or entry[1] <= now:
        _memory_buckets[key] = (1, now + window_seconds)
        _memory_buckets.move_to_end(key)
        return True, 0

    count, expires_at = entry
    new_count = count + 1
    _memory_buckets[key] = (new_count, expires_at)
    _memory_buckets.move_to_end(key)
    if new_count > max_attempts:
        retry_after = max(1, math.ceil(expires_at - now))
        return False, retry_after
    return True, 0


async def _check_redis(
    redis: Any, key: str, max_attempts: int, window_seconds: int
) -> tuple[bool, int]:
    count, ttl = await asyncio.wait_for(
        redis.eval(COUNT_ATTEMPT_SCRIPT, 1, key, window_seconds),
        timeout=CACHE_TIMEOUT,
    )
    if int(count) > max_attempts:
        return False, max(1, int(ttl))
    return True, 0


async def enforce_rate_limit(
    redis: Any | None,
    *,
    action: str,
    client_ip: str | None = None,
    account_id: str | None = None,
    max_attempts: int | None = None,
    window_seconds: int | None = None,
) -> None:
    """Enforce per-origin and per-account rate limits; degrades safely without Redis."""
    if not settings.auth_rate_limit_enabled:
        return

    limit = max_attempts or settings.auth_rate_limit_max_attempts
    window = window_seconds or settings.auth_rate_limit_window_seconds
    checks: list[str] = []
    if client_ip:
        checks.append(_bucket_key(action, "ip", client_ip))
    if account_id:
        checks.append(_bucket_key(action, "acct", account_id))

    for key in checks:
        allowed = True
        retry_after = 0
        if redis is not None:
            try:
                allowed, retry_after = await _check_redis(redis, key, limit, window)
            except Exception as exc:
                logger.warning(
                    "Rate limit Redis fallback (%s): %s", action, type(exc).__name__
                )
                allowed, retry_after = _check_memory(key, limit, window)
        else:
            allowed, retry_after = _check_memory(key, limit, window)

        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Demasiados intentos. Espera unos minutos e inténtalo de nuevo.",
                headers={"Retry-After": str(retry_after)},
            )
