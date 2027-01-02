"""Transactions API router — paginated list, private POST search, category PATCH."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from app.core.cache import commit_and_invalidate_dashboard
from app.dependencies import CurrentUser, DbSession, RedisClient
from app.transactions.schemas import (
    COUNTS_AS_VALUES,
    CountsAs,
    TransactionCategoryUpdate,
    TransactionListResponse,
    TransactionResponse,
    TransactionSearchRequest,
)
from app.transactions.service import get_transactions, update_transaction_category

router = APIRouter(prefix="/transactions", tags=["transactions"])


def _validate_category_filter(category_id: str | None) -> str | None:
    if category_id is None or category_id == "":
        return None
    if category_id in ("uncategorized", "transfers"):
        return category_id
    try:
        uuid.UUID(category_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "El filtro category_id debe ser un UUID válido, "
                "'uncategorized' o 'transfers'."
            ),
        ) from exc
    return category_id


def _validate_counts_as(counts_as: str | None) -> CountsAs | None:
    if counts_as is None or counts_as == "":
        return None
    if counts_as not in COUNTS_AS_VALUES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "El filtro counts_as debe ser 'expense', 'income' "
                "o 'unassigned_refund'."
            ),
        )
    return counts_as  # type: ignore[return-value]


def _validate_date_range(date_from: date | None, date_to: date | None) -> None:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="date_from no puede ser posterior a date_to.",
        )


@router.get("/", response_model=TransactionListResponse)
async def list_transactions(
    current_user: CurrentUser,
    db: DbSession,
    page: Annotated[
        int, Query(ge=1, le=100_000, description="Page number (1-based)")
    ] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="Results per page")] = 20,
    account_id: Annotated[
        uuid.UUID | None,
        Query(description="Filter by a specific bank account"),
    ] = None,
    search: Annotated[
        str | None,
        Query(
            description=(
                "Deprecated in URL query string for privacy (T3.2); "
                "use POST /transactions/search."
            )
        ),
    ] = None,
    date_from: Annotated[
        date | None, Query(description="Earliest booking date (inclusive)")
    ] = None,
    date_to: Annotated[
        date | None, Query(description="Latest booking date (inclusive)")
    ] = None,
    category_id: Annotated[
        str | None,
        Query(
            description=(
                "Filter by category UUID. "
                "Use the special value 'uncategorized' to return only transactions "
                "without a category, or 'transfers' for those between accounts of "
                "the user, which are in no category."
            )
        ),
    ] = None,
    counts_as: Annotated[
        str | None,
        Query(
            description=(
                "Keep only movements that count that way in reports and budgets: "
                "'expense' (expenses and their refunds), 'income', or "
                "'unassigned_refund'."
            )
        ),
    ] = None,
    merchant_of: Annotated[
        uuid.UUID | None,
        Query(description="Only the movements of the same shop as this one"),
    ] = None,
) -> TransactionListResponse:
    """List transactions for the authenticated user without private text in URL."""
    if search is not None and search.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Usa POST /api/v1/transactions/search para búsquedas de texto "
                "sin incluir términos privados en la URL."
            ),
        )
    _validate_date_range(date_from, date_to)
    validated_category = _validate_category_filter(category_id)
    validated_counts_as = _validate_counts_as(counts_as)
    return await get_transactions(
        db=db,
        user_id=current_user.id,
        page=page,
        page_size=page_size,
        account_id=account_id,
        search=None,
        date_from=date_from,
        date_to=date_to,
        category_id=validated_category,
        counts_as=validated_counts_as,
        merchant_of=merchant_of,
    )


@router.post("/search", response_model=TransactionListResponse)
async def search_transactions(
    body: TransactionSearchRequest,
    current_user: CurrentUser,
    db: DbSession,
) -> TransactionListResponse:
    """T3.2: Search and filter transactions with private text in JSON body only."""
    return await get_transactions(
        db=db,
        user_id=current_user.id,
        page=body.page,
        page_size=body.page_size,
        account_id=body.account_id,
        search=body.search.strip() if body.search else None,
        date_from=body.date_from,
        date_to=body.date_to,
        category_id=body.category_id,
        counts_as=body.counts_as,
        merchant_of=body.merchant_of,
    )


@router.patch("/{transaction_id}", response_model=TransactionResponse)
async def patch_transaction_category(
    transaction_id: uuid.UUID,
    body: TransactionCategoryUpdate,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> TransactionResponse:
    """Update the category of a single transaction.

    Pass ``category_id: null`` to clear the current category.
    """
    txn = await update_transaction_category(
        db=db,
        user_id=current_user.id,
        transaction_id=transaction_id,
        data=body,
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return txn
