import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status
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
    request: Request,
    token: Annotated[str, Depends(oauth2_scheme)],
    db: DbSession,
):  # type: ignore[no-untyped-def]  # return type is User but avoids circular import
    from app.auth.models import User, UserSession
    from app.auth.service import decode_access_token

    payload = decode_access_token(token)
    raw_user_id = payload.get("sub")
    jti = payload.get("jti")
    if not isinstance(raw_user_id, str) or not isinstance(jti, str) or not jti:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        parsed_user_id = uuid.UUID(raw_user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    # T3.6: Single indexed join query verifying BOTH active session and user
    # with zero writes on read requests.
    now = datetime.now(timezone.utc)
    result = await db.execute(
        select(User)
        .join(UserSession, UserSession.user_id == User.id)
        .where(
            UserSession.jti == jti,
            UserSession.user_id == parsed_user_id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked session",
            headers={"WWW-Authenticate": "Bearer"},
        )
    request.state.session_jti = jti
    return user


CurrentUser = Annotated[Any, Depends(get_current_user)]


def get_current_session_jti(request: Request) -> str:
    jti = getattr(request.state, "session_jti", None)
    if not isinstance(jti, str) or not jti:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return jti


CurrentSessionJti = Annotated[str, Depends(get_current_session_jti)]


async def get_redis(request: Request) -> Any | None:
    """Return the shared Redis client stored on app.state, or None if unavailable."""
    return getattr(request.app.state, "redis", None)


RedisClient = Annotated[Any | None, Depends(get_redis)]
