import uuid
from collections.abc import AsyncGenerator
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import AsyncSessionLocal

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


# "function" commits before the response is sent, not after: a client that refetches
# as soon as it gets the answer must see its own change, and a failed commit must
# not be reported as a success. It also returns the connection to the pool earlier.
DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """For background tasks, which outlive the session of their request."""
    return AsyncSessionLocal


SessionFactoryDep = Annotated[
    async_sessionmaker[AsyncSession], Depends(get_session_factory)
]


async def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    db: DbSession,
):  # type: ignore[no-untyped-def]  # return type is User but avoids circular import
    from app.auth.models import User
    from app.auth.service import decode_access_token

    payload = decode_access_token(token)
    user_id = payload.get("sub")
    if user_id is None:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    result = await db.execute(select(User).where(User.id == uuid.UUID(user_id)))
    user = result.scalar_one_or_none()
    if user is None:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )
    return user


CurrentUser = Annotated[Any, Depends(get_current_user)]


async def get_redis(request: Request) -> Any | None:
    """Return the shared Redis client stored on app.state, or None if unavailable."""
    return getattr(request.app.state, "redis", None)


RedisClient = Annotated[Any | None, Depends(get_redis)]
