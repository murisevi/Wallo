"""Pydantic v2 schemas for recurring payments & income API."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.validation import STORABLE, Money, PositiveMoney

DirectionLiteral = Literal["DBIT", "CRDT"]
SourceLiteral = Literal["auto", "manual"]
AmountTypeLiteral = Literal["fixed", "fx_variable", "variable"]
PeriodicityLiteral = Literal[
    "WEEKLY",
    "BIWEEKLY",
    "SEMI_MONTHLY",
    "MONTHLY",
    "BIMONTHLY",
    "QUARTERLY",
    "SEMIANNUAL",
    "ANNUAL",
]
AnchorTypeLiteral = Literal[
    "FIXED_DOW",
    "FIXED_DOM",
    "END_OF_MONTH",
    "LAST_BUSINESS_DAY",
    "SEMI_MONTHLY",
    "FIXED_MONTH_DAY",
]
WeekendModeLiteral = Literal["none", "before", "after", "in_month"]
StatusLiteral = Literal[
    "suggested",
    "active",
    "overdue",
    "paused",
    "ended",
    "rejected",
    "suspended",
]


class RecurringChargeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    display_name: str
    merchant_key: str
    direction: str = "DBIT"
    source: str = "auto"
    amount: Decimal
    amount_min: Decimal | None = None
    amount_max: Decimal | None = None
    amount_type: str = "fixed"
    currency: str
    converted_amount: Decimal | None = None
    monthly_equivalent: Decimal | None = None
    periodicity: str
    anchor_type: str = "FIXED_DOM"
    anchor_value: int = 1
    weekend_mode: str = "none"
    status: str
    end_reason: str | None = None
    user_confirmed: bool
    confidence: float = 0.5
    occurrence_count: int
    first_seen_date: date | None = None
    last_seen_date: date
    next_predicted_date: date
    previous_amount: Decimal | None = None
    price_changed_at: date | None = None
    paused_at: date | None = None
    ended_at: date | None = None
    is_user_modified: bool = False
    match_merchant_pattern: str | None = None
    match_amount_min: Decimal | None = None
    match_amount_max: Decimal | None = None
    is_installment: bool
    installment_total: int | None
    installment_paid: int | None
    installment_start_date: date | None = None
    contract_end_date: date | None = None
    category_id: uuid.UUID | None = None
    category_name: str | None = None
    category_display_name: str | None = None
    category_icon: str | None = None
    account_id: uuid.UUID | None = None
    notes: str | None = None
    signals: list[str] | None = None


class RecurringOccurrenceResponse(BaseModel):
    id: uuid.UUID
    transaction_id: uuid.UUID
    date: date
    amount: Decimal
    currency: str
    converted_amount: Decimal | None = None
    description: str | None = None
    bank_name: str
    account_iban: str | None = None
    match_method: str
    expected_date: date | None = None
    expected_amount: Decimal | None = None


class RecurringPaymentResponse(BaseModel):
    """A movement of a series, as the calendar shows it."""

    charge_id: uuid.UUID
    transaction_id: uuid.UUID
    date: date
    amount: Decimal
    currency: str
    converted_amount: Decimal | None = None


class RecurringDetailResponse(RecurringChargeResponse):
    occurrences: list[RecurringOccurrenceResponse] = []


class RecurringSummaryResponse(BaseModel):
    monthly_expenses: Decimal = Decimal("0.00")
    monthly_income: Decimal = Decimal("0.00")
    monthly_net: Decimal = Decimal("0.00")
    annual_expenses: Decimal = Decimal("0.00")
    annual_income: Decimal = Decimal("0.00")
    remaining_this_month_expenses: Decimal = Decimal("0.00")
    remaining_this_month_income: Decimal = Decimal("0.00")
    currency: str = "EUR"
    unconverted_currencies: list[str] = []
    active_count: int = 0
    suggested_count: int = 0
    overdue_count: int = 0


class RecurringListResponse(BaseModel):
    items: list[RecurringChargeResponse]
    summary: RecurringSummaryResponse


class UpcomingRecurringResponse(BaseModel):
    items: list[RecurringChargeResponse]
    suggested_count: int = 0
    remaining_this_month_expenses: Decimal = Decimal("0.00")
    remaining_this_month_income: Decimal = Decimal("0.00")
    currency: str = "EUR"
    unconverted_currencies: list[str] = []


class RecurringCreateRequest(BaseModel):
    display_name: Annotated[str, Field(min_length=1, max_length=200), STORABLE]
    amount: PositiveMoney
    currency: str = Field(default="EUR", pattern=r"^[A-Z]{3}$")
    direction: DirectionLiteral = "DBIT"
    periodicity: PeriodicityLiteral = "MONTHLY"
    next_predicted_date: date
    anchor_type: AnchorTypeLiteral | None = None
    anchor_value: int | None = Field(default=None, ge=0, le=1231)
    weekend_mode: WeekendModeLiteral = "none"
    amount_min: Money | None = None
    amount_max: Money | None = None
    amount_type: AmountTypeLiteral = "fixed"
    category_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    is_installment: bool = False
    installment_total: int | None = Field(default=None, ge=1, le=600)
    installment_start_date: date | None = None
    contract_end_date: date | None = None
    notes: Annotated[str, Field(max_length=2000), STORABLE] | None = None
    match_merchant_pattern: Annotated[str, Field(max_length=160), STORABLE] | None = (
        None
    )
    match_amount_min: Money | None = None
    match_amount_max: Money | None = None
    seed_transaction_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def validate_ranges(self) -> RecurringCreateRequest:
        if (
            self.amount_min is not None
            and self.amount_max is not None
            and self.amount_min > self.amount_max
        ):
            raise ValueError("amount_min no puede ser mayor que amount_max.")
        if (
            self.match_amount_min is not None
            and self.match_amount_max is not None
            and self.match_amount_min > self.match_amount_max
        ):
            raise ValueError(
                "match_amount_min no puede ser mayor que match_amount_max."
            )
        if self.is_installment and self.installment_total is None:
            raise ValueError("Indica el número total de plazos.")
        return self


# Columns that always have a value: they can be left out, but not emptied.
_REQUIRED_FIELDS = (
    "display_name",
    "amount",
    "amount_type",
    "currency",
    "direction",
    "periodicity",
    "next_predicted_date",
    "anchor_type",
    "anchor_value",
    "weekend_mode",
    "is_installment",
)


class RecurringUpdateRequest(BaseModel):
    display_name: (
        Annotated[str, Field(min_length=1, max_length=200), STORABLE] | None
    ) = None
    amount: PositiveMoney | None = None
    amount_min: Money | None = None
    amount_max: Money | None = None
    amount_type: AmountTypeLiteral | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    direction: DirectionLiteral | None = None
    periodicity: PeriodicityLiteral | None = None
    next_predicted_date: date | None = None
    anchor_type: AnchorTypeLiteral | None = None
    anchor_value: int | None = Field(default=None, ge=0, le=1231)
    weekend_mode: WeekendModeLiteral | None = None
    category_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    is_installment: bool | None = None
    installment_total: int | None = Field(default=None, ge=1, le=600)
    installment_start_date: date | None = None
    contract_end_date: date | None = None
    notes: Annotated[str, Field(max_length=2000), STORABLE] | None = None
    match_merchant_pattern: Annotated[str, Field(max_length=160), STORABLE] | None = (
        None
    )
    match_amount_min: Money | None = None
    match_amount_max: Money | None = None

    @model_validator(mode="after")
    def validate_ranges(self) -> RecurringUpdateRequest:
        for name in _REQUIRED_FIELDS:
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} no puede quedar vacío.")
        if (
            self.amount_min is not None
            and self.amount_max is not None
            and self.amount_min > self.amount_max
        ):
            raise ValueError("amount_min no puede ser mayor que amount_max.")
        if (
            self.match_amount_min is not None
            and self.match_amount_max is not None
            and self.match_amount_min > self.match_amount_max
        ):
            raise ValueError(
                "match_amount_min no puede ser mayor que match_amount_max."
            )
        return self


class SetInstallmentRequest(BaseModel):
    installment_total: int = Field(ge=1, le=600)
    installment_start_date: date | None = None


class RecurringMergeRequest(BaseModel):
    source_id: uuid.UUID
    target_id: uuid.UUID

    @model_validator(mode="after")
    def validate_distinct(self) -> RecurringMergeRequest:
        if self.source_id == self.target_id:
            raise ValueError("No se puede fusionar una serie consigo misma.")
        return self


class LinkTransactionRequest(BaseModel):
    transaction_id: uuid.UUID


class ColdStartHintResponse(BaseModel):
    txn_id: uuid.UUID
    date: date
    merchant_key: str
    display_name: str
    direction: DirectionLiteral
    amount: Decimal
    currency: str
    reason: str
    account_id: uuid.UUID
    bank_name: str
