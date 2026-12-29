"""Recurring charges API router — full management, lifecycle, occurrences, merge."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Query, status

from app.core.cache import commit_and_invalidate_dashboard
from app.dependencies import CurrentUser, DbSession, RedisClient
from app.recurring_charges import service as svc
from app.recurring_charges.schemas import (
    ColdStartHintResponse,
    LinkTransactionRequest,
    RecurringChargeResponse,
    RecurringCreateRequest,
    RecurringDetailResponse,
    RecurringListResponse,
    RecurringMergeRequest,
    RecurringPaymentResponse,
    RecurringUpdateRequest,
    SetInstallmentRequest,
    UpcomingRecurringResponse,
)

router = APIRouter(prefix="/recurring-charges", tags=["recurring-charges"])

_VALID_STATUSES = frozenset(
    {"suggested", "active", "overdue", "paused", "ended", "rejected", "suspended"}
)


@router.get("/", response_model=RecurringListResponse)
async def list_recurring_charges(
    current_user: CurrentUser,
    db: DbSession,
    status_filter: str | None = Query(default=None, alias="status"),
    direction: Literal["DBIT", "CRDT"] | None = Query(default=None),
    include_ended: bool = Query(default=False),
) -> RecurringListResponse:
    """List recurring series with FX-converted amounts and aggregated summary."""
    statuses: list[str] | None = None
    if status_filter:
        parsed = [s.strip() for s in status_filter.split(",") if s.strip()]
        invalid = [s for s in parsed if s not in _VALID_STATUSES]
        if invalid:
            from fastapi import HTTPException

            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Estado de recurrente no válido.",
            )
        statuses = parsed or None
    return await svc.list_recurring(
        db,
        current_user.id,
        current_user.currency,
        statuses=statuses,
        direction=direction,
        include_ended=include_ended,
    )


@router.get("/upcoming", response_model=UpcomingRecurringResponse)
async def get_upcoming_recurring(
    current_user: CurrentUser,
    db: DbSession,
    days: int = Query(default=35, ge=1, le=365),
) -> UpcomingRecurringResponse:
    """Upcoming active & overdue series within horizon plus suggested count."""
    return await svc.get_upcoming_feed(
        db,
        current_user.id,
        current_user.currency,
        days=days,
    )


@router.get("/payments", response_model=list[RecurringPaymentResponse])
async def list_recurring_payments(
    current_user: CurrentUser,
    db: DbSession,
    year: int = Query(ge=1970, le=9998),
    month: int = Query(ge=1, le=12),
) -> list[RecurringPaymentResponse]:
    """Movements linked to the series during a month, for the calendar."""
    return await svc.payments_of_month(
        db, current_user.id, year, month, current_user.currency
    )


@router.get("/cold-start-hints", response_model=list[ColdStartHintResponse])
async def list_cold_start_hints(
    current_user: CurrentUser,
    db: DbSession,
) -> list[ColdStartHintResponse]:
    """Return up to 5 optional 1-occurrence hard-signal cold-start hints."""
    return await svc.get_cold_start_hints(db, current_user.id, limit=5)


@router.post(
    "/cold-start-hints/{txn_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def dismiss_cold_start_hint(
    txn_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> None:
    """Ignore a 1-occurrence cold-start hint so it does not resurface."""
    if await svc.dismiss_cold_start_hint(db, current_user.id, txn_id):
        await commit_and_invalidate_dashboard(db, redis, current_user.id)


@router.post("/merge", response_model=RecurringDetailResponse)
async def merge_recurring_series(
    data: RecurringMergeRequest,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringDetailResponse:
    """Merge source recurring series into target, transferring all occurrences."""
    detail = await svc.merge_series(
        db,
        current_user.id,
        data.source_id,
        data.target_id,
        current_user.currency,
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return detail


@router.post(
    "/",
    response_model=RecurringDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_recurring_charge(
    data: RecurringCreateRequest,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringDetailResponse:
    """Create a manual recurring payment/income, optionally from a transaction."""
    detail = await svc.create_manual(db, current_user.id, data, current_user.currency)
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return detail


@router.get("/{charge_id}", response_model=RecurringDetailResponse)
async def get_recurring_charge(
    charge_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
) -> RecurringDetailResponse:
    """Get a single recurring series and its real linked transaction occurrences."""
    return await svc.get_detail(db, current_user.id, charge_id, current_user.currency)


@router.patch("/{charge_id}", response_model=RecurringChargeResponse)
async def update_recurring_charge(
    charge_id: uuid.UUID,
    data: RecurringUpdateRequest,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringChargeResponse:
    """Update a recurring series and mark it as user-modified."""
    charge = await svc.update_charge(
        db, current_user.id, charge_id, data, current_user.currency
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return charge


@router.patch("/{charge_id}/confirm", response_model=RecurringChargeResponse)
async def confirm_charge(
    charge_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringChargeResponse:
    """Manually confirm a suggested recurring series."""
    charge = await svc.confirm(db, current_user.id, charge_id, current_user.currency)
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return charge


@router.patch(
    "/{charge_id}/reject",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def reject_charge(
    charge_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> None:
    """Mark a series as not recurring (suppresses its fingerprint on future syncs)."""
    if await svc.dismiss(db, current_user.id, charge_id):
        await commit_and_invalidate_dashboard(db, redis, current_user.id)


@router.patch(
    "/{charge_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    deprecated=True,
)
async def dismiss_charge(
    charge_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> None:
    """Deprecated alias for PATCH /{charge_id}/reject."""
    if await svc.dismiss(db, current_user.id, charge_id):
        await commit_and_invalidate_dashboard(db, redis, current_user.id)


@router.patch("/{charge_id}/end", response_model=RecurringChargeResponse)
async def end_charge(
    charge_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringChargeResponse:
    """Mark a recurring series as ended/cancelled while keeping its history."""
    charge = await svc.end_series(db, current_user.id, charge_id, current_user.currency)
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return charge


@router.patch("/{charge_id}/pause", response_model=RecurringChargeResponse)
async def pause_charge(
    charge_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringChargeResponse:
    """Pause a recurring series until resumed or a new matching charge arrives."""
    charge = await svc.pause(db, current_user.id, charge_id, current_user.currency)
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return charge


@router.patch("/{charge_id}/resume", response_model=RecurringChargeResponse)
async def resume_charge(
    charge_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringChargeResponse:
    """Reactivate a paused, ended, or rejected recurring series."""
    charge = await svc.resume(db, current_user.id, charge_id, current_user.currency)
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return charge


@router.patch("/{charge_id}/installment", response_model=RecurringChargeResponse)
async def set_installment(
    charge_id: uuid.UUID,
    data: SetInstallmentRequest,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringChargeResponse:
    """Mark a recurring series as a fixed-term installment plan."""
    charge = await svc.set_installment(
        db,
        current_user.id,
        charge_id,
        data.installment_total,
        start_date=data.installment_start_date,
        user_currency=current_user.currency,
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return charge


@router.post("/{charge_id}/occurrences", response_model=RecurringDetailResponse)
async def link_occurrence(
    charge_id: uuid.UUID,
    data: LinkTransactionRequest,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> RecurringDetailResponse:
    """Manually link a transaction to a recurring series."""
    detail = await svc.link_transaction(
        db,
        current_user.id,
        charge_id,
        data.transaction_id,
        current_user.currency,
    )
    await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return detail


@router.delete(
    "/{charge_id}/occurrences/{txn_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def unlink_occurrence(
    charge_id: uuid.UUID,
    txn_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> None:
    """Unlink a transaction from a recurring series."""
    if await svc.unlink_transaction(db, current_user.id, charge_id, txn_id):
        await commit_and_invalidate_dashboard(db, redis, current_user.id)


@router.delete(
    "/{charge_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def delete_charge(
    charge_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> None:
    """Delete a manual series or reject an auto-detected one."""
    if await svc.delete(db, current_user.id, charge_id):
        await commit_and_invalidate_dashboard(db, redis, current_user.id)
