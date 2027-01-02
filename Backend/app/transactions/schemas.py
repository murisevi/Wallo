from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.categories.models import Category
from app.categories.schemas import CategoryResponse, CorrectionScope
from app.core.validation import STORABLE
from app.refunds.schemas import RefundResponse
from app.transfers.schemas import TransferResponse

CountsAs = Literal["expense", "income", "unassigned_refund"]
COUNTS_AS_VALUES: frozenset[str] = frozenset({"expense", "income", "unassigned_refund"})


class TransactionSearchRequest(BaseModel):
    """T3.2 / T3.9: Validated body for POST /transactions/search (no text in URL)."""

    page: int = Field(default=1, ge=1, le=100_000)
    page_size: int = Field(default=20, ge=1, le=100)
    account_id: uuid.UUID | None = None
    search: Annotated[str, Field(max_length=200), STORABLE] | None = None
    date_from: date | None = None
    date_to: date | None = None
    category_id: str | None = None
    counts_as: CountsAs | None = None
    merchant_of: uuid.UUID | None = None

    @field_validator("counts_as", mode="before")
    @classmethod
    def validate_counts_as(cls, v: object) -> object:
        if v is None or v == "":
            return None
        if not isinstance(v, str) or v not in COUNTS_AS_VALUES:
            raise ValueError(
                "counts_as debe ser 'expense', 'income' o 'unassigned_refund'."
            )
        return v

    @field_validator("category_id")
    @classmethod
    def validate_category_id(cls, v: str | None) -> str | None:
        if v is None or v == "" or v in ("uncategorized", "transfers"):
            return v or None
        try:
            uuid.UUID(v)
        except ValueError as exc:
            raise ValueError(
                "category_id debe ser un UUID válido, 'uncategorized' o 'transfers'."
            ) from exc
        return v

    @model_validator(mode="after")
    def validate_date_range(self) -> TransactionSearchRequest:
        if (
            self.date_from is not None
            and self.date_to is not None
            and self.date_from > self.date_to
        ):
            raise ValueError("date_from no puede ser posterior a date_to.")
        return self


class TransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    entry_reference: str | None
    amount: Decimal
    currency: str
    # With the exchange rate of its day. None if there is no rate.
    amount_eur: Decimal | None = None
    date: date
    value_date: date | None
    description: str | None
    debtor_name: str | None
    creditor_name: str | None
    credit_debit_indicator: str
    bank_transaction_code: str | None
    merchant_category_code: str | None = None
    status: str
    category_text: str | None = None  # legacy string column (rarely populated)
    account_iban: str | None = None
    # Whether a correction can reach others of the same shop or person.
    has_merchant: bool = False
    correction_scope: CorrectionScope = "single_only"

    # Categorisation fields
    category_id: uuid.UUID | None = None
    category: CategoryResponse | None = None  # nested category object
    category_name: str | None = None  # convenience duplicate for frontend
    category_display_name: str | None = None  # what the user reads
    category_icon: str | None = None  # convenience duplicate for frontend
    categorization_method: str | None = None
    confidence_score: float | None = None  # 0.0 - 1.0
    is_manually_corrected: bool = False

    # Suggestion fields — do not affect reports/budgets until confirmed
    suggested_category_id: uuid.UUID | None = None
    suggested_category: CategoryResponse | None = None
    suggested_category_name: str | None = None
    suggested_category_display_name: str | None = None
    suggested_category_icon: str | None = None
    suggested_categorization_method: str | None = None
    suggested_confidence_score: float | None = None

    # If it is active, the movement counts neither as spent nor as earned.
    transfer: TransferResponse | None = None
    # The bank did not carry it out, so it does not count either.
    is_cancelled: bool = False
    refund: RefundResponse | None = None

    # Linked recurring series (loaded in 1 batch query when present).
    recurring_charge_id: uuid.UUID | None = None
    recurring_display_name: str | None = None
    # A suggested series is only a guess until the user confirms it.
    recurring_status: str | None = None

    def set_categories(
        self, category: Category | None, suggested: Category | None
    ) -> None:
        """Fill in the details of both, which are in another table."""
        if category is not None:
            self.category = CategoryResponse.model_validate(category)
            self.category_name = category.name
            self.category_display_name = category.display_name
            self.category_icon = category.icon
        if suggested is not None:
            self.suggested_category = CategoryResponse.model_validate(suggested)
            self.suggested_category_name = suggested.name
            self.suggested_category_display_name = suggested.display_name
            self.suggested_category_icon = suggested.icon


class TransactionCategoryUpdate(BaseModel):
    """Payload for PATCH /transactions/{id} — update category only."""

    category_id: uuid.UUID | None


class TransactionListResponse(BaseModel):
    transactions: list[TransactionResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
