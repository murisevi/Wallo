"""Regression tests for the batched deduplication in ``store_transactions``.

Sessions use ``autoflush=False``, as in
production, so rows added during a sync are invisible to later queries.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterator
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.transactions.models import Transaction
from app.transactions.service import store_transactions
from tests.conftest import engine_test

DAY = "2026-03-04"


@pytest.fixture(autouse=True)
def isolate_sync() -> Iterator[None]:
    """Keep categorisation out of these tests."""
    with patch("app.transactions.service.categorize_batch", new=AsyncMock()):
        yield


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSession(
        engine_test, expire_on_commit=False, autoflush=False
    ) as session:
        yield session


def make_account() -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(), user_id=uuid.uuid4(), currency="EUR", external_uid="fake"
    )


def raw_txn(
    ref: str | None = None,
    amount: str = "12.96",
    day: str = DAY,
    description: str | None = "Cafe",
    indicator: str = "DBIT",
) -> dict[str, Any]:
    return {
        "entry_reference": ref,
        "amount": Decimal(amount),
        "booking_date": day,
        "credit_debit_indicator": indicator,
        "status": "BOOK",
        "remittance_information": description,
    }


async def sync(db: AsyncSession, account: Any, rows: list[dict[str, Any]]) -> int:
    result = await store_transactions(db, account, rows)
    await db.commit()
    db.expunge_all()
    return result.inserted


async def stored_refs(db: AsyncSession, account: Any) -> list[str | None]:
    result = await db.execute(
        select(Transaction.entry_reference).where(Transaction.account_id == account.id)
    )
    return sorted(result.scalars(), key=lambda ref: ref or "")


async def test_accounts_do_not_share_references_or_fingerprints(
    db: AsyncSession,
) -> None:
    first, second = make_account(), make_account()
    rows = [raw_txn("ref-1"), raw_txn(None, amount="5.00")]

    assert await sync(db, first, rows) == 2
    assert await sync(db, second, rows) == 2
    assert await stored_refs(db, first) == [None, "ref-1"]
    assert await stored_refs(db, second) == [None, "ref-1"]


async def test_backfill_does_not_touch_another_account(db: AsyncSession) -> None:
    first, second = make_account(), make_account()
    await sync(db, first, [raw_txn(None)])

    assert await sync(db, second, [raw_txn("ref-1")]) == 1
    assert await stored_refs(db, first) == [None]


async def test_distinct_references_with_same_fingerprint_are_kept(
    db: AsyncSession,
) -> None:
    account = make_account()
    rows = [raw_txn("ref-1"), raw_txn("ref-2")]

    assert await sync(db, account, rows) == 2
    assert await sync(db, account, [*rows, raw_txn("ref-3")]) == 1
    assert await stored_refs(db, account) == ["ref-1", "ref-2", "ref-3"]


@pytest.mark.parametrize("description", ["Cafe", None])
async def test_late_reference_backfills_orphan_once(
    db: AsyncSession, description: str | None
) -> None:
    account = make_account()
    await sync(db, account, [raw_txn(None, description=description)])

    rows = [
        raw_txn("ref-1", description=description),
        raw_txn("ref-2", description=description),
    ]
    assert await sync(db, account, rows) == 1
    assert await stored_refs(db, account) == ["ref-1", "ref-2"]
    assert await sync(db, account, rows) == 0


@pytest.mark.parametrize(
    "changed",
    [
        {"amount": "12.97"},
        {"day": "2026-03-05"},
        {"description": None},
        {"description": "Otro"},
        {"indicator": "CRDT"},
    ],
)
async def test_every_fingerprint_field_counts(
    db: AsyncSession, changed: dict[str, Any]
) -> None:
    account = make_account()
    await sync(db, account, [raw_txn(None)])

    assert await sync(db, account, [raw_txn(None)]) == 0
    assert await sync(db, account, [raw_txn(None, **changed)]) == 1


async def test_repeated_reference_in_one_response_is_stored_once(
    db: AsyncSession,
) -> None:
    account = make_account()
    # The reference identifies the transaction even if its text differs.
    rows = [raw_txn("ref-1"), raw_txn("ref-1"), raw_txn("ref-1", description="Cafe 2")]

    assert await sync(db, account, rows) == 1
    assert await stored_refs(db, account) == ["ref-1"]
    assert await sync(db, account, rows) == 0


@pytest.mark.parametrize("reverse", [False, True], ids=["in-order", "reversed"])
async def test_a_contradictory_reference_is_not_stored_nor_takes_the_place_of_others(
    db: AsyncSession, reverse: bool
) -> None:
    """Which of the two amounts is right cannot depend on the order of the answer."""
    account = make_account()
    await sync(db, account, [raw_txn(None)])
    rows = [raw_txn("ref-1"), raw_txn("ref-1", amount="1.00"), raw_txn("ref-2")]

    result = await store_transactions(db, account, rows[::-1] if reverse else rows)
    await db.commit()

    # ref-2 takes the row without a reference, which ref-1 could also have taken.
    assert (result.inserted, result.updated, result.conflicts) == (0, 1, 1)
    assert result.complete
    assert await stored_refs(db, account) == ["ref-2"]


async def test_identical_payments_without_reference_are_all_kept(
    db: AsyncSession,
) -> None:
    """Two equal coffees on one day are two payments, however often we sync."""
    account = make_account()
    coffee = raw_txn(None)

    assert await sync(db, account, [coffee, coffee]) == 2
    assert await sync(db, account, [coffee, coffee]) == 0
    assert await sync(db, account, [coffee, coffee, coffee]) == 1
    assert await sync(db, account, [coffee]) == 0
    assert await sync(db, account, []) == 0
    assert await sync(db, account, [coffee, coffee, coffee]) == 0
    assert await stored_refs(db, account) == [None, None, None]


async def test_late_references_backfill_each_identical_payment_once(
    db: AsyncSession,
) -> None:
    account = make_account()
    await sync(db, account, [raw_txn(None), raw_txn(None)])

    # A repeated reference must not use up the second payment.
    assert await sync(db, account, [raw_txn("ref-1"), raw_txn("ref-1")]) == 0
    assert await stored_refs(db, account) == [None, "ref-1"]
    assert await sync(db, account, [raw_txn("ref-1"), raw_txn("ref-2")]) == 0
    assert await stored_refs(db, account) == ["ref-1", "ref-2"]
    assert await sync(db, account, [raw_txn("ref-2"), raw_txn("ref-3")]) == 1
    assert await stored_refs(db, account) == ["ref-1", "ref-2", "ref-3"]


@pytest.mark.parametrize(
    ("stored", "incoming", "expected"),
    [
        ([], [None, "ref-1"], [None, "ref-1"]),
        ([None], [None, "ref-1"], [None, "ref-1"]),
        ([None, None], [None, "ref-1"], [None, "ref-1"]),
        ([None, None], [None, "ref-1", "ref-2"], [None, "ref-1", "ref-2"]),
        # ref-1 is matched by its own row, so it cannot also cover the other one.
        (["ref-1"], [None, "ref-1"], [None, "ref-1"]),
        # The bank may omit a reference that it sent before.
        (["ref-1"], [None], ["ref-1"]),
        (["ref-1", "ref-2"], [None, "ref-1"], ["ref-1", "ref-2"]),
        (["ref-1"], [None, None], [None, "ref-1"]),
    ],
)
@pytest.mark.parametrize("reverse", [False, True], ids=["in-order", "reversed"])
async def test_mixed_references_match_one_to_one(
    db: AsyncSession,
    stored: list[str | None],
    incoming: list[str | None],
    expected: list[str | None],
    reverse: bool,
) -> None:
    account = make_account()
    await sync(db, account, [raw_txn(ref) for ref in stored])
    rows = [raw_txn(ref) for ref in (reversed(incoming) if reverse else incoming)]

    assert await sync(db, account, rows) == len(expected) - len(stored)
    assert await stored_refs(db, account) == expected
    assert await sync(db, account, rows) == 0


async def test_known_reference_with_changed_content_does_not_hide_a_payment(
    db: AsyncSession,
) -> None:
    """ref-1 now arrives with another text, but still owns its stored row."""
    account = make_account()
    await sync(db, account, [raw_txn("ref-1")])

    rows = [raw_txn("ref-1", description="Cafe Sol"), raw_txn(None)]
    assert await sync(db, account, rows) == 1
    assert await stored_refs(db, account) == [None, "ref-1"]
    assert await sync(db, account, rows) == 0


async def test_identical_payments_are_counted_per_account(db: AsyncSession) -> None:
    first, second = make_account(), make_account()
    await sync(db, first, [raw_txn(None), raw_txn(None)])

    assert await sync(db, second, [raw_txn(None)]) == 1
    assert await sync(db, second, [raw_txn("ref-1"), raw_txn("ref-2")]) == 1
    assert await stored_refs(db, first) == [None, None]
    assert await stored_refs(db, second) == ["ref-1", "ref-2"]


@pytest.mark.parametrize("ref", [None, "ref-1"])
async def test_amounts_are_compared_with_column_precision(
    db: AsyncSession, ref: str | None
) -> None:
    """The column keeps two decimals, so 12.965 is stored as 12.97."""
    account = make_account()
    await sync(db, account, [raw_txn(None, amount="12.965")])

    assert await sync(db, account, [raw_txn(ref, amount="12.965")]) == 0
    assert await stored_refs(db, account) == [ref]


async def test_existing_duplicate_rows_do_not_break_sync(db: AsyncSession) -> None:
    """Rows duplicated by earlier versions used to raise MultipleResultsFound."""
    account = make_account()
    for ref in ("ref-1", "ref-1", None, None):
        db.add(
            Transaction(
                account_id=account.id,
                user_id=account.user_id,
                entry_reference=ref,
                amount=Decimal("-12.96"),
                date=date.fromisoformat(DAY),
                description="Cafe",
                credit_debit_indicator="DBIT",
            )
        )
    await db.commit()

    assert await sync(db, account, [raw_txn("ref-1"), raw_txn(None)]) == 0


async def test_large_sync_uses_few_bounded_queries(db: AsyncSession) -> None:
    """1,200 rows span several lookup batches with repeated dates and amounts."""
    account = make_account()
    orphans = [
        raw_txn(None, amount=f"{1 + i % 40}.00", day=f"2026-03-{1 + i // 40:02d}")
        for i in range(1200)
    ]
    assert await sync(db, account, orphans) == 1200

    statements: list[str] = []

    def record(_conn: Any, _cur: Any, sql: str, *_args: Any) -> None:
        if sql.startswith("SELECT"):
            statements.append(sql)

    with_refs = [{**row, "entry_reference": f"r{i}"} for i, row in enumerate(orphans)]
    event.listen(engine_test.sync_engine, "before_cursor_execute", record)
    try:
        assert await sync(db, account, orphans) == 0
        assert await sync(db, account, with_refs) == 0  # all backfilled
        assert await sync(db, account, with_refs) == 0  # all known
    finally:
        event.remove(engine_test.sync_engine, "before_cursor_execute", record)

    # References, fingerprints, what points to those rows and two about the account:
    # before and after locking them. The second time, only the first two.
    # One extra grouped lookup per answer, independent of the number of imports.
    assert sum("original_account_id IS NOT NULL" in sql for sql in statements) == 3
    assert len(statements) == 2 * (3 + 3 + 3 + 2) + 3 + (3 + 3) + 3
    assert sum(" IN (" not in sql for sql in statements) == 2 * 2 + 3
    movements = [sql for sql in statements if "FROM transactions" in sql]
    assert len(movements) == len(statements) - 2 * 3
    assert all("account_id = ?" in sql for sql in movements)
    assert len(set(await stored_refs(db, account))) == 1200


async def test_empty_response_only_looks_for_what_waits(db: AsyncSession) -> None:
    """What could be of a statement still waits, whatever the bank sends."""
    account = make_account()
    no_amount = {**raw_txn(None), "amount": None}

    with patch.object(db, "execute", wraps=db.execute) as execute:
        for lot in ([], [no_amount]):
            execute.reset_mock()
            assert await sync(db, account, lot) == 0
            [call] = execute.await_args_list
            assert "original_account_id IS NOT NULL" in str(call.args[0])


async def test_failures_leave_stored_rows_unchanged(db: AsyncSession) -> None:
    account = make_account()
    await sync(db, account, [raw_txn(None)])

    execute = db.execute
    calls = 0

    async def fail_second(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OperationalError("SELECT", {}, Exception("connection lost"))
        return await execute(*args, **kwargs)

    with (
        patch.object(db, "execute", new=fail_second),
        pytest.raises(OperationalError),
    ):
        await sync(db, account, [raw_txn("ref-1"), raw_txn("ref-2")])

    # The caller logs the error and still commits the session.
    await db.commit()
    assert await stored_refs(db, account) == [None]


async def test_blank_entry_reference_falls_back_to_fingerprint(
    db: AsyncSession,
) -> None:
    """Empty or whitespace-only references must behave like NULL, never drop rows."""
    account = make_account()
    rows = [
        raw_txn("", amount="5.00", description="Coffee A"),
        raw_txn("   ", amount="6.00", description="Coffee B"),
    ]
    assert await sync(db, account, rows) == 2
    assert await sync(db, account, rows) == 0
    assert await stored_refs(db, account) == [None, None]


async def test_mid_sync_failure_rolls_back_partial_writes_and_backfills(
    db: AsyncSession,
) -> None:
    """Error after flush/backfill must roll back via savepoint, keeping prior rows."""
    account = make_account()
    assert await sync(db, account, [raw_txn(None, amount="10.00")]) == 1
    await db.commit()

    rows = [raw_txn("late-ref", amount="10.00"), raw_txn("new-ref", amount="25.00")]
    with (
        patch(
            "app.transactions.service.categorize_batch",
            new=AsyncMock(side_effect=RuntimeError("categorizer failed")),
        ),
        pytest.raises(RuntimeError, match="categorizer failed"),
    ):
        await store_transactions(db, account, rows)

    # Outer session remains healthy and contains neither the new row nor the backfill.
    await db.commit()
    assert await stored_refs(db, account) == [None]


async def test_fingerprint_lookup_uses_tuple_in_not_cartesian(
    db: AsyncSession,
) -> None:
    """_find_fingerprint_candidates must not fetch cross-matched (date, amount) rows."""
    from app.transactions.service import _find_fingerprint_candidates

    account = make_account()
    # Store (day1, -10.00) and (day2, -20.00), plus cross-pair (day1, -20.00).
    await sync(
        db,
        account,
        [
            raw_txn("r1", day="2026-03-01", amount="10.00"),
            raw_txn("r2", day="2026-03-02", amount="20.00"),
            raw_txn("r-cross", day="2026-03-01", amount="20.00"),
        ],
    )
    await db.commit()

    candidates = await _find_fingerprint_candidates(
        db,
        account,
        {
            (date(2026, 3, 1), Decimal("-10.00"), "DBIT", "Cafe", "EUR"),
            (date(2026, 3, 2), Decimal("-20.00"), "DBIT", "Cafe", "EUR"),
        },
    )
    assert {c.entry_reference for c in candidates} == {"r1", "r2"}
