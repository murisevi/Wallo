"""Refunds domain schemas."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from app.categories.schemas import CategoryResponse


class RefundUpdate(BaseModel):
    """Whether the user says that it is not a refund."""

    rejected: bool


class RefundHalf(BaseModel):
    """The charge of a refund, or the money that came back from a charge."""

    transaction_id: uuid.UUID
    amount: Decimal
    currency: str
    date: date


class RefundResponse(BaseModel):
    """What a movement has to do with a refund. It says the same as the figures."""

    # returned: neither the charge nor its money counts | refund: taken off the expenses
    # of a category | rejected: an income, because the user said so
    kind: Literal["returned", "refund", "rejected"]
    # The movement that comes in, which is the one to reject or restore.
    refund_id: uuid.UUID
    # Not if it is a refund only because it is in the category of an expense.
    can_reject: bool
    # Where it is taken off. None if its charge has no category, or is unknown.
    category: CategoryResponse | None
    is_unassigned: bool
    # Matched as a bank bonus (e.g. renting cashback): reduces spending, not a refund.
    is_bonus: bool = False
    other: RefundHalf | None
