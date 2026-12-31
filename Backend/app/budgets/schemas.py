"""Budget domain Pydantic schemas."""

from __future__ import annotations

import uuid
from decimal import Decimal

from pydantic import BaseModel, Field

from app.core.validation import PositiveMoney


class BudgetCreate(BaseModel):
    category_id: uuid.UUID
    amount_limit: PositiveMoney
    month: int = Field(ge=1, le=12)
    year: int = Field(ge=2000, le=2100)


class BudgetUpdate(BaseModel):
    amount_limit: PositiveMoney


class BudgetResponse(BaseModel):
    id: uuid.UUID
    category_id: uuid.UUID
    category_name: str
    category_display_name: str
    category_icon: str
    category_color: str
    amount_limit: Decimal
    amount_spent: Decimal
    percentage: float
    month: int
    year: int

    model_config = {"from_attributes": True}


class BudgetSummaryResponse(BaseModel):
    month: int
    year: int
    total_limit: Decimal
    total_spent: Decimal
    total_available: Decimal
    percentage: float
    status: str  # "DENTRO DEL LÍMITE" | "CERCA DEL LÍMITE" | "SUPERADO"
    budgets: list[BudgetResponse]
    comparison_message: str
    # Without an exchange rate, so what was spent in them is missing.
    unconverted_currencies: list[str]
    # Among what was spent, how many the bank has not confirmed yet.
    pending_count: int


class CopySourceResponse(BaseModel):
    month: int
    year: int
    # Only of the budgets that would be copied.
    budget_count: int
    total_limit: Decimal
    # Those of the same month that cannot have a new one.
    omitted_categories: list[str]
