import secrets
import sys
import time
import uuid
from collections.abc import AsyncGenerator, Iterator
from datetime import date, datetime, timedelta, timezone
from functools import cache
from pathlib import Path
from typing import Any

import bcrypt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.models import UserSession
from app.auth.rate_limit import reset_memory_rate_limits
from app.auth.service import create_access_token, decode_access_token
from app.config import settings
from app.database import Base
from app.dependencies import get_db
from app.main import app

# Ephemeral strong signing secret generated per test run (never hardcoded).
if settings.session_secret_status()["status"] != "ok":
    settings.jwt_secret_key = secrets.token_urlsafe(48)

# Every test runs with the policy of production, whatever the environment says. The
# exceptions are the files below, which only want a user to get a token.
settings.allow_registration = False
settings.enforce_password_policy = True

# What many files keep in TODAY when they are imported.
STARTED_ON = date.today()
# More than what a test takes, in seconds.
BEFORE_MIDNIGHT = 5

TESTS_DIR = Path(__file__).resolve().parent
# They also register passwords that the policy rejects.
SHORT_PASSWORD_FILES = frozenset(
    {
        "auth/test_auth.py",
        "banking/test_banking_service.py",
        "dashboard/test_dashboard.py",
        "transactions/test_transactions.py",
    }
)
OPEN_REGISTRATION_FILES = SHORT_PASSWORD_FILES | {
    "banking/test_security_t34_t35.py",
    "test_logging_t32.py",
    "test_validation_and_csv_t39.py",
}
# It signs a token without a session, which the application rejects, and it cannot be
# edited: the categories are out of the scope of the security work.
SESSIONLESS_TOKEN_FILES = frozenset({"categories/test_batches.py"})

# Use an in-memory SQLite for tests (async via aiosqlite).
# For full integration tests, point at a real PostgreSQL test database.
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

# These tests exercise real authentication, so they keep the production bcrypt cost.
AUTH_TESTS_DIR = TESTS_DIR / "auth"

# Claims of the tokens signed by SESSIONLESS_TOKEN_FILES, still without a session.
_PENDING_TEST_SESSIONS: list[dict[str, Any]] = []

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
    """Give each test its own empty database and clean rate-limit state.

    The in-memory database lives as long as its single connection. Dropping that
    connection discards all data, and keeps its asyncio lock from leaking into the
    next test, which runs on a different event loop.
    """
    _PENDING_TEST_SESSIONS.clear()
    reset_memory_rate_limits()
    yield
    _PENDING_TEST_SESSIONS.clear()
    reset_memory_rate_limits()
    await engine_test.dispose()


@pytest.fixture(autouse=True)
def current_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """Move TODAY and YESTERDAY if midnight has passed since the suite started.

    In every file, because some use the helpers of others. The dates that were fixed by
    hand stay as they are. If midnight is about to come, wait for it: otherwise it
    could come in the middle of the test.
    """
    now, day = datetime.now(), timedelta(days=1)
    left = datetime.combine(now.date() + day, datetime.min.time()) - now
    if left.total_seconds() < BEFORE_MIDNIGHT:
        time.sleep(left.total_seconds() + 0.1)
    today = date.today()
    if today == STARTED_ON:
        return
    moved = {"TODAY": (STARTED_ON, today), "YESTERDAY": (STARTED_ON - day, today - day)}
    for module_name, module in list(sys.modules.items()):
        if module_name.startswith("tests."):
            for name, (old, new) in moved.items():
                if getattr(module, name, None) == old:
                    monkeypatch.setattr(module, name, new)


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


@pytest.fixture
def open_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    """For the tests that create their users with POST /auth/register."""
    monkeypatch.setattr(settings, "allow_registration", True)


@pytest.fixture(autouse=True)
def legacy_accounts(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relax the policy only for the files that need it, listed above."""
    file = request.path.resolve().relative_to(TESTS_DIR).as_posix()
    if file in OPEN_REGISTRATION_FILES:
        request.getfixturevalue("open_registration")
    if file in SHORT_PASSWORD_FILES:
        monkeypatch.setattr(settings, "enforce_password_policy", False)
    if file in SESSIONLESS_TOKEN_FILES:

        def create_token(data: dict[str, Any]) -> str:
            token = create_access_token(data)
            _PENDING_TEST_SESSIONS.append(decode_access_token(token))
            return token

        monkeypatch.setattr(request.module, "create_access_token", create_token)


async def _store_pending_test_sessions(session: AsyncSession) -> None:
    if not _PENDING_TEST_SESSIONS:
        return
    session.add_all(
        UserSession(
            user_id=uuid.UUID(claims["sub"]),
            jti=claims["jti"],
            expires_at=datetime.fromtimestamp(claims["exp"], tz=timezone.utc),
            label="test",
        )
        for claims in _PENDING_TEST_SESSIONS
    )
    _PENDING_TEST_SESSIONS.clear()
    await session.commit()


async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        await _store_pending_test_sessions(session)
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
