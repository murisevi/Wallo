"""Exchange rates stored with the statements."""

import uuid
from bisect import bisect_right
from collections.abc import Iterable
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

    def missing(self, currencies: Iterable[str]) -> set[str]:
        """Those whose rates have not been loaded. The base currency needs none."""
        return set(currencies) - self._by_currency.keys() - {self._base_currency}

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
    db: AsyncSession, user_id: uuid.UUID, fx: FxRates, currencies: Iterable[str]
) -> None:
    """Add to ``fx`` the rates of the given currencies that it does not have yet."""
    missing = fx.missing(currencies)
    if not missing:
        return
    rows = await db.execute(
        select(
            InvestmentFxRate.currency, InvestmentFxRate.rate_date, InvestmentFxRate.rate
        )
        .where(
            InvestmentFxRate.user_id == user_id,
            InvestmentFxRate.currency.in_(missing),
        )
        .order_by(InvestmentFxRate.rate_date)
    )
    for currency, day, rate in rows:
        fx.add(currency, day, rate)
