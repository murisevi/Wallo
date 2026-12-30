"""Budget domain service — CRUD + monthly summary with spending calculation."""

from __future__ import annotations

import calendar
import uuid
from collections.abc import Collection
from datetime import date, timedelta
from decimal import Decimal
from typing import NamedTuple

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.budgets.models import Budget
from app.budgets.schemas import (
    BudgetCreate,
    BudgetResponse,
    BudgetSummaryResponse,
    BudgetUpdate,
    CopySourceResponse,
)
from app.categories.models import Category, is_budgetable, is_special
from app.categories.schemas import CategoryResponse
from app.categories.service import get_user_categories
from app.exchange_rates.service import converted, currencies_without_rate
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

# Budgets are in euros. Movements in other currencies use the rate of their day.
_IN_EUROS = converted(Transaction.amount, Transaction.currency, Transaction.date)

# ---------------------------------------------------------------------------
# Category queries
# ---------------------------------------------------------------------------


async def get_categories(
    db: AsyncSession,
    user_id: uuid.UUID,
) -> list[CategoryResponse]:
    """Return system categories plus any custom categories created by the user."""
    return await get_user_categories(db, user_id)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _date_range_for_month(month: int, year: int) -> tuple[date, date]:
    """Return (first_day, last_day) for the given month/year."""
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


class _CategorySpending(NamedTuple):
    month: Decimal = Decimal("0")
    through_cutoff: Decimal = Decimal("0")


async def _amount_spent_by_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    category_ids: Collection[uuid.UUID],
    month: int,
    year: int,
    cutoff: date | None = None,
) -> dict[uuid.UUID, _CategorySpending]:
    """Sum DBIT transactions of the month for each given category, in one query.

    Transactions from disconnected bank connections and transfers between accounts of
    the user are excluded. Matches on the category_id of each movement. Categories
    without spending are missing from the result. Track the comparable part of the month
    separately so future debits never affect the pace comparison.
    """
    if not category_ids:
        return {}
    start, end = _date_range_for_month(month, year)

    amount = func.abs(_IN_EUROS, type_=Transaction.amount.type)
    stmt = (
        select(
            Transaction.category_id,
            func.sum(amount),
            func.sum(amount).filter(Transaction.date <= (cutoff or end)),
        )
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(
            Transaction.user_id == user_id,
            Transaction.credit_debit_indicator == "DBIT",
            Transaction.date >= start,
            Transaction.date <= end,
            BankConnection.status != "disconnected",
            ~is_transfer(),
            Transaction.category_id.in_(category_ids),
        )
        .group_by(Transaction.category_id)
    )
    rows = (await db.execute(stmt)).all()
    # "or": a zero total keeps the plain "0" the API has always returned.
    return {
        category_id: _CategorySpending(spent or Decimal("0"), pace or Decimal("0"))
        for category_id, spent, pace in rows
    }


async def _amount_spent_for_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    category_id: uuid.UUID,
    month: int,
    year: int,
) -> Decimal:
    """Spending of a single category. See ``_amount_spent_by_category``."""
    spent = await _amount_spent_by_category(db, user_id, [category_id], month, year)
    return spent.get(category_id, _CategorySpending()).month


async def _total_spent_for_period(
    db: AsyncSession,
    user_id: uuid.UUID,
    date_from: date,
    date_to: date,
    category_ids: Collection[uuid.UUID] | None = None,
) -> Decimal:
    """Sum the spending in the inclusive period, optionally by category.

    Investments and transfers between accounts of the user are not spending.
    """
    amount = func.abs(_IN_EUROS, type_=Transaction.amount.type)
    stmt = (
        select(func.sum(amount))
        .select_from(Transaction)
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.user_id == user_id,
            Transaction.credit_debit_indicator == "DBIT",
            Transaction.date >= date_from,
            Transaction.date <= date_to,
            BankConnection.status != "disconnected",
            ~is_transfer(),
            ~is_special(),
        )
    )
    if category_ids is not None:
        stmt = stmt.where(Transaction.category_id.in_(category_ids))
    result = await db.execute(stmt)
    return result.scalar_one() or Decimal("0")


def _build_comparison_message(
    today: date,
    total_spent: Decimal,
    last_spent: Decimal,
) -> str:
    """Compare equal periods, or project this month's spending if no baseline."""
    if last_spent == Decimal("0"):
        days_in_month = calendar.monthrange(today.year, today.month)[1]
        projected = total_spent / today.day * days_in_month
        return (
            f"A este ritmo proyectarás gastar {projected:,.2f} € este mes "
            f"({today.day}/{days_in_month} días transcurridos)."
        )

    if total_spent == last_spent:
        return "Has gastado lo mismo que en el mismo periodo del mes pasado."
    pct = int(abs(total_spent - last_spent) / last_spent * 100)
    if total_spent < last_spent:
        return f"Estás gastando un {pct}% menos que el mes pasado a estas alturas."
    return f"Cuidado, estás gastando un {pct}% más que el mes pasado a estas alturas."


