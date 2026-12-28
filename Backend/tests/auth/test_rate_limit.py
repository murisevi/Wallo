"""T3.6 — Attempts are counted in Redis and, without it, in memory."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import AsyncClient

from app.auth import rate_limit
from app.auth.rate_limit import COUNT_ATTEMPT_SCRIPT, enforce_rate_limit
from app.config import settings
from app.dependencies import get_redis
from app.main import app
from tests.servers import real_redis

LIMIT = 3
WINDOW = 60


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class FakeRedis:
    """Counts like the script, with a clock that the test moves."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.down = False
        # Attempts and deadline, which may be missing
        self.counters: dict[str, tuple[int, float | None]] = {}

    async def eval(self, script: str, numkeys: int, key: str, window: int) -> list[int]:
        if self.down:
            raise ConnectionError("redis://:not-for-logs@redis:6379 is down")
        assert (script, numkeys) == (COUNT_ATTEMPT_SCRIPT, 1)
        count, deadline = self.counters.get(key, (0, None))
        if deadline is not None and deadline <= self.clock.now:
            count, deadline = 0, None
        if deadline is None or deadline > self.clock.now + window:
            deadline = self.clock.now + window
        self.counters[key] = (count + 1, deadline)
        return [count + 1, int(deadline - self.clock.now)]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(rate_limit, "time", clock)
    monkeypatch.setattr(settings, "auth_rate_limit_enabled", True)
    monkeypatch.setattr(settings, "auth_rate_limit_max_attempts", LIMIT)
    monkeypatch.setattr(settings, "auth_rate_limit_window_seconds", WINDOW)
    return clock


async def _blocked_for(redis: Any, account: str = "someone") -> int | None:
    """Try once. Returns the seconds to wait if it is rejected."""
    try:
        await enforce_rate_limit(redis, action="login", account_id=account)
    except HTTPException as error:
        assert error.status_code == 429
        assert error.headers is not None
        return int(error.headers["Retry-After"])
    return None


@pytest.mark.parametrize("mode", ["memory", "redis", "failing redis"])
async def test_login_works_again_when_the_window_ends(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, clock: Clock, mode: str
) -> None:
    redis = FakeRedis(clock)
    redis.down = mode == "failing redis"
    monkeypatch.setitem(
        app.dependency_overrides,
        get_redis,
        lambda: None if mode == "memory" else redis,
    )

    async def log_in() -> int:
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@example.com", "password": "WrongPassword123456"},
        )
        return response.status_code

    assert [await log_in() for _ in range(LIMIT + 1)] == [401] * LIMIT + [429]
    clock.now += WINDOW - 1
    assert await log_in() == 429
    # Being rejected does not extend the wait.
    clock.now += 1
    assert await log_in() == 401


async def test_another_account_is_not_affected(clock: Clock) -> None:
    redis = FakeRedis(clock)
    for _ in range(LIMIT):
        assert await _blocked_for(redis) is None

    assert await _blocked_for(redis) == WINDOW
    assert await _blocked_for(redis, "someone else") is None


async def test_counts_in_redis_again_after_an_outage(
    clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    redis = FakeRedis(clock)
    assert await _blocked_for(redis) is None

    redis.down = True
    for _ in range(LIMIT):
        assert await _blocked_for(redis) is None
    assert await _blocked_for(redis) == WINDOW
    assert "ConnectionError" in caplog.text
    assert "not-for-logs" not in caplog.text

    redis.down = False
    # Redis still has the attempt from before.
    assert await _blocked_for(redis) is None
    assert await _blocked_for(redis) is None
    assert await _blocked_for(redis) == WINDOW


async def test_script_repairs_the_deadline_in_a_real_redis() -> None:
    key = f"wallo-test:{uuid.uuid4().hex}"
    async with real_redis() as redis:
        # A counter that lost its deadline would block the account forever.
        await redis.set(key, 7)
        assert await redis.eval(COUNT_ATTEMPT_SCRIPT, 1, key, 30) == [8, 30]
        assert 0 < await redis.ttl(key) <= 30

        # The next attempt neither extends it nor starts the count again.
        await redis.expire(key, 10)
        count, ttl = await redis.eval(COUNT_ATTEMPT_SCRIPT, 1, key, 30)
        assert count == 9
        assert 0 < ttl <= 10

        # Left by a configuration with a longer window.
        await redis.expire(key, 5000)
        assert await redis.eval(COUNT_ATTEMPT_SCRIPT, 1, key, 30) == [10, 30]
        await redis.delete(key)
