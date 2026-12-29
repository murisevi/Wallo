"""Real servers, for what SQLite and the doubles cannot show. Without them, it skips."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.schema import CreateSchema, DropSchema

from app.database import Base


@asynccontextmanager
async def empty_postgres() -> AsyncIterator[AsyncEngine]:
    """An engine on a new schema without tables, which is dropped at the end."""
    url = os.environ.get("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a PostgreSQL test DB")
    schema = f"wallo_test_{uuid.uuid4().hex}"
    server = create_async_engine(url)
    try:
        async with server.begin() as connection:
            await connection.execute(CreateSchema(schema))
        engine = create_async_engine(
            url, connect_args={"server_settings": {"search_path": schema}}
        )
        try:
            yield engine
        finally:
            await engine.dispose()
            async with server.begin() as connection:
                await connection.execute(DropSchema(schema, cascade=True))
    finally:
        await server.dispose()


@asynccontextmanager
async def isolated_postgres() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions on a new schema with every table, which is dropped at the end.

    The test can assume that there are no users, without deleting those of anyone else:
    the search path does not include any other schema.
    """
    async with empty_postgres() as engine:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


@asynccontextmanager
async def real_redis() -> AsyncIterator[Any]:
    """Use keys of your own and delete them: the server may have others."""
    url = os.environ.get("WALLO_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_REDIS_URL to a disposable Redis")
    import redis.asyncio as aioredis

    connection = aioredis.from_url(url, decode_responses=True)
    try:
        yield connection
    finally:
        await connection.aclose()
