"""Dashboard domain service — aggregated view of accounts and transactions."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.banking.models import BankAccount, BankConnection
from app.banking.service import ACCOUNT_ORDER
from app.categories.models import Category
from app.categories.schemas import CategoryResponse
from app.core.cache import cached_response, invalidate_key
from app.core.logging_utils import mask_iban, opaque_ref
from app.dashboard.schemas import (
    AccountSummary,
    DashboardResponse,
    InvestmentSummary,
    SavingsSummary,
)
from app.exchange_rates.service import converted_balance, load_rates
from app.goals.service import get_active_goal_and_reserved_with_status
from app.investments.portfolio import get_dashboard_summary
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.recurring_charges.service import (
    get_upcoming_feed as get_upcoming_recurring_feed,
)
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionResponse
from app.transactions.service import AMOUNT_EUR
from app.transfers.savings import load_savings
from app.transfers.service import load_transfers

logger = logging.getLogger(__name__)

_CACHE_TTL = 120  # seconds (2 min)
# Increase it when the entries change their content or what they may show. The ones of
# another version are computed again instead of served until they expire: before v1 they
# had whole account numbers; v2 added Revolut savings balances; v3 adds recurring v2
# upcoming summary fields and transaction recurring links.
_CACHE_VERSION = 3
_CACHE_PREFIX = f'{{"cache_version":{_CACHE_VERSION},'
SuggestedCategory = aliased(Category)


def _encode_cached(response: DashboardResponse) -> str:
    return _CACHE_PREFIX + response.model_dump_json().removeprefix("{")


def _decode_cached(raw: str | bytes, currency: str) -> DashboardResponse:
    """Raises ValueError if the entry cannot be used."""
    text = raw.decode() if isinstance(raw, bytes) else raw
    if not text.startswith(_CACHE_PREFIX):
        raise ValueError("Dashboard cached by another version")
    response = DashboardResponse.model_validate_json(text)
    if response.currency != currency:
        # A request that read the user just before the change stored it afterwards.
        raise ValueError("Dashboard cached in another currency")
    return response


class DashboardService:
    def __init__(self, db: AsyncSession, redis: Any | None = None) -> None:
        self._db = db
        self._redis = redis

    # ------------------------------------------------------------------
    # Private query helpers
    # ------------------------------------------------------------------

    async def _fetch_accounts(
        self, user_id: uuid.UUID, user_currency: str
    ) -> tuple[list[AccountSummary], Decimal, datetime | None]:
        """Load all active accounts for the user and add up their balances.

        Those in other currencies are converted. Without an exchange rate they are
        listed, but left out of the total.
        """
        stmt = (
            select(
                BankAccount,
                BankConnection.bank_name,
                BankConnection.bank_logo,
                converted_balance(user_currency),
            )
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                BankAccount.user_id == user_id,
                BankConnection.status != "disconnected",
            )
            .order_by(*ACCOUNT_ORDER)
        )
        rows = (await self._db.execute(stmt)).all()

        accounts: list[AccountSummary] = []
        total_balance = Decimal("0")
        last_synced_at: datetime | None = None

        for account, bank_name, bank_logo, converted in rows:
            summary = AccountSummary(
                id=account.id,
                iban=mask_iban(account.iban),
                name=account.name,
                bank_name=bank_name,
                bank_logo=bank_logo,
                balance=account.balance_amount,
                currency=account.currency,
                converted_balance=converted,
            )
            accounts.append(summary)

            if converted is not None:
                total_balance += converted

            if account.last_synced_at is not None:
                if last_synced_at is None or account.last_synced_at > last_synced_at:
                    last_synced_at = account.last_synced_at

        if not accounts:
            logger.debug("No accounts found for user %s", opaque_ref(user_id))

        return accounts, total_balance, last_synced_at

    async def _fetch_savings(
        self, user_id: uuid.UUID, user_currency: str
    ) -> list[SavingsSummary]:
        """The savings products that are not empty."""
        today = date.today()
        products = [
            (product, balance)
            for product in await load_savings(self._db, user_id)
            if (balance := product.balance_on(today))
        ]
        if not products:
            return []
        currencies = {user_currency, *(product.currency for product, _ in products)}
        rates = await load_rates(self._db, currencies, (today,))
        return [
            SavingsSummary(
                account_id=product.account_id,
                product=product.product,
                bank_name=product.bank_name,
                bank_logo=product.bank_logo,
                balance=balance,
                currency=product.currency,
                converted_balance=rates.convert(
                    balance, product.currency, today, user_currency
                ),
                corrected_on=product.correction and product.correction.as_of,
            )
            for product, balance in products
        ]

    async def _fetch_recent_transactions(
        self, user_id: uuid.UUID
    ) -> list[TransactionResponse]:
        """Load the 5 most recent transactions across all connected accounts."""
        txn_stmt = (
            select(
                Transaction,
                BankAccount.iban,
                AMOUNT_EUR,
                Category,
                SuggestedCategory,
                RecurringCharge.id,
                RecurringCharge.display_name,
                RecurringCharge.status,
            )
            .join(BankAccount, Transaction.account_id == BankAccount.id)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .outerjoin(
                SuggestedCategory,
                Transaction.suggested_category_id == SuggestedCategory.id,
            )
            .outerjoin(
                RecurringOccurrence,
                and_(
                    RecurringOccurrence.transaction_id == Transaction.id,
                    RecurringOccurrence.user_id == Transaction.user_id,
                ),
            )
            .outerjoin(
                RecurringCharge,
                and_(
                    RecurringOccurrence.charge_id == RecurringCharge.id,
                    RecurringCharge.status != "rejected",
                ),
            )
            .where(
                Transaction.user_id == user_id,
                BankConnection.status != "disconnected",
            )
            .order_by(
                # A sync stores many movements at once: the id settles the ties, so
                # that no movement shows on two pages or on none.
                Transaction.date.desc(),
                Transaction.created_at.desc(),
                Transaction.id,
            )
            .limit(5)
        )
        txn_rows = (await self._db.execute(txn_stmt)).all()
        transfers = await load_transfers(
            self._db, user_id, [txn.id for txn, *_ in txn_rows]
        )

        recent: list[TransactionResponse] = []
        for (
            txn,
            iban,
            amount_eur,
            category,
            suggested_category,
            rec_id,
            rec_name,
            rec_status,
        ) in txn_rows:
            resp = TransactionResponse.model_validate(txn)
            resp.account_iban = mask_iban(iban)
            resp.amount_eur = amount_eur
            resp.transfer = transfers.get(txn.id)
            resp.recurring_charge_id = rec_id
            resp.recurring_display_name = rec_name
            resp.recurring_status = rec_status
            if category is not None:
                resp.category_name = category.name
                resp.category_icon = category.icon
                resp.category = CategoryResponse.model_validate(category)
            if suggested_category is not None:
                resp.suggested_category_name = suggested_category.name
                resp.suggested_category_icon = suggested_category.icon
                resp.suggested_category = CategoryResponse.model_validate(
                    suggested_category
                )
            recent.append(resp)
        return recent

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def get_dashboard(
        self, user_id: uuid.UUID, user_currency: str
    ) -> DashboardResponse:
        """Build the unified dashboard view for a user.

        Results are cached in Redis for _CACHE_TTL seconds.
        """
        cache_key = f"dashboard:{user_id}"
        degraded = False

        async def _fetch() -> DashboardResponse:
            nonlocal degraded
            # One at a time: an AsyncSession must not be shared by concurrent
            # tasks, and its single connection would serialise them anyway.
            accounts, total_balance, last_synced_at = await self._fetch_accounts(
                user_id, user_currency
            )
            savings = await self._fetch_savings(user_id, user_currency)
            total_balance += sum(
                (product.converted_balance or Decimal(0) for product in savings),
                Decimal(0),
            )
            recent_transactions = await self._fetch_recent_transactions(user_id)
            upcoming_feed = await get_upcoming_recurring_feed(
                self._db, user_id, user_currency
            )
            (
                active_goal,
                reserved_for_goals,
                goal_degraded,
            ) = await get_active_goal_and_reserved_with_status(self._db, user_id)
            degraded = goal_degraded

            investments: InvestmentSummary | None = None
            try:
                async with self._db.begin_nested():
                    investments = await get_dashboard_summary(self._db, user_id)
            except Exception as exc:
                # Type only: driver messages can include query parameters.
                logger.warning(
                    "Investments omitted from dashboard: %s", type(exc).__name__
                )
                degraded = True

            unconverted = (
                {
                    account.currency
                    for account in accounts
                    if account.balance is not None and account.converted_balance is None
                }
                | {
                    product.currency
                    for product in savings
                    if product.converted_balance is None
                }
                | set(upcoming_feed.unconverted_currencies)
            )
            net_worth = total_balance
            if investments is not None:
                source, today = investments.currency, date.today()
                rates = await load_rates(self._db, (source, user_currency), (today,))
                value = rates.convert(investments.value, source, today, user_currency)
                if value is None:
                    unconverted.add(source)
                else:
                    net_worth += value

            return DashboardResponse(
                total_balance=total_balance,
                reserved_for_goals=reserved_for_goals,
                available_balance=total_balance - reserved_for_goals,
                currency=user_currency,
                accounts=accounts,
                savings=savings,
                recent_transactions=recent_transactions,
                last_synced_at=last_synced_at,
                upcoming_charges=upcoming_feed.items,
                recurring_suggested_count=upcoming_feed.suggested_count,
                recurring_remaining_expenses=upcoming_feed.remaining_this_month_expenses,
                recurring_remaining_income=upcoming_feed.remaining_this_month_income,
                active_goal=active_goal,
                investments=investments,
                net_worth=net_worth,
                unconverted_currencies=sorted(unconverted),
            )

        return await cached_response(
            redis=self._redis,
            key=cache_key,
            ttl=_CACHE_TTL,
            fetch_fn=_fetch,
            should_cache=lambda _: not degraded,
            decode=lambda raw: _decode_cached(raw, user_currency),
            encode=_encode_cached,
        )

    async def invalidate(self, user_id: uuid.UUID) -> None:
        """Bust the dashboard cache for a single user (after syncing transactions)."""
        await invalidate_key(self._redis, f"dashboard:{user_id}")
