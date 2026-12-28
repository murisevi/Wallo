"""The cache must never keep an answer that was computed before a change.

The tests with scripts also run in a real Redis when WALLO_TEST_REDIS_URL is set.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

import pytest

from app.core import cache
from app.core.cache import cached_response, invalidate_key
from tests.servers import real_redis

TTL = 120

Hook = Callable[[], Awaitable[None]]


class MemoryRedis:
    """Does the same as each script. Nothing can run in the middle of one."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    async def get(self, key: str) -> Any:
        return self.store.get(key)

    async def eval(self, script: str, numkeys: int, *args: Any) -> Any:
        keys, argv = args[:numkeys], args[numkeys:]
        if script == cache.OPEN_GENERATION_SCRIPT:
            return self.store.setdefault(keys[0], argv[0])
        if script == cache.STORE_SCRIPT:
            if self.store.get(keys[1]) != argv[0]:
                return 0
            self.store[keys[0]] = argv[2]
            return 1
        assert script == cache.INVALIDATE_SCRIPT
        deleted = self.store.pop(keys[0], None) is not None
        self.store[keys[1]] = argv[0]
        return int(deleted)


class ObservedRedis:
    """Lets a test act just before a script, or make it fail."""

    def __init__(self, server: Any) -> None:
        self.server = server
        self.before: dict[str, Hook] = {}
        self.broken: set[str] = set()

    async def get(self, key: str) -> Any:
        return await self.server.get(key)

    async def eval(self, script: str, numkeys: int, *args: Any) -> Any:
        if hook := self.before.pop(script, None):
            await hook()
        if script in self.broken:
            raise ConnectionError("redis://:not-for-logs@redis:6379 is down")
        return await self.server.eval(script, numkeys, *args)


class PlainRedis:
    """Like the doubles of other tests, without scripts."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.before_write: Hook | None = None

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def setex(self, key: str, _ttl: int, value: str) -> None:
        if self.before_write is not None:
            await self.before_write()
        self.store[key] = value

    async def delete(self, *keys: str) -> int:
        return sum(self.store.pop(key, None) is not None for key in keys)


@pytest.fixture
def key() -> str:
    return f"wallo-test:{uuid.uuid4().hex}"


@pytest.fixture(params=["memory", "server"])
async def redis(
    request: pytest.FixtureRequest, key: str
) -> AsyncGenerator[ObservedRedis, None]:
    if request.param == "memory":
        yield ObservedRedis(MemoryRedis())
        return
    async with real_redis() as server:
        yield ObservedRedis(server)
        await server.delete(key, f"{key}:gen")


async def _change_elsewhere(redis: ObservedRedis, key: str) -> None:
    """Invalidate from another process: this one only sees what is in Redis."""
    await redis.server.eval(
        cache.INVALIDATE_SCRIPT, 2, key, f"{key}:gen", uuid.uuid4().hex, 60
    )


async def _answer(
    redis: Any, key: str, value: str, during: Hook | None = None
) -> dict[str, str]:
    async def fetch() -> dict[str, str]:
        if during is not None:
            await during()
        return {"value": value}

    return await cached_response(redis, key, TTL, fetch)


async def test_answers_are_kept_until_they_are_invalidated(
    redis: ObservedRedis, key: str
) -> None:
    assert await _answer(redis, key, "first") == {"value": "first"}
    assert await _answer(redis, key, "second") == {"value": "first"}

    await invalidate_key(redis, key)

    assert await _answer(redis, key, "second") == {"value": "second"}
    assert await _answer(redis, key, "third") == {"value": "second"}


async def test_change_between_the_last_check_and_the_write(
    redis: ObservedRedis, key: str
) -> None:
    async def change() -> None:
        await _change_elsewhere(redis, key)

    redis.before[cache.STORE_SCRIPT] = change

    assert await _answer(redis, key, "old") == {"value": "old"}

    assert await redis.get(key) is None
    assert await _answer(redis, key, "new") == {"value": "new"}
    assert await _answer(redis, key, "newer") == {"value": "new"}


@pytest.mark.parametrize("elsewhere", [True, False])
async def test_change_while_the_answer_is_computed(
    redis: ObservedRedis, key: str, elsewhere: bool
) -> None:
    async def change() -> None:
        if elsewhere:
            await _change_elsewhere(redis, key)
        else:
            await invalidate_key(redis, key)

    assert await _answer(redis, key, "old", during=change) == {"value": "old"}

    assert await redis.get(key) is None


async def test_a_slow_answer_does_not_replace_a_newer_one(
    redis: ObservedRedis, key: str
) -> None:
    async def change_and_answer() -> None:
        await _change_elsewhere(redis, key)
        await _answer(redis, key, "new")

    await _answer(redis, key, "old", during=change_and_answer)

    assert await _answer(redis, key, "unused") == {"value": "new"}


async def test_nothing_is_stored_without_a_generation(
    redis: ObservedRedis, key: str, caplog: pytest.LogCaptureFixture
) -> None:
    redis.broken.add(cache.OPEN_GENERATION_SCRIPT)

    assert await _answer(redis, key, "answer") == {"value": "answer"}

    assert await redis.get(key) is None
    assert "ConnectionError" in caplog.text
    assert "not-for-logs" not in caplog.text
    assert key not in caplog.text


async def test_change_that_redis_could_not_confirm(
    redis: ObservedRedis, key: str
) -> None:
    async def change() -> None:
        await invalidate_key(redis, key)

    redis.broken.add(cache.INVALIDATE_SCRIPT)
    await _answer(redis, key, "old", during=change)

    assert await redis.get(key) is None


async def test_entries_expire_before_their_generation(key: str) -> None:
    async with real_redis() as server:
        await _answer(server, key, "answer")
        assert 0 < await server.ttl(key) <= TTL
        assert TTL < await server.ttl(f"{key}:gen") <= cache.GENERATION_TTL
        await server.delete(key, f"{key}:gen")


async def test_change_during_the_write_without_scripts(key: str) -> None:
    redis = PlainRedis()

    async def change() -> None:
        await invalidate_key(redis, key)

    redis.before_write = change
    assert await _answer(redis, key, "old") == {"value": "old"}
    assert redis.store == {}

    redis.before_write = None
    await _answer(redis, key, "new")
    assert await _answer(redis, key, "unused") == {"value": "new"}


async def test_forgetting_old_changes_does_not_hide_them(
    key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache, "_MAX_EPOCH_KEYS", 2)
    monkeypatch.setattr(cache, "_invalidation_epochs", {})
    redis = PlainRedis()

    async def change_many() -> None:
        for changed in (key, "another", "and another"):
            await invalidate_key(redis, changed)
        assert key not in cache._invalidation_epochs

    await _answer(redis, key, "old", during=change_many)

    assert redis.store == {}
