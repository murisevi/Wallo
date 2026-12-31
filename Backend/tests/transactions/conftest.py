"""Databases where each session sees only what the others have committed."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from tests.servers import isolated_postgres
from tests.transactions.support import World, make_world


@pytest.fixture(params=["sqlite", "postgres"])
async def world(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[World]:
    if request.param == "postgres":
        async with isolated_postgres() as sessions:
            yield await make_world(sessions)
        return
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'wallo.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    # Without autoflush, as in production.
    yield await make_world(
        async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    )
    await engine.dispose()


@pytest.fixture
async def shared_world() -> AsyncIterator[World]:
    """On PostgreSQL: SQLite has neither row locks nor several writers."""
    async with isolated_postgres() as sessions:
        yield await make_world(sessions)
