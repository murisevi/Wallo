"""Databases where each session sees only what the others have committed."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from tests.banking.support import Sessions
from tests.servers import isolated_postgres


@pytest.fixture
async def postgres() -> AsyncIterator[Sessions]:
    """For what SQLite cannot show: it has neither row locks nor several writers."""
    async with isolated_postgres() as sessions:
        yield sessions


@pytest.fixture(params=["sqlite", "postgres"])
async def committed(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[Sessions]:
    """Sessions with a connection of their own, as in production."""
    if request.param == "postgres":
        async with isolated_postgres() as sessions:
            yield sessions
        return
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'wallo.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    await engine.dispose()