def _budget_status(percentage: float) -> str:
    if percentage >= 100:
        return "SUPERADO"
    if percentage >= 80:
        return "CERCA DEL LÍMITE"
    return "DENTRO DEL LÍMITE"


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


async def get_monthly_summary(
    db: AsyncSession,
    user_id: uuid.UUID,
    month: int,
    year: int,
) -> BudgetSummaryResponse:
    """Return all budgets for a user in a given month with spending info."""
    stmt = (
        select(Budget, Category)
        .join(Category, Budget.category_id == Category.id)
        .where(
            Budget.user_id == user_id,
            Budget.month == month,
            Budget.year == year,
        )
        .order_by(Category.name)
    )
    rows = (await db.execute(stmt)).all()
    today = date.today()
    comparable_ids = {
        budget.category_id for budget, category in rows if not category.is_special
    }
    cutoff = None
    last_spent = Decimal("0")
    if (month, year) == (today.month, today.year) and comparable_ids:
        previous_end = today.replace(day=1) - timedelta(days=1)
        day = min(today.day, previous_end.day)
        last_spent = await _total_spent_for_period(
            db,
            user_id,
            previous_end.replace(day=1),
            previous_end.replace(day=day),
            comparable_ids,
        )
        # Without a baseline the projection uses all days through today.
        cutoff = today.replace(day=day) if last_spent else today

    spent_by_category = await _amount_spent_by_category(
        db, user_id, [budget.category_id for budget, _ in rows], month, year, cutoff
    )

    budget_responses: list[BudgetResponse] = []
    total_limit = Decimal("0")
    total_spent = Decimal("0")
    comparable_spent = Decimal("0")

    for budget, category in rows:
        spending = spent_by_category.get(budget.category_id, _CategorySpending())
        spent = spending.month
        if budget.category_id in comparable_ids:
            comparable_spent += spending.through_cutoff
        limit = Decimal(str(budget.amount_limit))
        pct = float((spent / limit) * 100) if limit > 0 else 0.0

        budget_responses.append(
            BudgetResponse(
                id=budget.id,
                category_id=budget.category_id,
                category_name=category.name,
                category_display_name=category.display_name,
                category_icon=category.icon,
                category_color=category.color,
                amount_limit=limit,
                amount_spent=spent,
                percentage=round(pct, 1),
                month=budget.month,
                year=budget.year,
            )
        )
        total_limit += limit
        total_spent += spent

    global_pct = float((total_spent / total_limit) * 100) if total_limit > 0 else 0.0
    global_status = _budget_status(global_pct)

    comparison = "Revisa tus gastos del mes seleccionado."
    if cutoff is not None:
        comparison = _build_comparison_message(today, comparable_spent, last_spent)

    return BudgetSummaryResponse(
        month=month,
        year=year,
        total_limit=total_limit,
        total_spent=total_spent,
        total_available=total_limit - total_spent,
        percentage=round(global_pct, 1),
        status=global_status,
        budgets=budget_responses,
        comparison_message=comparison,
        unconverted_currencies=await currencies_without_rate(db, user_id),
    )


async def create_budget(
    db: AsyncSession,
    user_id: uuid.UUID,
    data: BudgetCreate,
) -> BudgetResponse:
    """Create a new budget for a category/month/year. Raises 409 if duplicate."""
    # Check category exists and is accessible by this user
    cat_stmt = select(Category).where(
        Category.id == data.category_id,
        or_(Category.user_id.is_(None), Category.user_id == user_id),
    )
    category = (await db.execute(cat_stmt)).scalar_one_or_none()
    if category is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Category not found"
        )
    if not category.budgetable:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Esa categoría no puede tener un presupuesto nuevo",
        )

    # Check for duplicate
    dup_stmt = select(Budget).where(
        Budget.user_id == user_id,
        Budget.category_id == data.category_id,
        Budget.month == data.month,
        Budget.year == data.year,
    )
    existing = (await db.execute(dup_stmt)).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A budget for this category and month already exists",
        )

    budget = Budget(
        user_id=user_id,
        category_id=data.category_id,
        amount_limit=data.amount_limit,
        month=data.month,
        year=data.year,
    )
    db.add(budget)
    await db.flush()

    spent = await _amount_spent_for_category(
        db, user_id, data.category_id, data.month, data.year
    )
    limit = Decimal(str(budget.amount_limit))
    pct = float((spent / limit) * 100) if limit > 0 else 0.0

    return BudgetResponse(
        id=budget.id,
        category_id=budget.category_id,
        category_name=category.name,
        category_display_name=category.display_name,
        category_icon=category.icon,
        category_color=category.color,
        amount_limit=limit,
        amount_spent=spent,
        percentage=round(pct, 1),
        month=budget.month,
        year=budget.year,
    )


