"""Reports domain schemas — response models for financial reporting endpoints."""

from __future__ import annotations

import uuid
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field


class PeriodEnum(str, Enum):
    month = "month"
    quarter = "quarter"
    year = "year"
    week = "week"


class CategorySpending(BaseModel):
    # None for the movements without a category. Two can have the same name.
    category_id: uuid.UUID | None
    name: str
    display_name: str
    amount: Decimal
    percentage: float
    color: str


class SpendingByCategoryResponse(BaseModel):
    # What is in the categories, minus the refunds without one. What was given back is
    # already taken off, so a category and the total may be negative.
    total_spending: Decimal
    categories: list[CategorySpending]
    # What was given back without knowing which charge it is of.
    unassigned_refunds: Decimal


class TimeDataPoint(BaseModel):
    label: str
    income: Decimal
    expenses: Decimal


class IncomeVsExpensesResponse(BaseModel):
    data_points: list[TimeDataPoint]


class BalanceEvolutionPoint(BaseModel):
    date: str
    label: str
    balance: Decimal
    change_percent: float


class BalanceEvolutionResponse(BaseModel):
    period: str
    data_points: list[BalanceEvolutionPoint]
    start_balance: Decimal
    end_balance: Decimal
    total_change: Decimal
    total_change_percent: float


class IncomeByCategoryResponse(BaseModel):
    period: str
    total_income: Decimal
    categories: list[CategorySpending]


class TransfersLeftOut(BaseModel):
    """Transfers between accounts of the user with a half in the period."""

    count: int
    amount: Decimal  # Each transfer once, in euros


class ReportsOverviewResponse(BaseModel):
    """The reports of one period that share the same aggregation."""

    spending: SpendingByCategoryResponse
    income: IncomeByCategoryResponse
    income_vs_expenses: IncomeVsExpensesResponse
    balance: BalanceEvolutionResponse
    transfers: TransfersLeftOut
    # Without an exchange rate, so their amounts are missing from the reports.
    unconverted_currencies: list[str]
    # How many movements in the period were left out per currency without a rate.
    unconverted_counts: dict[str, int] = Field(default_factory=dict)
    # Among what was spent and earned, how many the bank has not confirmed yet.
    pending_count: int


class CashflowCategory(BaseModel):
    # None for the movements without a category. Two can have the same name.
    category_id: uuid.UUID | None
    label: str
    amount: Decimal
    color: str


class CashflowResponse(BaseModel):
    """Income and expenses by category, plus investments and cash left in accounts.

    All amounts are in euros. ``expenses`` keeps negative categories when refunds
    exceed spending; ``unassigned_refunds`` is money given back of an unknown
    charge (>= 0). ``invested`` is outflows minus inflows of investment categories.
    ``left_in_accounts`` = total_income - net_spending - invested (negative means
    drawing from savings).
    """

    income: list[CashflowCategory]
    expenses: list[CashflowCategory]
    unassigned_refunds: Decimal = Decimal("0")
    invested: Decimal = Decimal("0")
    left_in_accounts: Decimal = Decimal("0")
