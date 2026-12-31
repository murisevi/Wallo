"""How much the states and references of the bank affect the movements of a user.

It only reads. It counts and adds up, without references, names or movements one by one,
and calls each account by an opaque identifier.

What is stored does not tell what a pending movement will cost, nor whether two rows
that look alike are the same payment. The first one is known with another answer of the
bank, which ``diagnose`` can simulate in memory; the second one is only counted.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, fields, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.models import BankAccount, BankConnection
from app.core.logging_utils import opaque_ref
from app.transactions.models import Transaction
from app.transactions.reconciliation import (
    FINAL,
    is_by_hand,
    make_plan,
    prepare,
    read_movement,
    stored_currency,
    stored_indicator,
    stored_status,
)
from app.transactions.service import find_stored, new_transaction

# When the confirmation of a pending movement could be dated. Before it too: without any
# date, earlier versions of Wallo used the one of the download.
_DAYS_BEFORE = 3
_DAYS_AFTER = 10


class ScopeError(LookupError):
    """There is nothing of that user. It does not say whether somebody else has it."""


@dataclass(frozen=True)
class Totals:
    income: Decimal = Decimal(0)
    # Positive
    expenses: Decimal = Decimal(0)

    def __sub__(self, other: Totals) -> Totals:
        return Totals(self.income - other.income, self.expenses - other.expenses)


@dataclass(frozen=True)
class Bucket:
    """The movements of an account in a month and a currency."""

    account: str
    is_connected: bool
    month: str  # YYYY-MM
    currency: str
    states: dict[str, int]
    without_reference: int
    # References of these movements that the account has more than once.
    repeated_references: int
    # Pending movements with one or more confirmed ones that could be the same payment.
    doubtful_groups: int
    # Decided by the user, among those pending, cancelled, repeated or doubtful.
    decided_by_hand: int
    # Provisional ones: what they will end up being is not in the database.
    undetermined: int
    # What the application adds up now, and what it would with only those booked. It is
    # just arithmetic: see diagnose.
    everything: Totals
    booked: Totals

    @property
    def effect(self) -> Totals:
        """What changes when only the booked ones count."""
        return self.booked - self.everything


@dataclass(frozen=True)
class Simulation:
    """What storing an answer of the bank would do, with the counts of StorageResult.

    Storing it more times would not change anything else.
    """

    inserted: int
    updated: int
    unchanged: int
    incomplete: int
    conflicts: int
    complete: bool
    # As diagnose would return them afterwards.
    buckets: list[Bucket]


@dataclass(frozen=True)
class Diagnosis:
    buckets: list[Bucket]
    # Without an answer to compare with, what the bank would change is not known.
    simulation: Simulation | None = None


@dataclass(frozen=True, slots=True)
class _Row:
    id: uuid.UUID
    account_id: uuid.UUID
    entry_reference: str | None
    status: str
    amount: Decimal
    currency: str
    credit_debit_indicator: str
    description: str | None
    creditor_name: str | None
    debtor_name: str | None
    is_by_hand: bool
    date: date

    def clues(self) -> list[tuple[object, ...]]:
        """Any of them in common makes two movements look like the same payment."""
        is_expense = self.credit_debit_indicator == "DBIT"
        other = self.creditor_name if is_expense else self.debtor_name
        texts = {
            " ".join(text.casefold().split())
            for text in (self.description, other)
            if text
        }
        kind = (self.account_id, self.currency, self.credit_debit_indicator)
        return [(*kind, clue) for clue in (*texts, self.amount) if clue != ""]


def _read(movement: Transaction) -> _Row:
    return _Row(
        id=movement.id,
        account_id=movement.account_id,
        entry_reference=movement.entry_reference,
        status=stored_status(movement),
        amount=movement.amount,
        currency=stored_currency(movement),
        credit_debit_indicator=stored_indicator(movement),
        description=movement.description,
        creditor_name=movement.creditor_name,
        debtor_name=movement.debtor_name,
        is_by_hand=is_by_hand(movement),
        date=movement.date,
    )


def _add_up(amounts: Collection[Decimal]) -> Totals:
    return Totals(
        income=sum((each for each in amounts if each > 0), Decimal(0)),
        expenses=-sum((each for each in amounts if each < 0), Decimal(0)),
    )


def _find_doubts(rows: Iterable[_Row]) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """The pending movements that could be stored twice, and their other halves."""
    # Match buckets of days instead of enumerating all pairs with a common
    # description or amount. These clues are never used by the storage decision.
    booked: dict[tuple[tuple[object, ...], int], list[uuid.UUID]] = defaultdict(list)
    provisional: dict[tuple[tuple[object, ...], int], list[uuid.UUID]] = defaultdict(
        list
    )
    for row in rows:
        if row.status == "BOOK":
            index = booked
        elif row.status not in FINAL:
            index = provisional
        else:
            continue
        for clue in row.clues():
            index[clue, row.date.toordinal()].append(row.id)

    pending: set[uuid.UUID] = set()
    confirmed: set[uuid.UUID] = set()
    for (clue, day), ids in provisional.items():
        for offset in range(-_DAYS_BEFORE, _DAYS_AFTER + 1):
            if near := booked.get((clue, day + offset)):
                pending.update(ids)
                confirmed.update(near)
    return pending, confirmed


def _summarise(
    rows: Collection[_Row],
    is_connected: Mapping[uuid.UUID, bool],
    date_from: date | None,
    date_to: date | None,
) -> list[Bucket]:
    """Of the period, which includes both days. The other rows help to compare."""
    uses = Counter(
        (row.account_id, row.entry_reference) for row in rows if row.entry_reference
    )
    pending, confirmed = _find_doubts(rows)
    groups: dict[tuple[str, str, str], list[_Row]] = defaultdict(list)
    for row in rows:
        if (date_from or row.date) <= row.date <= (date_to or row.date):
            account = opaque_ref(row.account_id)
            groups[account, f"{row.date:%Y-%m}", row.currency].append(row)

    buckets = []
    for (account, month, currency), group in sorted(groups.items()):
        repeated = {
            reference
            for row in group
            if (reference := row.entry_reference)
            and uses[row.account_id, reference] > 1
        }
        affected = [
            row
            for row in group
            if row.status != "BOOK"
            or row.entry_reference in repeated
            or row.id in confirmed
        ]
        buckets.append(
            Bucket(
                account=account,
                is_connected=is_connected[group[0].account_id],
                month=month,
                currency=currency,
                states=dict(sorted(Counter(row.status for row in group).items())),
                without_reference=sum(row.entry_reference is None for row in group),
                repeated_references=len(repeated),
                doubtful_groups=sum(row.id in pending for row in group),
                decided_by_hand=sum(row.is_by_hand for row in affected),
                undetermined=sum(row.status not in FINAL for row in group),
                everything=_add_up([row.amount for row in group]),
                booked=_add_up([row.amount for row in group if row.status == "BOOK"]),
            )
        )
    return buckets


async def _simulate(
    db: AsyncSession,
    account: BankAccount,
    rows: Collection[_Row],
    answer: Sequence[Mapping[str, Any]],
    downloaded_at: datetime | None,
) -> tuple[dict[str, Any], list[_Row]]:
    """The counts of storing the answer, and the rows that there would be."""
    incoming = prepare(map(read_movement, answer), account.currency)
    stored = await find_stored(db, account, incoming)
    plan = make_plan(incoming, stored, downloaded_at)
    after = {row.id: row for row in rows}
    names = {each.name for each in fields(_Row)}
    for movement, changes in plan.updates:
        seen = {name: value for name, value in changes.items() if name in names}
        after[movement.id] = replace(after[movement.id], **seen)
    for new in plan.inserts:
        row = replace(_read(new_transaction(account, new)), id=uuid.uuid4())
        after[row.id] = row
    counts = {
        "inserted": len(plan.inserts),
        "updated": len(plan.updates),
        "unchanged": plan.unchanged,
        "incomplete": plan.incomplete,
        "conflicts": plan.conflicts,
        "complete": plan.complete,
    }
    return counts, list(after.values())


async def diagnose(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    account_id: uuid.UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    answer: Sequence[Mapping[str, Any]] | None = None,
    downloaded_at: datetime | None = None,
) -> Diagnosis:
    """Count what is stored, by account, month and currency. Never writes.

    The totals are not those of the reports, which also leave out the transfers, the
    disconnected banks and some categories, and convert the currencies.

    ``answer`` is one of the bank for ``account_id``, with the format of
    ``store_transactions``, to know what it would change. Raises ScopeError if the user
    does not have that account, or none at all.
    """
    if answer is not None and account_id is None:
        raise ValueError("An answer of the bank is of one account")
    owned = (
        select(BankAccount, BankConnection.status)
        .join(BankConnection, BankConnection.id == BankAccount.connection_id)
        .where(BankAccount.user_id == user_id, BankConnection.user_id == user_id)
    )
    if account_id is not None:
        owned = owned.where(BankAccount.id == account_id)
    accounts = {account: status for account, status in await db.execute(owned)}
    if not accounts:
        raise ScopeError
    is_connected = {
        each.id: status != "disconnected" for each, status in accounts.items()
    }

    found = await db.scalars(
        select(Transaction).where(
            Transaction.user_id == user_id,
            Transaction.account_id.in_(is_connected.keys()),
        )
    )
    rows = [_read(movement) for movement in found]
    buckets = _summarise(rows, is_connected, date_from, date_to)
    if answer is None:
        return Diagnosis(buckets)
    [account] = accounts
    counts, after = await _simulate(db, account, rows, answer, downloaded_at)
    later = _summarise(after, is_connected, date_from, date_to)
    return Diagnosis(buckets, Simulation(**counts, buckets=later))


@asynccontextmanager
async def read_only(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """A session where PostgreSQL rejects every write, on a single snapshot."""
    async with sessions(autoflush=False) as db:
        if db.get_bind().dialect.name == "postgresql":
            await db.connection(
                execution_options={
                    "isolation_level": "REPEATABLE READ",
                    "postgresql_readonly": True,
                }
            )
        try:
            yield db
        finally:
            await db.rollback()
