"""Exchange rates stored with the statements."""

import uuid
from bisect import bisect_right
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.investments.models import InvestmentFxRate


class FxRates:
    """Rates of one user to the base currency of their accounts."""

    def __init__(self, base_currency: str) -> None:
        self._base_currency = base_currency
        self._by_currency: dict[str, tuple[list[date], list[Decimal]]] = {}

    def add(self, currency: str, day: date, rate: Decimal) -> None:
        """Days must arrive in order."""
        days, rates = self._by_currency.setdefault(currency, ([], []))
        days.append(day)
        rates.append(rate)

    def last_known(self, currency: str, day: date) -> Decimal | None:
        """Rate of a day or, if it has none, of the one before with a rate.

        The first value of an account is from the day before its first rate, so what
        is older than every rate uses the first one.
        """
        if currency == self._base_currency:
            return Decimal(1)
        days, rates = self._by_currency.get(currency, ([], []))
        if not days:
            return None
        return rates[max(bisect_right(days, day) - 1, 0)]


async def load_fx_rates(
    db: AsyncSession, user_id: uuid.UUID, base_currency: str
) -> FxRates:
    fx = FxRates(base_currency)
    for row in await db.scalars(
        select(InvestmentFxRate)
        .where(InvestmentFxRate.user_id == user_id)
        .order_by(InvestmentFxRate.rate_date)
    ):
        fx.add(row.currency, row.rate_date, row.rate)
    return fx
