"""Transfers domain schemas."""

import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from app.transfers.matching import Product


class TransferCreate(BaseModel):
    """Two movements or, if the other account is not in Wallo, only one."""

    transaction_id: uuid.UUID
    other_id: uuid.UUID | None = None


class TransferHalf(BaseModel):
    """What tells a movement apart from the others of the user."""

    transaction_id: uuid.UUID
    bank_name: str
    currency: str
    amount: Decimal
    date: date
    description: str | None


class TransferResponse(BaseModel):
    id: uuid.UUID
    status: str  # active | rejected
    reason: str
    # One of them may be missing.
    outflow: TransferHalf | None
    inflow: TransferHalf | None
    product: Product | None  # Where the money is, if the missing half is in savings


class SavingsCorrection(BaseModel):
    """The balance that Revolut shows today."""

    balance: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
