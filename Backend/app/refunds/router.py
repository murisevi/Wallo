"""Refunds API router — say that something is not a refund, or take it back."""

import uuid

from fastapi import APIRouter, status

from app.core.cache import commit_and_invalidate_dashboard
from app.dependencies import CurrentUser, DbSession, RedisClient
from app.refunds import service
from app.refunds.schemas import RefundUpdate

router = APIRouter(prefix="/refunds", tags=["refunds"])


@router.patch("/{transaction_id}", status_code=status.HTTP_204_NO_CONTENT)
async def update_refund(
    transaction_id: uuid.UUID,
    data: RefundUpdate,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> None:
    """Reject a refund, or restore it. Doing it twice changes nothing.

    It takes the movement that comes in and not the link, which may be made again at
    any moment by a sync.
    """
    change = service.reject_refund if data.rejected else service.restore_refund
    await change(db, current_user.id, transaction_id)
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
