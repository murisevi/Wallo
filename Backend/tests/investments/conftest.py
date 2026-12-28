"""API client for the investment tests. IBKR is always simulated."""

import uuid
from collections.abc import AsyncGenerator, Iterator
from datetime import date, datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient

from app.auth.service import create_user_session
from app.config import settings
from app.dependencies import get_session_factory
from app.investments import portfolio, service, sync
from app.investments.demo import DemoFlexClient
from app.investments.router import get_flex_client
from app.main import app
from tests.conftest import TestSessionLocal
from tests.investments.factories import TEST_KEY, TEST_TOKEN, add_user

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)  # Saturday


class ScriptedFlex(DemoFlexClient):
    """The demo account, with errors on request and a record of what was asked."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.requested: list[tuple[str, str]] = []

    async def request_statement(
        self,
        token: str,
        query_id: str,
        from_date: date,
        to_date: date,
        *,
        attempts: int = 3,
    ) -> str:
        self.requested.append((token, query_id))
        if self.error is not None:
            raise self.error
        return await super().request_statement(
            token, query_id, from_date, to_date, attempts=attempts
        )


async def auth_headers(user_id: uuid.UUID) -> dict[str, str]:
    async with TestSessionLocal() as db:
        token, _ = await create_user_session(db, user_id)
        await db.commit()
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def flex(monkeypatch: pytest.MonkeyPatch) -> Iterator[ScriptedFlex]:
    monkeypatch.setattr(settings, "investments_encryption_key", TEST_KEY)
    monkeypatch.setattr(settings, "ibkr_backfill_max_years", 5)
    monkeypatch.setattr(settings, "ibkr_flex_environment", "sandbox")
    monkeypatch.setattr(sync, "_now", lambda: NOW)
    monkeypatch.setattr(service, "_now", lambda: NOW)
    monkeypatch.setattr(portfolio, "_now", lambda: NOW)
    client = ScriptedFlex()
    app.dependency_overrides[get_flex_client] = lambda: client
    app.dependency_overrides[get_session_factory] = lambda: TestSessionLocal
    yield client
    del app.dependency_overrides[get_flex_client]
    del app.dependency_overrides[get_session_factory]


@pytest.fixture
async def user_client(flex: ScriptedFlex) -> AsyncGenerator[AsyncClient, None]:
    """A logged-in user who has not connected a broker."""
    async with TestSessionLocal() as db:
        user = await add_user(db)
        await db.commit()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test/api/v1/investments",
        headers=await auth_headers(user.id),
    ) as client:
        yield client


@pytest.fixture
async def investor(user_client: AsyncClient) -> AsyncClient:
    """A logged-in user with the demo account connected and synced."""
    # The background sync has finished when the test client returns.
    response = await user_client.post(
        "/connection", json={"token": TEST_TOKEN, "query_id": "42"}
    )
    assert response.status_code == 201, response.text
    return user_client
