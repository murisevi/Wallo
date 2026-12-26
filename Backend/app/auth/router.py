from fastapi import APIRouter, status

from app.auth.schemas import (
    RegisterResponse,
    TokenResponse,
    UserCreate,
    UserLogin,
    UserProfileResponse,
    UserProfileUpdate,
    UserResponse,
)
from app.auth.service import (
    authenticate_user,
    create_access_token,
    register_user,
    update_user_profile,
)
from app.core.cache import commit_and_invalidate_dashboard
from app.dependencies import CurrentUser, DbSession, RedisClient

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(user_data: UserCreate, db: DbSession) -> RegisterResponse:
    """Create a new user account. Returns its profile and a JWT access token."""
    user = await register_user(db, user_data)
    return RegisterResponse(
        **UserResponse.model_validate(user).model_dump(),
        access_token=create_access_token({"sub": str(user.id)}),
    )


@router.post("/login", response_model=TokenResponse)
async def login(credentials: UserLogin, db: DbSession) -> TokenResponse:
    """Authenticate with email and password. Returns a JWT access token and the user."""
    return await authenticate_user(db, credentials.email, credentials.password)


@router.get("/me", response_model=UserResponse)
async def me(current_user: CurrentUser) -> UserResponse:
    """Return the profile of the currently authenticated user."""
    return UserResponse.model_validate(current_user)


@router.get("/profile", response_model=UserProfileResponse)
async def get_profile(current_user: CurrentUser) -> UserProfileResponse:
    """Return the full profile of the authenticated user."""
    return UserProfileResponse.model_validate(current_user)


@router.patch("/profile", response_model=UserProfileResponse)
async def patch_profile(
    body: UserProfileUpdate,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> UserProfileResponse:
    """Update name, email, or currency for the authenticated user."""
    profile = await update_user_profile(db, current_user, body)
    if body.currency is not None:
        await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return profile
