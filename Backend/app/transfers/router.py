"""Transfers API router — link movements by hand and undo it."""

import uuid

from fastapi import APIRouter, status

from app.core.cache import commit_and_invalidate_dashboard
from app.dependencies import CurrentUser, DbSession, RedisClient
from app.transfers import savings, service
from app.transfers.matching import Product
from app.transfers.schemas import (
    SavingsCorrection,
    TransferCreate,
    TransferHalf,
    TransferResponse,
)

router = APIRouter(prefix="/transfers", tags=["transfers"])


@router.post("", response_model=TransferResponse, status_code=status.HTTP_201_CREATED)
async def create_transfer(
    data: TransferCreate, current_user: CurrentUser, db: DbSession, redis: RedisClient
) -> TransferResponse:
    """Link two movements as a transfer, or mark only one.

    The amounts may be different: there are fees and exchange rates.
    """
    transfer = await service.link_transfer(
        db, current_user.id, data.transaction_id, data.other_id
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return transfer


@router.post("/{transfer_id}/reject", status_code=status.HTTP_204_NO_CONTENT)
async def reject_transfer(
    transfer_id: uuid.UUID, current_user: CurrentUser, db: DbSession, redis: RedisClient
) -> None:
    """Say that it is not a transfer. Wallo will not link its movements again."""
    await service.reject_transfer(db, current_user.id, transfer_id)
    await commit_and_invalidate_dashboard(db, redis, current_user.id)


@router.put("/savings/{account_id}/{product}", status_code=status.HTTP_204_NO_CONTENT)
async def correct_savings(
    account_id: uuid.UUID,
    product: Product,
    data: SavingsCorrection,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> None:
    """Set the balance of a savings product, which Wallo works out without interests."""
    await savings.correct_savings(
        db, current_user.id, account_id, product, data.balance
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)


@router.get("/candidates/{transaction_id}", response_model=list[TransferHalf])
async def list_candidates(
    transaction_id: uuid.UUID, current_user: CurrentUser, db: DbSession
) -> list[TransferHalf]:
    """Movements that may be the other half, with those of the same amount first."""
    return await service.find_candidates(db, current_user.id, transaction_id)
