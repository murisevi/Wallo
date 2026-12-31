import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

SyncError = Literal["session_expired", "rate_limited", "failed"]
BankOperation = Literal["connect", "renew"]
ExternalClosureStatus = Literal[
    "closed", "pending", "failed", "expired", "skipped_shared", "not_applicable"
]


class ASPSPResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    country: str
    logo: str | None = None
    auth_methods: list[dict[str, Any]] = []


class ConnectBankRequest(BaseModel):
    bank_name: str = Field(min_length=1, max_length=200)
    bank_country: str = Field(min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")
    redirect_url: str | None = Field(default=None, max_length=500)
    operation: BankOperation = "connect"
    # Which connection is renewed. Only for a renewal, and then it is required.
    source_connection_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _renewals_have_a_source(self) -> Self:
        if (self.operation == "renew") != (self.source_connection_id is not None):
            raise ValueError("source_connection_id is for renewals, which require it")
        return self


class ConnectBankResponse(BaseModel):
    url: str
    authorization_id: str
    state: str


class CallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=512)
    state: str = Field(min_length=16, max_length=256)


class DisconnectBankRequest(BaseModel):
    delete_history: bool = False


class DisconnectBankResponse(BaseModel):
    connection_id: uuid.UUID
    local_disconnected: bool
    external_closure_status: ExternalClosureStatus
    history_preserved: bool
    history_deletion_available: bool = False
    bank_consent_notice: str


class BankSessionClosureResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID | None
    status: Literal["pending", "closed", "failed", "expired"]
    attempts: int
    max_attempts: int
    next_retry_at: datetime | None
    expires_at: datetime
    last_error_code: str | None
    created_at: datetime
    updated_at: datetime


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
    # The newest balance of its accounts, whatever happened to the movements.
    last_synced_at: datetime | None = None
    # The last time that everything was downloaded and stored.
    last_success_at: datetime | None = None
    # Whether the server is downloading data of this user right now.
    is_syncing: bool = False
    session_valid_until: datetime | None = None
    # Why the last sync could not bring everything, or None if it did.
    sync_error: SyncError | None = None
    created_at: datetime


class AutomaticSyncResponse(BaseModel):
    # False if the data was recent enough, or the banks accept no more requests today.
    updated: bool
