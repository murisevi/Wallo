import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SyncError = Literal["session_expired", "rate_limited", "failed"]


class ASPSPResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    country: str
    logo: str | None = None
    auth_methods: list[dict[str, Any]] = []


class ConnectBankRequest(BaseModel):
    bank_name: str = Field(min_length=1)
    bank_country: str = Field(min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")
    redirect_url: str | None = None  # optional override (e.g. /settings/callback)


class ConnectBankResponse(BaseModel):
    url: str
    authorization_id: str


class CallbackRequest(BaseModel):
    code: str


class BankAccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    iban: str | None
    name: str | None
    account_type: str | None
    currency: str
    balance_amount: Decimal | None
    balance_type: str | None
    last_synced_at: datetime | None


class ConnectedAccountResponse(BankAccountResponse):
    """An account with what tells it apart from the others of the user."""

    bank_name: str
    # In the currency of the user. None without a balance or an exchange rate.
    converted_balance: Decimal | None


class BankConnectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    bank_name: str
    bank_country: str
    bank_logo: str | None
    status: str
    accounts_count: int = 0
    last_synced_at: datetime | None = None
    session_valid_until: datetime | None = None
    # Why the last sync could not bring everything, or None if it did.
    sync_error: SyncError | None = None
    created_at: datetime


class AutomaticSyncResponse(BaseModel):
    # False if the data was recent enough, or the banks accept no more requests today.
    updated: bool
