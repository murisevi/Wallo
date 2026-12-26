from collections.abc import AsyncGenerator, Iterator
from functools import cache
from pathlib import Path
from typing import Any

import bcrypt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.dependencies import get_db
from app.main import app

# Use an in-memory SQLite for tests (async via aiosqlite).
# For full integration tests, point at a real PostgreSQL test database.
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

# These tests exercise real authentication, so they keep the production bcrypt cost.
AUTH_TESTS_DIR = Path(__file__).resolve().parent / "auth"

engine_test = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = async_sessionmaker(
    bind=engine_test,
    class_=AsyncSession,
    expire_on_commit=False,
)


@cache
def _schema_script() -> str:
    """Return the DDL of every model, generated once per test run."""
    template = create_engine("sqlite://")
    with template.begin() as conn:
        Base.metadata.create_all(conn)
        statements = conn.scalars(
            text("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY rowid")
        ).all()
    template.dispose()
    return ";\n".join(statements) + ";"


@event.listens_for(engine_test.sync_engine, "connect")
def _create_schema(dbapi_connection: Any, _record: Any) -> None:
    """Create the tables on connect, so tests without database access pay nothing."""
    script = _schema_script()
    dbapi_connection.run_async(lambda conn: conn.executescript(script))


@pytest.fixture(autouse=True)
async def setup_db() -> AsyncGenerator[None, None]:
    """Give each test its own empty database.

    The in-memory database lives as long as its single connection. Dropping that
    connection discards all data, and keeps its asyncio lock from leaking into the
    next test, which runs on a different event loop.
    """
    yield
    await engine_test.dispose()


@pytest.fixture(autouse=True)
def fast_password_hashing(request: pytest.FixtureRequest) -> Iterator[None]:
    """Use bcrypt's minimum cost where a user is only a means to get a token."""
    original_gensalt = bcrypt.gensalt

    def _fast_gensalt(rounds: int = 4, prefix: bytes = b"2b") -> bytes:
        del rounds
        return original_gensalt(rounds=4, prefix=prefix)

    with pytest.MonkeyPatch.context() as patch:
        if AUTH_TESTS_DIR not in request.path.resolve().parents:
            patch.setattr(bcrypt, "gensalt", _fast_gensalt)
        yield


async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


app.dependency_overrides[get_db] = _override_get_db


@pytest.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
