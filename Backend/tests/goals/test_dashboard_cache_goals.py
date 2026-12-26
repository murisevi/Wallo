"""The cached dashboard must not outlive a completed goal mutation.

Reuses the banking cache fixtures: the real ``get_db`` over a file-based SQLite
database, so that commit ordering is observable, and a simulated Redis.
"""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event

from app.core import cache
from app.dependencies import get_redis
from app.goals.models import SavingsGoal
from app.goals.service import get_active_goal_and_reserved
from app.main import app
from tests.banking import test_dashboard_cache as shared
from tests.banking.test_dashboard_cache import BankUser, FakeRedis, Sessions

sessions = shared.sessions
redis = shared.redis
bank = shared.bank
user = shared.user
api = shared.api

# What the dashboard shows about goals: (active goal, total reserved).
GoalView = tuple[str | None, Decimal]
INITIAL: GoalView = ("Viaje", Decimal("40.00"))


async def _add_goal(sessions: Sessions, owner: BankUser) -> uuid.UUID:
    goal = SavingsGoal(
        id=uuid.uuid4(),
        user_id=owner.id,
        name="Viaje",
        target_amount=Decimal("500.00"),
        current_amount=INITIAL[1],
    )
    async with sessions() as db:
        db.add(goal)
        await db.commit()
    return goal.id


@pytest.fixture
async def goal_id(sessions: Sessions, user: BankUser) -> uuid.UUID:
    return await _add_goal(sessions, user)


async def _dashboard(api: AsyncClient, owner: BankUser) -> GoalView:
    resp = await api.get("/api/v1/dashboard/", headers=owner.headers)
    assert resp.status_code == 200
    data = resp.json()
    goal = data["active_goal"]
    return goal and goal["name"], Decimal(data["reserved_for_goals"])


async def _committed(sessions: Sessions, owner: BankUser) -> GoalView:
    """Same view, read from the database through an independent connection."""
    async with sessions() as db:
        goal, reserved = await get_active_goal_and_reserved(db, owner.id)
    return goal and goal.name, reserved


async def _run(
    api: AsyncClient, owner: BankUser, goal_id: uuid.UUID, operation: str
) -> Response:
    url, headers = "/api/v1/goals/", owner.headers
    if operation == "create":
        body = {"name": "Coche", "target_amount": "900", "priority": 5}
        return await api.post(url, json=body, headers=headers)
    url += str(goal_id)
    if operation == "update":
        return await api.patch(url, json={"status": "cancelled"}, headers=headers)
    if operation == "contribute":
        url += "/contributions"
        return await api.post(url, json={"amount": "30"}, headers=headers)
    return await api.delete(url, headers=headers)


OPERATIONS = pytest.mark.parametrize(
    ("operation", "status_code", "expected"),
    [
        ("create", 201, ("Coche", Decimal(40))),
        ("update", 200, (None, Decimal(0))),
        ("contribute", 200, ("Viaje", Decimal(70))),
        ("delete", 204, (None, Decimal(0))),
    ],
)


@OPERATIONS
async def test_dashboard_is_fresh_as_soon_as_the_response_arrives(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    goal_id: uuid.UUID,
    operation: str,
    status_code: int,
    expected: GoalView,
) -> None:
    other = await shared._create_bank_user(sessions)
    await _add_goal(sessions, other)
    assert await _dashboard(api, user) == INITIAL
    assert await _dashboard(api, other) == INITIAL
    other_entry = redis.store[other.cache_key]
    at_delete: list[GoalView] = []
    refetched: list[GoalView] = []

    async def read_committed() -> None:
        at_delete.append(await _committed(sessions, user))

    async def app_with_eager_client(scope: Any, receive: Any, send: Any) -> None:
        async def send_then_refetch(message: Any) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                refetched.append(await _dashboard(api, user))

        await app(scope, receive, send_then_refetch)

    redis.on_delete = read_committed
    transport = ASGITransport(app=app_with_eager_client)
    async with AsyncClient(transport=transport, base_url="http://test") as eager:
        resp = await _run(eager, user, goal_id, operation)

    assert resp.status_code == status_code
    assert refetched == [expected]
    assert at_delete == [expected]  # Committed before the key was deleted.
    assert await _dashboard(api, user) == expected
    assert redis.deleted == [user.cache_key]
    assert redis.store[other.cache_key] == other_entry


@OPERATIONS
async def test_failed_commit_rolls_back_and_keeps_the_cache(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    goal_id: uuid.UUID,
    operation: str,
    status_code: int,
    expected: GoalView,
) -> None:
    await _dashboard(api, user)

    def fail(_: Any) -> None:
        raise RuntimeError("commit failed")

    event.listen(shared.IsolatedSession, "before_commit", fail)
    try:
        resp = await _run(api, user, goal_id, operation)
    finally:
        event.remove(shared.IsolatedSession, "before_commit", fail)

    assert resp.status_code == 500
    assert await _committed(sessions, user) == INITIAL
    assert redis.deleted == []
    assert user.cache_key in redis.store


async def test_rejected_mutations_keep_every_cache(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    goal_id: uuid.UUID,
) -> None:
    other = await shared._create_bank_user(sessions)
    for operation in ("update", "contribute", "delete"):
        resp = await _run(api, other, goal_id, operation)
        assert resp.status_code == 404
    too_much = await api.post(
        f"/api/v1/goals/{goal_id}/contributions",
        json={"amount": "1000"},
        headers=user.headers,
    )

    assert 400 <= too_much.status_code < 500
    assert await _committed(sessions, user) == INITIAL
    assert redis.deleted == []


@OPERATIONS
@pytest.mark.parametrize("failure", ["disabled", "error", "hang"])
async def test_redis_failure_does_not_affect_the_mutation(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    goal_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    operation: str,
    status_code: int,
    expected: GoalView,
) -> None:
    async def fail() -> None:
        if failure == "error":
            raise ConnectionError("redis is down")
        await asyncio.Event().wait()

    redis.on_delete = fail
    monkeypatch.setattr(cache, "INVALIDATE_TIMEOUT", 0.05)
    if failure == "disabled":
        monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: None)

    resp = await asyncio.wait_for(_run(api, user, goal_id, operation), timeout=5)

    assert resp.status_code == status_code
    assert await _committed(sessions, user) == expected