async def update_budget(
    db: AsyncSession,
    user_id: uuid.UUID,
    budget_id: uuid.UUID,
    data: BudgetUpdate,
) -> BudgetResponse:
    """Update the limit of an existing budget."""
    stmt = (
        select(Budget, Category)
        .join(Category, Budget.category_id == Category.id)
        .where(Budget.id == budget_id, Budget.user_id == user_id)
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Budget not found"
        )

    budget, category = row
    budget.amount_limit = data.amount_limit  # type: ignore[assignment]
    await db.flush()

    spent = await _amount_spent_for_category(
        db, user_id, budget.category_id, budget.month, budget.year
    )
    limit = Decimal(str(budget.amount_limit))
    pct = float((spent / limit) * 100) if limit > 0 else 0.0

    return BudgetResponse(
        id=budget.id,
        category_id=budget.category_id,
        category_name=category.name,
        category_display_name=category.display_name,
        category_icon=category.icon,
        category_color=category.color,
        amount_limit=limit,
        amount_spent=spent,
        percentage=round(pct, 1),
        month=budget.month,
        year=budget.year,
    )


async def delete_budget(
    db: AsyncSession,
    user_id: uuid.UUID,
    budget_id: uuid.UUID,
) -> None:
    """Delete a budget. Raises 404 if not found or not owned by user."""
    stmt = select(Budget).where(Budget.id == budget_id, Budget.user_id == user_id)
    budget = (await db.execute(stmt)).scalar_one_or_none()
    if budget is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Budget not found"
        )
    await db.delete(budget)
    await db.flush()


async def find_copy_source(
    db: AsyncSession,
    user_id: uuid.UUID,
    target_month: int,
    target_year: int,
    max_lookback: int = 6,
) -> CopySourceResponse | None:
    """Return CopySourceResponse for the most recent previous month with budgets.

    Only those that can be created again count. Searches back up to max_lookback months. Returns None if nothing is found.
    """
    # Months counted from year 0, so that the window can cross a new year.
    target = target_year * 12 + target_month
    period = Budget.year * 12 + Budget.month
    stmt = (
        select(
            Budget.month,
            Budget.year,
            func.count(Budget.id),
            func.sum(Budget.amount_limit),
        )
        .join(Category, Category.id == Budget.category_id)
        .where(
            Budget.user_id == user_id,
            is_budgetable(),
            period < target,
            period >= target - max_lookback,
        )
        .group_by(Budget.year, Budget.month)
        .order_by(Budget.year.desc(), Budget.month.desc())
        .limit(1)
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return None
    month, year, count, total = row
    omitted = await db.scalars(
        select(Category)
        .join(Budget, Budget.category_id == Category.id)
        .where(
            Budget.user_id == user_id,
            Budget.month == month,
            Budget.year == year,
            ~is_budgetable(),
        )
        .order_by(Category.name)
    )
    return CopySourceResponse(
        month=month,
        year=year,
        budget_count=count,
        total_limit=total,
        omitted_categories=[category.display_name for category in omitted],
    )


async def copy_previous_month(
    db: AsyncSession,
    user_id: uuid.UUID,
    month: int,
    year: int,
) -> BudgetSummaryResponse:
    """Clone budgets from the most recent previous month with budgets into month/year.

    Searches back up to 6 months for a source. Silently skips categories that already
    have a budget for the target month, and those that cannot have a new one, which
    ``find_copy_source`` tells. Returns the full monthly summary.
    """
    source = await find_copy_source(db, user_id, month, year)
    if source is None:
        return await get_monthly_summary(db=db, user_id=user_id, month=month, year=year)

    prev_month, prev_year = source.month, source.year

    # Fetch all budgets from the source month
    stmt = (
        select(Budget)
        .join(Category, Category.id == Budget.category_id)
        .where(
            Budget.user_id == user_id,
            Budget.month == prev_month,
            Budget.year == prev_year,
            is_budgetable(),
        )
    )
    prev_budgets = (await db.execute(stmt)).scalars().all()

    # Single query for all existing category_ids in target month
    existing_stmt = select(Budget.category_id).where(
        Budget.user_id == user_id,
        Budget.month == month,
        Budget.year == year,
    )
    existing_ids: set[uuid.UUID] = set(
        (await db.execute(existing_stmt)).scalars().all()
    )

    for prev in prev_budgets:
        if prev.category_id in existing_ids:
            continue
        db.add(
            Budget(
                user_id=user_id,
                category_id=prev.category_id,
                amount_limit=Decimal(str(prev.amount_limit)),
                month=month,
                year=year,
            )
        )

    await db.flush()
    return await get_monthly_summary(db=db, user_id=user_id, month=month, year=year)
