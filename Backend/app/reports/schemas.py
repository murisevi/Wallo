"""Reports domain schemas — response models for financial reporting endpoints."""

from __future__ import annotations

import uuid
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel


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


class SankeyNode(BaseModel):
    id: str
    label: str


class SankeyLink(BaseModel):
    source: str
    target: str
    value: Decimal


class SankeyResponse(BaseModel):
    nodes: list[SankeyNode]
    links: list[SankeyLink]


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
    # Among what was spent and earned, how many the bank has not confirmed yet.
    pending_count: int


class CashflowItem(BaseModel):
    label: str
    amount: Decimal


class CashflowExpense(CashflowItem):
    # None for the movements without a category. Two can have the same name.
    category_id: uuid.UUID | None
    color: str


class CashflowResponse(BaseModel):
    """Income by payer and expenses by category, each with the largest first."""

    income: list[CashflowItem]
    expenses: list[CashflowExpense]
