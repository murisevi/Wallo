"""Spanish amounts embedded in messages shown with the privacy toggle."""

from decimal import Decimal

_SEPARATORS = str.maketrans(",.", ".,")


def format_money(amount: Decimal, currency: str = "EUR") -> str:
    number = f"{amount:,.2f}".translate(_SEPARATORS)
    return f"{number} {'€' if currency == 'EUR' else currency}"
