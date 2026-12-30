"""Categories API router — categories, corrections and suggestions."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, status

from app.categories import service
from app.categories.schemas import (
    AcceptSuggestionsRequest,
    AcceptSuggestionsResponse,
    CategoryCorrectionRequest,
    CategoryCorrectionResponse,
    CategoryCreate,
    CategoryResponse,
    UnconfirmedMerchant,
)
from app.categories.unconfirmed import list_unconfirmed
from app.core.cache import commit_and_invalidate_dashboard
from app.dependencies import CurrentUser, DbSession, RedisClient

router = APIRouter(prefix="/categories", tags=["categories"])


@router.get("/", response_model=list[CategoryResponse])
async def list_categories(
    current_user: CurrentUser,
    db: DbSession,
) -> list[CategoryResponse]:
    """List all system categories plus the authenticated user's custom categories."""
    return await service.get_user_categories(db=db, user_id=current_user.id)


@router.post("/", response_model=CategoryResponse, status_code=status.HTTP_201_CREATED)
async def create_category(
    data: CategoryCreate,
    current_user: CurrentUser,
    db: DbSession,
) -> CategoryResponse:
    """Create a custom category owned by the authenticated user."""
    category = await service.create_custom_category(
        db=db,
        user_id=current_user.id,
        name=data.name,
        icon=data.icon,
        color=data.color,
        category_type=data.type,
    )
    return CategoryResponse.model_validate(category)


@router.patch(
    "/transactions/{transaction_id}/category",
    response_model=CategoryCorrectionResponse,
)
async def correct_transaction_category(
    transaction_id: uuid.UUID,
    data: CategoryCorrectionRequest,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> CategoryCorrectionResponse:
    """Correct the category for a transaction.

    The others of its merchant follow, also in the next syncs, if one movement is
    enough to tell or if the user asks for it.
    """
    try:
        transaction, also_updated = await service.correct_category(
            db=db,
            user_id=current_user.id,
            transaction_id=transaction_id,
            new_category_id=data.category_id,
            apply_to_similar=data.apply_to_similar,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    response = CategoryCorrectionResponse(
        transaction_id=transaction.id,
        old_category_id=None,  # correct_category does not return the old value
        new_category_id=transaction.category_id,  # type: ignore[arg-type]
        confidence_score=transaction.confidence_score or 1.0,
        also_updated=also_updated,
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return response


@router.get("/unconfirmed", response_model=list[UnconfirmedMerchant])
async def list_unconfirmed_merchants(
    current_user: CurrentUser,
    db: DbSession,
) -> list[UnconfirmedMerchant]:
    """Shops whose category only the user can tell, the most repeated first."""
    return await list_unconfirmed(db, current_user.id)


@router.post("/suggestions/accept", response_model=AcceptSuggestionsResponse)
async def accept_category_suggestions(
    data: AcceptSuggestionsRequest,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> AcceptSuggestionsResponse:
    """Accept the suggestions that the user saw, as if each were a correction.

    One that is no longer the same is skipped, because the user has not seen it.
    """
    summary = await service.accept_suggestions(
        db=db,
        user_id=current_user.id,
        seen={each.transaction_id: each.category_id for each in data.suggestions},
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return AcceptSuggestionsResponse(**summary)
