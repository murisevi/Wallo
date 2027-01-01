"""Bring a Santander statement into Wallo, after looking at it, and take it back.

Only through tools/extracto/santander.sh, which converts the file:

    python -m app.banking.recovery {preview|apply|undo|status|doubts|decide}

It reads the options of ``parse_options`` from the first line of the standard input, as
a JSON list, and then the five columns of the file as CSV. Never as arguments: one of
them is the balance, and Docker remembers the command lines that it runs.

``preview`` does the same as ``apply`` in a transaction that is always rolled back, so
what is saved is what was looked at. Everything measured beforehand comes in an option,
and if Wallo does not have that any more, it stops.

Once applied, a sync never adds what could be one of these payments: it keeps it apart
(``Imports`` in app.transactions.reconciliation). ``doubts`` lists those payments and
changes nothing, and ``decide`` says which ones are added and which ones are copies.

The only output is a JSON object, written once the transaction has ended. What the bank
sent is only in its ``html``: nothing else, not even an error, may have any of it.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import logging
import os
import re
import sys
import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from itertools import batched
from pathlib import Path
from typing import Any, Literal, NoReturn, get_args

from sqlalchemy import Row as Record
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.banking.recovery_list import (
    Doubtful,
    Link,
    Recovery,
    render_doubts,
    render_notice,
    render_recovery,
    render_stop,
    render_undo,
)
from app.banking.service import _lock_connections, as_aware
from app.banking.statement import (
    Baseline,
    MeasurementError,
    Movement,
    ReviewRequired,
    Row,
    Statement,
    StatementError,
    match_statement,
    read_statement,
)
from app.categories.merchant_model import Question
from app.categories.merchant_name import fold
from app.categories.merchant_profiles import find_questions, was_undone
from app.categories.models import Category, CategoryCorrection
from app.categories.service import categorize_batch, lock_corrections, read_merchants
from app.config import settings
from app.core.cache import commit_and_invalidate_dashboard
from app.dashboard.service import DashboardService
from app.database import AsyncSessionLocal, engine
from app.goals.service import get_available_to_reserve
from app.recurring_charges.models import RecurringOccurrence
from app.refunds.models import Refund
from app.refunds.service import match_refunds
from app.transactions.models import Transaction
from app.transactions.reconciliation import CANCELLED, is_by_hand, stored_status
from app.transactions.service import is_held
from app.transfers import matching as transfers
from app.transfers.models import Transfer
from app.transfers.service import lock_transfers, match_transfers

Sessions = async_sessionmaker[AsyncSession]
Action = Literal["preview", "apply", "undo", "status", "doubts", "decide"]
State = Literal["absent", "applied", "undone"]
Figures = dict[str, Any]

# Longest wait for each lock. The script gives up on all of it after two minutes.
_LOCK_TIMEOUT = "20s"
# What PostgreSQL says when it did not get one, or when two waited for each other.
_BUSY = frozenset({"55P03", "40P01"})
# What moving a recovered movement changes, and what giving it a category does.
_MOVED = frozenset({"account_id", "original_account_id", "original_status", "status"})
_CATEGORISED = frozenset(
    {
        "merchant_key",
        "category_id",
        "categorization_method",
        "confidence_score",
        "suggested_category_id",
        "suggested_confidence_score",
        "suggested_categorization_method",
        "updated_at",
    }
)
# The actions that save something, as they are in a command line.
_WRITERS = frozenset({b"apply", b"undo", b"decide"})
# How far from a doubtful payment to look for others like it.
_NEAR_DAYS = 5
# They say nothing about what is saved: only when.
_CLOCKS = frozenset({"created_at", "updated_at"})


class AccountsError(StatementError):
    code = "accounts"


class HoldersError(StatementError):
    """Something of this user hangs from another one. No foreign key prevents it."""

    code = "holders"


class StateError(StatementError):
    """Neither applied nor undone. It never happens on its own."""

    code = "state"


class LinkedError(StatementError):
    code = "linked"


class ChecksError(StatementError):
    """The result is not what was promised, so it is not saved."""

    code = "checks"


class StaleError(StatementError):
    code = "code"


class ChoiceError(StatementError):
    code = "choice"


class BusyError(StatementError):
    code = "busy"


@dataclass(frozen=True, kw_only=True)
class Measurement:
    """What was measured before writing anything. Never taken from the present rows."""

    sha256: str
    user_id: uuid.UUID
    active_id: uuid.UUID
    hidden_ids: frozenset[uuid.UUID]
    visible_from: date
    measured_at: datetime
    rows: int
    closing: Decimal
    originals: int
    originals_sha256: str
    booked: int
    pending: int
    created: int
    other_text: int

    def id_of(self, number: int) -> uuid.UUID:
        """Always the same for a row of this file, also if it is applied again."""
        return uuid.uuid5(uuid.NAMESPACE_OID, f"{self.sha256}:{number}")


@dataclass(frozen=True)
class Answer:
    """What the script reads. See its first lines."""

    html: str
    counts: dict[str, int] = field(default_factory=dict)
    code: str | None = None
    stopped: str | None = None
    state: str | None = None

    def as_json(self) -> str:
        found = {k: v for k, v in asdict(self).items() if v is not None}
        return json.dumps(found, ensure_ascii=False)


@dataclass(frozen=True)
class _Scope:
    user: User
    connections: dict[uuid.UUID, BankConnection]
    accounts: dict[uuid.UUID, BankAccount]

    def bank_of(self, account_id: uuid.UUID) -> str:
        return self.connections[self.accounts[account_id].connection_id].bank_name

    def is_visible(self, account: BankAccount) -> bool:
        return self.connections[account.connection_id].status != "disconnected"


@dataclass(frozen=True)
class _Snapshot:
    """Every movement of the user and what links them."""

    movements: dict[uuid.UUID, Record[Any]]
    transfers: frozenset[Link]
    refunds: frozenset[Link]


# ── Locks, state and accounts ─────────────────────────────────────────────────


async def _lock(db: AsyncSession, m: Measurement) -> _Scope:
    """Stop everybody else, in the same order as a sync."""
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
    connections = await _lock_connections(db, m.user_id)
    accounts = await db.scalars(
        select(BankAccount)
        .where(BankAccount.user_id == m.user_id)
        .order_by(BankAccount.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    scope_accounts = {account.id: account for account in accounts}
    user = await db.get(User, m.user_id)
    if user is None or not {m.active_id, *m.hidden_ids} <= scope_accounts.keys():
        raise AccountsError("Las cuentas indicadas no son de ese usuario.")
    await lock_corrections(db, m.user_id)
    # All of them, because the links and the checks look at all of them.
    await db.execute(
        select(Transaction.id)
        .where(Transaction.user_id == m.user_id)
        .order_by(Transaction.id)
        .with_for_update(key_share=True)
    )
    await lock_transfers(db, m.user_id)
    return _Scope(user, connections, scope_accounts)


async def _check_holders(db: AsyncSession, m: Measurement) -> None:
    """Before reading anything else: the lists must not have data of anybody else."""
    halves = [
        (link, column)
        for link, columns in (
            (Transfer, (Transfer.outflow_id, Transfer.inflow_id)),
            (Refund, (Refund.charge_id, Refund.refund_id)),
            (CategoryCorrection, (CategoryCorrection.transaction_id,)),
        )
        for column in columns
    ]
    owned: list[tuple[Any, Any, Any]] = [
        (BankAccount, BankAccount.connection_id, BankConnection),
        (Transaction, Transaction.account_id, BankAccount),
        (Transaction, Transaction.original_account_id, BankAccount),
        # Those of the system have no user, so they are never different.
        (Transaction, Transaction.category_id, Category),
        (Transaction, Transaction.suggested_category_id, Category),
        *((link, column, Transaction) for link, column in halves),
    ]
    for child, column, parent in owned:
        mixed = (
            select(child.id)
            .join(parent, parent.id == column)
            .where(
                child.user_id != parent.user_id,
                or_(child.user_id == m.user_id, parent.user_id == m.user_id),
            )
        )
        if await db.scalar(mixed.limit(1)):
            raise HoldersError("Hay datos de otro usuario mezclados con estos.")


def _is_recovered(m: Measurement) -> tuple[Any, ...]:
    return (
        Transaction.account_id == m.active_id,
        Transaction.original_status.is_not(None),
    )


async def _read_state(db: AsyncSession, m: Measurement) -> State:
    """The created ones say it: they always have the same id, and nobody deletes them.

    By id and not by their mark, which is lost if the schema is downgraded after undo.
    """
    rows = await db.execute(
        select(
            Transaction.user_id, Transaction.account_id, Transaction.original_account_id
        ).where(Transaction.id.in_([m.id_of(n + 1) for n in range(m.rows)]))
    )
    applied = undone = 0
    for user_id, account_id, origin_id in rows:
        if user_id != m.user_id:
            raise StateError("El extracto está aplicado a otro usuario.")
        if account_id == m.active_id and origin_id in m.hidden_ids:
            applied += 1
        elif account_id in m.hidden_ids and origin_id in (None, account_id):
            undone += 1
        else:
            raise StateError("Un movimiento creado está en otra cuenta.")
    recovered = await db.scalar(select(func.count()).where(*_is_recovered(m))) or 0
    expected = m.created, m.booked + m.pending
    if (applied, recovered) == expected and not undone:
        return "applied"
    if not applied and not recovered and undone in (0, m.created):
        return "undone" if undone else "absent"
    raise StateError("El extracto está aplicado solo en parte.")


def _check_accounts(scope: _Scope, m: Measurement) -> BankAccount:
    """The measured ones, still with the same bank. Returns the one on screen."""
    active = scope.accounts[m.active_id]

    def key(account: BankAccount) -> tuple[str, str]:
        return "".join((account.iban or "").split()).upper(), account.currency

    same = [each for each in scope.accounts.values() if key(each) == key(active)]
    visible = {each.id for each in same if scope.is_visible(each)}
    hidden = {each.id for each in same} - visible
    if not active.iban or visible != {m.active_id} or hidden != m.hidden_ids:
        raise AccountsError("Las cuentas de ese IBAN y moneda no son las medidas.")
    return active


def is_another_running(proc: Path = Path("/proc")) -> bool:
    """Whether another process of this container can still save something.

    It may not have asked for its first lock yet, so the database does not show it.
    """
    for folder in proc.glob("[0-9]*"):
        if folder.name != str(os.getpid()):
            with suppress(OSError):  # It has just ended
                words = (folder / "cmdline").read_bytes().split(b"\0")
                if b"app.banking.recovery" in words and _WRITERS & {*words}:
                    return True
    return False


# ── Before and after ──────────────────────────────────────────────────────────


async def _snapshot(db: AsyncSession, user_id: uuid.UUID) -> _Snapshot:
    await db.flush()
    table = Transaction.__table__
    rows = await db.execute(select(table).where(table.c.user_id == user_id))
    linked = await db.execute(
        select(
            Transfer.outflow_id, Transfer.inflow_id, Transfer.status, Transfer.reason
        ).where(Transfer.user_id == user_id)
    )
    refunds = await db.execute(
        select(Refund.charge_id, Refund.refund_id, Refund.status).where(
            Refund.user_id == user_id
        )
    )
    return _Snapshot(
        {row.id: row for row in rows},
        frozenset(Link(*row) for row in linked),
        frozenset(Link(*row) for row in refunds),
    )


async def _figures(db: AsyncSession, user: User) -> Figures:
    """Balances, net worth, savings, goals and recurring charges, as they are shown."""
    shown = await DashboardService(db).get_dashboard(user.id, user.currency)
    figures = shown.model_dump(exclude={"recent_transactions"})
    figures["to_reserve"] = await get_available_to_reserve(db, user.id, user.currency)
    return figures


def _check_others(
    before: _Snapshot, after: _Snapshot, touched: Collection[uuid.UUID]
) -> None:
    """Only the movements of the statement may change, and none may disappear."""
    ids = before.movements.keys() | after.movements.keys()
    for id_ in ids - set(touched):
        if before.movements.get(id_) != after.movements.get(id_):
            raise ChecksError("Ha cambiado un movimiento ajeno al extracto.")


def _check_recovered(
    before: _Snapshot, after: _Snapshot, ids: Iterable[uuid.UUID]
) -> None:
    """Moving one changes where it is. Its category, only if it had none."""
    for id_ in ids:
        old, new = before.movements[id_]._mapping, after.movements[id_]._mapping
        changed = {name for name in old if old[name] != new[name]}
        allowed = _MOVED if old["category_id"] else _MOVED | _CATEGORISED
        if not changed <= allowed:
            raise ChecksError("Ha cambiado algo más en un movimiento recuperado.")


def _check_days(statement: Statement, after: _Snapshot, m: Measurement) -> None:
    """Each day before the first visible one, as many movements and as much money."""

    def by_day(rows: Iterable[Any]) -> tuple[Counter[date], dict[date, Decimal]]:
        counts: Counter[date] = Counter()
        sums: dict[date, Decimal] = {}
        for row in rows:
            if row.date < m.visible_from:
                counts[row.date] += 1
                sums[row.date] = sums.get(row.date, Decimal(0)) + row.amount
        return counts, sums

    stored = (r for r in after.movements.values() if r.account_id == m.active_id)
    if by_day(stored) != by_day(statement.rows):
        raise ChecksError("Algún día no tiene lo mismo que el extracto.")


# ── Apply ─────────────────────────────────────────────────────────────────────


async def _load_movements(db: AsyncSession, m: Measurement) -> list[Movement]:
    """Those of these accounts, without the ones that this statement created before."""
    corrected_at = (
        select(func.max(CategoryCorrection.created_at))
        .where(CategoryCorrection.transaction_id == Transaction.id)
        .correlate(Transaction)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(Transaction, corrected_at)
        .where(
            Transaction.account_id.in_([m.active_id, *m.hidden_ids]),
            Transaction.id.not_in([m.id_of(n + 1) for n in range(m.rows)]),
        )
        .execution_options(populate_existing=True)
    )
    return [
        Movement(
            id=row.id,
            account_id=row.account_id,
            currency=row.currency,
            date=row.date,
            amount=row.amount,
            description=row.description,
            status=row.status,
            created_at=as_aware(row.created_at),
            entry_reference=row.entry_reference,
            is_manually_corrected=is_by_hand(row),
            corrected_at=at and as_aware(at),
            category_id=row.category_id,
        )
        for row, at in rows
    ]


def _baseline(movements: Iterable[Movement], m: Measurement) -> Baseline:
    """The originals are the visible ones of then, if they are still the same."""
    originals = frozenset(
        each.id
        for each in movements
        if each.account_id == m.active_id and each.created_at <= m.measured_at
    )
    listed = "\n".join(map(str, sorted(originals)))
    if hashlib.sha256(listed.encode()).hexdigest() != m.originals_sha256:
        raise MeasurementError("Los movimientos visibles originales no son los mismos.")
    return Baseline(
        active_account_id=m.active_id,
        hidden_account_ids=m.hidden_ids,
        visible_from=m.visible_from,
        measured_at=m.measured_at,
        original_ids=originals,
        originals=m.originals,
        booked=m.booked,
        pending=m.pending,
        created=m.created,
        other_text=m.other_text,
    )


async def _check_links(db: AsyncSession, ids: Collection[uuid.UUID]) -> None:
    """What undo could not give back as it was."""
    in_series = select(RecurringOccurrence.id).where(
        RecurringOccurrence.transaction_id.in_(ids)
    )
    in_transfer = select(Transfer.id).where(
        Transfer.status == "active",
        Transfer.reason != "manual",
        or_(Transfer.outflow_id.in_(ids), Transfer.inflow_id.in_(ids)),
    )
    for found in (in_series, in_transfer):
        if await db.scalar(found.limit(1)):
            raise LinkedError("Un movimiento oculto está en un recurrente o traspaso.")


async def _move(db: AsyncSession, ids: Collection[uuid.UUID], **values: Any) -> None:
    """Change where these are and nothing else, not even when they last changed."""
    await db.execute(
        update(Transaction)
        .where(Transaction.id.in_(ids))
        .values(**values, updated_at=Transaction.updated_at)
        .execution_options(synchronize_session=False)
    )


async def _bring(
    db: AsyncSession, scope: _Scope, m: Measurement, recovery: Recovery
) -> list[uuid.UUID]:
    """Move the recovered ones and create the others. Returns all of their ids."""
    matching, active = recovery.matching, scope.accounts[m.active_id]
    recovered = [pair.movement.id for pair in matching.recover]
    await _move(
        db,
        recovered,
        account_id=active.id,
        original_account_id=Transaction.account_id,
        original_status=Transaction.status,
        status="BOOK",
    )
    created = {m.id_of(row.number): row for row in matching.create}
    # From before undo. Their mark is written again: see _read_state.
    known = set(
        await db.scalars(
            select(Transaction.id).where(
                Transaction.id.in_([m.id_of(n + 1) for n in range(m.rows)])
            )
        )
    )
    if known and known != created.keys():
        raise StateError("No se crearían los mismos movimientos que la otra vez.")
    await _move(
        db,
        known,
        account_id=active.id,
        original_account_id=Transaction.account_id,
        status="BOOK",
    )
    latest = max(
        (scope.accounts[id_] for id_ in m.hidden_ids),
        key=lambda a: (
            a.last_synced_at is not None,
            as_aware(a.last_synced_at or a.created_at),
            as_aware(a.created_at),
            a.id,
        ),
    )
    db.add_all(
        Transaction(
            id=id_,
            account_id=active.id,
            original_account_id=latest.id,
            user_id=m.user_id,
            amount=row.amount,
            currency=recovery.statement.currency,
            date=row.date,
            value_date=row.value_date,
            description=row.description,
            credit_debit_indicator="CRDT" if row.amount > 0 else "DBIT",
            status="BOOK",
        )
        for id_, row in created.items()
        if id_ not in known
    )
    await db.flush()
    return [*recovered, *created]


async def _categorise(db: AsyncSession, m: Measurement, ids: list[uuid.UUID]) -> None:
    """The usual way, for those that have no category and nobody has decided it."""
    gaps = await db.scalars(
        select(Transaction)
        .where(Transaction.id.in_(ids), Transaction.category_id.is_(None))
        .where(~was_undone())
        .order_by(Transaction.date, Transaction.id)
        .execution_options(populate_existing=True)
    )
    await categorize_batch(db, [g for g in gaps if not is_by_hand(g)], m.user_id)
    await db.flush()


def _own_transfers(
    scope: _Scope,
    m: Measurement,
    rows: Iterable[Transaction],
    linked: Collection[uuid.UUID],
) -> list[uuid.UUID]:
    """Those that may go to another account of the user, or come from it.

    Nothing proves it, so nothing is linked: the user can do it from the list.
    """

    def words(text: str | None) -> set[str]:
        return set(re.findall(r"[^\W_]+", fold(text or "")))

    banks = {
        scope.bank_of(a.id) for a in scope.accounts.values() if scope.is_visible(a)
    }
    others = set().union(*map(words, banks)) - words(scope.bank_of(m.active_id))
    others -= {"BANCO", "BANK"}
    found = []
    for row in rows:
        movement = transfers.Movement(
            row.id,
            row.account_id,
            scope.bank_of(row.account_id),
            scope.accounts[row.account_id].name,
            row.amount,
            row.currency,
            row.date,
            row.value_date,
            row.description,
            row.creditor_name if row.amount < 0 else row.debtor_name,
            row.bank_transaction_code,
        )
        if row.id not in linked and (
            words(row.description) & others or transfers.names_its_holder(movement)
        ):
            found.append(row.id)
    return found


Questions = Mapping[uuid.UUID, tuple[str, Question | None]]


async def _ask_about(
    db: AsyncSession, m: Measurement, before: Questions, ids: Collection[uuid.UUID]
) -> tuple[list[str], int]:
    """The names that Claude can receive because of this, as they would be sent.

    Only one movement of each shop is looked at, and if its name cannot leave, nothing
    is asked. So, as soon as one of them starts or stops counting, any other can be the
    chosen one, also of another user: then the list has the name that this one knows.
    Also returns how many shops of the statement cannot be asked about.
    """
    after = await find_questions(db, Transaction.user_id == m.user_id)
    changed = {
        key
        for questions, others in ((before, after), (after, before))
        for id_, (key, question) in questions.items()
        if others.get(id_) != (key, question)
    }
    found = {(q.name, key) for key, q in after.values() if q and key in changed}
    names = {name for name, _ in found}
    for batch in batched(sorted(changed), 500):
        theirs = await find_questions(
            db, Transaction.user_id != m.user_id, Transaction.merchant_key.in_(batch)
        )
        found |= {(key, key) for key, q in theirs.values() if q and q.name not in names}
    keys = {key for id_, (key, _) in after.items() if id_ in ids}
    return [name for name, _ in sorted(found)], len(keys - {key for _, key in found})


def _seal(m: Measurement, recovery: Recovery, body: str, after: _Snapshot) -> str:
    """The code: all that the list shows, and the ids that it does not."""
    matching = recovery.matching
    rows = [
        [v for k, v in after.movements[id_]._mapping.items() if k not in _CLOCKS]
        for _, id_ in sorted(recovery.ids.items())
    ]
    parts = [
        {**asdict(m), "hidden_ids": sorted(m.hidden_ids)},
        body,
        rows,
        [(h.movement.id, h.reason, h.kept and h.kept.id) for h in matching.hidden],
        [each.id for each in matching.later],
        [
            (r.later.id, sorted(str(getattr(p, "id", p)) for p in r.possible_matches))
            for r in matching.review
        ],
        *(
            sorted(map(str, links))
            for links in (
                recovery.transfers_added,
                recovery.transfers_removed,
                recovery.refunds_added,
                recovery.refunds_removed,
            )
        ),
    ]
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


async def _recover(
    db: AsyncSession, scope: _Scope, m: Measurement, source: str, reviewed: int
) -> tuple[Recovery, str]:
    """Do everything except for saving it. Returns the list and its code."""
    active = _check_accounts(scope, m)
    statement = read_statement(
        io.StringIO(source, newline=""),
        currency=active.currency,
        expected_rows=m.rows,
        closing=m.closing,
    )
    movements = await _load_movements(db, m)
    baseline = _baseline(movements, m)
    try:
        matching = match_statement(statement, movements, baseline, reviewed=reviewed)
        to_review = False
    except ReviewRequired as error:
        # Everything else is right, so the list can be complete.
        matching = match_statement(
            statement, movements, baseline, reviewed=len(error.review)
        )
        to_review = True
    recovery = Recovery(statement=statement, matching=matching, to_review=to_review)
    recovered = [pair.movement.id for pair in matching.recover]
    await _check_links(db, recovered)

    before = await _snapshot(db, m.user_id)
    figures = await _figures(db, scope.user)
    questions = await find_questions(db, Transaction.user_id == m.user_id)
    ids = await _bring(db, scope, m, recovery)
    await _categorise(db, m, ids)
    await match_transfers(db, m.user_id)
    await match_refunds(db, m.user_id)
    after = await _snapshot(db, m.user_id)

    _check_others(before, after, ids)
    _check_recovered(before, after, recovered)
    _check_days(statement, after, m)
    if await _read_state(db, m) != "applied":
        raise ChecksError("No se ha recuperado o creado todo.")
    if await _figures(db, scope.user) != figures:
        raise ChecksError("Cambiarían el saldo, el patrimonio o los objetivos.")

    rows = (
        await db.scalars(
            select(Transaction)
            .where(Transaction.id.in_(ids))
            .order_by(Transaction.date, Transaction.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    in_transfer = {
        id_
        for link in after.transfers
        if link.status == "active"
        for id_ in (link.outflow_id, link.inflow_id)
        if id_
    }
    gaps = [
        row
        for row in rows
        if row.category_id is None and not is_by_hand(row) and row.id not in in_transfer
    ]
    recovery.ids = {
        **{
            p.row.number: p.movement.id
            for p in (*matching.originals, *matching.recover)
        },
        **{row.number: m.id_of(row.number) for row in matching.create},
    }
    recovery.movements = after.movements
    recovery.banks = {id_: scope.bank_of(id_) for id_ in scope.accounts}
    recovery.categories = {
        each.id: each.display_name
        for each in await db.scalars(
            select(Category).where(
                or_(Category.user_id.is_(None), Category.user_id == m.user_id)
            )
        )
    }
    recovery.transfers_added = after.transfers - before.transfers
    recovery.transfers_removed = before.transfers - after.transfers
    recovery.refunds_added = after.refunds - before.refunds
    recovery.refunds_removed = before.refunds - after.refunds
    recovery.in_transfer = in_transfer
    recovery.own = _own_transfers(scope, m, rows, in_transfer)
    recovery.shops, recovery.unsendable = await _ask_about(db, m, questions, ids)
    recovery.gaps = len(gaps)
    recovery.gaps_without_shop = Counter(
        party.type
        for party in await read_merchants([row for row in gaps if not row.merchant_key])
    )
    body = render_recovery(recovery)
    return recovery, _seal(m, recovery, body, after)


# ── Undo ──────────────────────────────────────────────────────────────────────


async def _take_back(db: AsyncSession, scope: _Scope, m: Measurement) -> str:
    """Leave it as it was for the user. Categories and decisions stay as they are."""
    _check_accounts(scope, m)
    before = await _snapshot(db, m.user_id)
    imported = {
        id_: row
        for id_, row in before.movements.items()
        if row.account_id == m.active_id and row.original_account_id is not None
    }
    if any(row.original_account_id not in m.hidden_ids for row in imported.values()):
        raise StateError("Hay un movimiento de otra importación.")
    # First of all. Once a half is hidden, Wallo does not look at the transfer again and
    # the other half would never count.
    await db.execute(
        delete(Transfer).where(
            Transfer.user_id == m.user_id,
            Transfer.status == "active",
            Transfer.reason != "manual",
            or_(Transfer.outflow_id.in_(imported), Transfer.inflow_id.in_(imported)),
        )
    )
    recovered = [
        id_ for id_, row in imported.items() if row.original_status is not None
    ]
    await _move(
        db,
        recovered,
        account_id=Transaction.original_account_id,
        original_account_id=None,
        status=Transaction.original_status,
        original_status=None,
    )
    # These keep their mark: it says that they come from a statement.
    await _move(
        db,
        imported.keys() - set(recovered),
        account_id=Transaction.original_account_id,
    )
    # Without the statement they are like any other that the bank has sent.
    held = await _held(db, m)
    await _add(db, m, held)
    await match_transfers(db, m.user_id)
    await match_refunds(db, m.user_id)
    after = await _snapshot(db, m.user_id)
    _check_others(before, after, {*imported, *held})
    if await _read_state(db, m) != ("undone" if m.created else "absent"):
        raise ChecksError("No se ha deshecho todo.")
    kept = [
        link
        for link in after.transfers
        if link.status == "active"
        and link.reason == "manual"
        and {link.outflow_id, link.inflow_id} & imported.keys()
    ]
    return render_undo(
        movements=after.movements,
        banks={id_: scope.bank_of(id_) for id_ in scope.accounts},
        removed=before.transfers - after.transfers,
        added=after.transfers - before.transfers,
        kept=kept,
        shown=len(held),
    )


# ── What a sync did not add ───────────────────────────────────────────────────


async def _held(db: AsyncSession, m: Measurement) -> list[uuid.UUID]:
    found = await db.scalars(
        select(Transaction.id)
        .where(Transaction.user_id == m.user_id, is_held(m.active_id))
        .order_by(Transaction.id)
    )
    return list(found)


async def _count_waiting(db: AsyncSession, m: Measurement) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(Transaction)
            .where(
                Transaction.user_id == m.user_id,
                is_held(m.active_id),
                Transaction.original_status.is_(None),
                Transaction.status.not_in(CANCELLED),
            )
        )
        or 0
    )


async def _add(db: AsyncSession, m: Measurement, ids: list[uuid.UUID]) -> None:
    """Leave them as the sync would have stored them."""
    await _move(
        db, ids, account_id=m.active_id, original_account_id=None, original_status=None
    )
    await _categorise(db, m, ids)


async def _read_doubts(
    db: AsyncSession, m: Measurement, statement: Statement
) -> list[Doubtful]:
    """Those to decide and then the copies, with all that can help to tell."""
    rows = (
        await db.scalars(
            select(Transaction)
            .where(
                Transaction.user_id == m.user_id,
                or_(Transaction.account_id == m.active_id, is_held(m.active_id)),
            )
            .order_by(Transaction.date, Transaction.amount, Transaction.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    shown = [row for row in rows if row.account_id == m.active_id]
    last = max(row.date for row in statement.rows)
    first = min(row.date for row in statement.rows)

    def read(row: Transaction) -> Doubtful:
        def is_near(other: Transaction | Row) -> bool:
            days = abs((other.date - row.date).days)
            return other.amount == row.amount and days <= _NEAR_DAYS

        alike = []
        for other in shown:
            reasons = [
                reason
                for reason, is_so in (
                    (
                        "misma referencia del banco",
                        row.entry_reference
                        and row.entry_reference == other.entry_reference,
                    ),
                    (
                        "misma fecha valor",
                        row.value_date is not None
                        and (row.value_date, row.amount)
                        == (other.value_date, other.amount),
                    ),
                    ("mismo importe", is_near(other)),
                )
                if is_so
            ]
            if reasons:
                alike.append((other, ", ".join(reasons)))
        return Doubtful(
            row,
            alike,
            sum(map(is_near, statement.rows)) if first <= row.date <= last else None,
            sum(map(is_near, shown)),
        )

    held = [row for row in rows if row.account_id != m.active_id]
    return [
        read(row)
        for row in sorted(held, key=lambda row: row.original_status is not None)
        if stored_status(row) not in CANCELLED
    ]


def _count_doubts(doubts: Iterable[Doubtful]) -> dict[str, int]:
    copies = Counter(each.is_copy for each in doubts)
    return {"doubts": copies[False], "copies": copies[True]}


async def _decide(
    db: AsyncSession,
    m: Measurement,
    doubts: Sequence[Doubtful],
    added: Collection[int],
    copies: Collection[int],
) -> None:
    """The numbers are those of the list, which begins with one."""
    chosen = [*added, *copies]
    if (
        not chosen
        or len(set(chosen)) != len(chosen)
        or not {*chosen} <= {*range(1, len(doubts) + 1)}
    ):
        raise ChoiceError("Esos números no son de la lista, o están repetidos.")
    to_add = [doubts[n - 1].movement for n in sorted(added)]
    if any(stored_status(row) != "BOOK" for row in to_add):
        raise ChoiceError("Un pago sin confirmar todavía no se puede añadir.")
    before = await _snapshot(db, m.user_id)
    await _add(db, m, [row.id for row in to_add])
    await _move(
        db,
        [doubts[n - 1].movement.id for n in copies],
        original_status=Transaction.status,
    )
    await match_transfers(db, m.user_id)
    await match_refunds(db, m.user_id)
    after = await _snapshot(db, m.user_id)
    _check_others(before, after, {doubts[n - 1].movement.id for n in chosen})
    if await _read_state(db, m) != "applied":
        raise ChecksError("El extracto ya no estaría aplicado.")


def _seal_doubts(m: Measurement, doubts: Iterable[Doubtful]) -> str:
    """The code: every payment of the list, in its order, and what it looks like."""
    columns = [c for c in Transaction.__table__.columns.keys() if c not in _CLOCKS]
    parts = [
        m.sha256,
        *(
            (
                # One of them is not called like its column: see the model.
                [str(getattr(d.movement, c, None)) for c in columns],
                [(str(row.id), reasons) for row, reasons in d.alike],
                d.in_statement,
                d.in_wallo,
            )
            for d in doubts
        ),
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


async def _look_at_doubts(
    db: AsyncSession,
    scope: _Scope,
    m: Measurement,
    source: str,
    code: str | None,
    choice: tuple[Collection[int], Collection[int]] | None,
) -> Answer:
    """List them or, with a ``choice``, decide them. It does not commit."""
    active = _check_accounts(scope, m)
    statement = read_statement(
        io.StringIO(source, newline=""),
        currency=active.currency,
        expected_rows=m.rows,
        closing=m.closing,
    )
    doubts = await _read_doubts(db, m, statement)
    seal = _seal_doubts(m, doubts)
    if choice is None:
        html = render_doubts(doubts, "No se ha cambiado nada.")
        return Answer(html, _count_doubts(doubts), code=seal if doubts else None)
    if seal != code:
        html = render_doubts(
            doubts, "No se ha guardado nada. La lista ya no es la que se miró."
        )
        return Answer(html, _count_doubts(doubts), stopped=StaleError.code)
    await _decide(db, m, doubts, *choice)
    doubts = await _read_doubts(db, m, statement)
    html = render_doubts(doubts, "Guardado. Esto es lo que queda apartado.")
    return Answer(html, _count_doubts(doubts), state="decided")


# ── The actions ───────────────────────────────────────────────────────────────


_NOTICES = {
    "absent": "El extracto no está aplicado.",
    "applied": "El extracto está aplicado.",
    "undone": "El extracto está deshecho.",
}


def _records(source: str) -> list[list[str]]:
    """The lines of the file, to show those that stop it, also if they are wrong."""
    records: list[list[str]] = []
    with suppress(csv.Error):
        records.extend(csv.reader(io.StringIO(source, newline="")))
    return records[1:]


async def run(
    sessions: Sessions,
    action: Action,
    m: Measurement,
    source: str = "",
    *,
    code: str | None = None,
    reviewed: int = 0,
    added: Collection[int] = (),
    copies: Collection[int] = (),
    redis: Any | None = None,
) -> Answer:
    """Do it and answer, always after the transaction has ended."""
    choice = (added, copies) if action == "decide" else None
    try:
        try:
            return await _run(
                sessions, action, m, source, code, reviewed, choice, redis
            )
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) not in _BUSY:
                raise
            if action == "status":
                return Answer(
                    render_notice("Hay una operación en curso."), state="running"
                )
            raise BusyError("Otra operación tiene ocupados los movimientos.") from None
    except StatementError as error:
        return Answer(render_stop(error, _records(source)), stopped=error.code)


async def _run(
    sessions: Sessions,
    action: Action,
    m: Measurement,
    source: str,
    code: str | None,
    reviewed: int,
    choice: tuple[Collection[int], Collection[int]] | None,
    redis: Any | None,
) -> Answer:
    # Leaving the block rolls back whatever has not been committed.
    async with sessions(autoflush=False) as db:
        scope = await _lock(db, m)
        if action != "status":
            await _check_holders(db, m)
        state = await _read_state(db, m)
        if action == "status":
            if is_another_running():
                return Answer(
                    render_notice("Hay una operación en curso."), state="running"
                )
            waiting = await _count_waiting(db, m)
            return Answer(
                render_notice(_NOTICES[state]),
                {"doubts": waiting} if waiting else {},
                state=state,
            )
        if (state == "applied") == (action in ("preview", "apply")):
            return Answer(
                render_notice(f"{_NOTICES[state]} No se ha cambiado nada."),
                state=state if action in ("preview", "doubts") else "unchanged",
            )
        if action in ("doubts", "decide"):
            answer = await _look_at_doubts(db, scope, m, source, code, choice)
            if answer.state == "decided":
                await commit_and_invalidate_dashboard(db, redis, m.user_id)
            return answer
        if action == "undo":
            html = await _take_back(db, scope, m)
            await commit_and_invalidate_dashboard(db, redis, m.user_id)
            counts = {"booked": m.booked, "pending": m.pending, "created": m.created}
            return Answer(html, counts, state="undone")

        recovery, seal = await _recover(db, scope, m, source, reviewed)
        counts = recovery.counts
        if recovery.to_review:
            warning = (
                "No se ha guardado nada. Movimientos posteriores por revisar: "
                f"{counts['review']}. Has indicado {reviewed}."
            )
            html = render_recovery(recovery, warning)
            return Answer(html, counts, stopped=ReviewRequired.code)
        if action == "preview":
            html = render_recovery(recovery, "Vista previa. No se ha guardado nada.")
            return Answer(html, counts, code=seal)
        if seal != code:
            warning = (
                "No se ha guardado nada. La lista ya no es la que se aprobó: repite la "
                "vista previa."
            )
            html = render_recovery(recovery, warning)
            return Answer(html, counts, stopped=StaleError.code)
        html = render_recovery(recovery, "Aplicado.")
        await commit_and_invalidate_dashboard(db, redis, m.user_id)
        return Answer(html, counts, state="applied")


# ── Command ───────────────────────────────────────────────────────────────────


def _moment(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError
    return moment


def _money(value: str) -> Decimal:
    try:
        return Decimal(value)
    except InvalidOperation:
        raise ValueError from None


def _hash(value: str) -> str:
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError
    return value


def _numbers(value: str) -> tuple[int, ...]:
    return tuple(map(int, value.split(",")))


class _PrivateParser(argparse.ArgumentParser):
    """The usual one writes the value that is wrong."""

    def error(self, message: str) -> NoReturn:
        del message
        raise ValueError


def parse_options(action: Action, given: Sequence[str]) -> argparse.Namespace:
    """Raises ValueError, without saying what was wrong: it could be the balance."""
    parser = _PrivateParser(add_help=False, allow_abbrev=False)
    for name, kind, what in (
        ("--sha256", _hash, "huella del archivo"),
        ("--usuario", uuid.UUID, "identificador del usuario"),
        ("--cuenta", uuid.UUID, "cuenta que se ve ahora"),
        ("--visible-desde", date.fromisoformat, "primer día de esa cuenta"),
        ("--medido", _moment, "cuándo se midió, con su zona horaria"),
        ("--filas", int, "filas del extracto"),
        ("--cierre", _money, "último saldo"),
        ("--originales", int, "visibles al medir"),
        ("--huella-originales", _hash, "huella de sus identificadores"),
        ("--confirmados", int, "ocultos confirmados que se recuperan"),
        ("--sin-confirmar", int, "ocultos sin confirmar que se recuperan"),
        ("--nuevos", int, "filas que se crean"),
        ("--otro-texto", int, "pendientes ocultos que siguen así por su texto"),
    ):
        parser.add_argument(name, required=True, type=kind, help=what)
    parser.add_argument(
        "--ocultas", required=True, nargs="+", type=uuid.UUID, help="cuentas de origen"
    )
    parser.add_argument("--codigo", type=_hash, help="el de la vista previa, con apply")
    parser.add_argument("--revisados", type=int, default=0, help="altas ya revisadas")
    parser.add_argument("--altas", type=_numbers, default=(), help="son otros pagos")
    parser.add_argument("--copias", type=_numbers, default=(), help="ya estaban")
    options = parser.parse_args(given)
    names = [each.split("=")[0] for each in given if each.startswith("--")]
    if len(set(names)) != len(names):
        raise ValueError  # Only the last one would count.
    for name, actions in (
        ("--revisados", ("preview", "apply")),
        ("--altas", ("decide",)),
        ("--copias", ("decide",)),
    ):
        if name in names and action not in actions:
            raise ValueError
    if (action in ("apply", "decide")) != (options.codigo is not None):
        raise ValueError
    return options


def read_measurement(options: argparse.Namespace) -> Measurement:
    return Measurement(
        sha256=options.sha256,
        user_id=options.usuario,
        active_id=options.cuenta,
        hidden_ids=frozenset(options.ocultas),
        visible_from=options.visible_desde,
        measured_at=options.medido,
        rows=options.filas,
        closing=options.cierre,
        originals=options.originales,
        originals_sha256=options.huella_originales,
        booked=options.confirmados,
        pending=options.sin_confirmar,
        created=options.nuevos,
        other_text=options.otro_texto,
    )


async def _main(action: Action, options: argparse.Namespace, source: str) -> str:
    from redis.asyncio import Redis

    redis = Redis.from_url(settings.redis_url, socket_connect_timeout=1)
    try:
        answer = await run(
            AsyncSessionLocal,
            action,
            read_measurement(options),
            source,
            code=options.codigo,
            reviewed=options.revisados,
            added=options.altas,
            copies=options.copias,
            redis=redis,
        )
    finally:
        await redis.aclose()
        await engine.dispose()
    return answer.as_json()


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.banking.recovery",
        description="Trae a Wallo un extracto de Santander, después de mirarlo. Se "
        "lanza con tools/extracto/santander.sh, que le pasa lo demás por su entrada.",
    )
    parser.add_argument("action", choices=get_args(Action))
    action: Action = parser.parse_args().action
    # Whatever a log or a traceback says could have data of the bank.
    logging.disable(logging.CRITICAL)
    try:
        header, _, source = sys.stdin.buffer.read().decode("utf-8").partition("\n")
        options = parse_options(action, json.loads(header))
        answer = asyncio.run(_main(action, options, source))
    except Exception as error:
        print(f"Failed: {type(error).__name__}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(answer.encode())
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
