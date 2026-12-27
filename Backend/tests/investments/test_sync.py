"""Tests for the background sync of the Flex statements."""

import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.config import settings
from app.core.crypto import encrypt_secret
from app.investments import metrics, service, sync
from app.investments.demo import DemoFlexClient, build_demo_statement
from app.investments.exceptions import error_for_code
from app.investments.flex_parser import ParsedStatement, parse_statement
from app.investments.models import (
    BrokerConnection,
    InvestmentAccount,
    InvestmentCashMovement,
    InvestmentDividendAccrual,
    InvestmentFxRate,
    InvestmentNavSnapshot,
    InvestmentPosition,
    InvestmentTrade,
)
from app.investments.portfolio import Need, load_book
from app.investments.schemas import InvestmentConnectionUpdate
from app.investments.sync import (
    claim_sync,
    latest_window,
    needs_sync,
    older_windows,
    previous_business_day,
    run_sync,
    store_window,
)
from tests.conftest import TestSessionLocal
from tests.investments.factories import TEST_KEY, TEST_TOKEN, add_connection, add_user

FIXTURE = (Path(__file__).parent / "fixtures" / "statement.xml").read_bytes()
NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)  # Saturday

# What a first load asks for on that day. The demo account opened on 2024-01-02.
LATEST = (date(2025, 12, 26), date(2026, 12, 25))
OLDER = (date(2024, 12, 26), date(2025, 12, 25))
OLDEST = (date(2024, 1, 2), date(2024, 12, 25))

Window = tuple[date, date]


# ── Dates ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("today", [date(2026, 12, 26), date(2026, 12, 27)])
def test_latest_window_ends_on_a_business_day(today: date) -> None:
    assert latest_window(today) == (date(2025, 12, 26), date(2026, 12, 25))


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2026, 12, 28), date(2026, 12, 25)),  # Monday → Friday
        (date(2026, 12, 29), date(2026, 12, 28)),
    ],
)
def test_previous_business_day_is_never_today(today: date, expected: date) -> None:
    assert previous_business_day(today) == expected


def test_older_windows_do_not_overlap() -> None:
    assert older_windows(date(2025, 12, 26), date(2024, 1, 10), date(2021, 12, 26)) == [
        (date(2024, 12, 26), date(2025, 12, 25)),
        (date(2024, 1, 10), date(2024, 12, 25)),
    ]


def test_older_windows_stop_at_the_oldest_date() -> None:
    windows = older_windows(date(2025, 12, 26), None, date(2024, 6, 1))
    assert windows[-1][0] == date(2024, 6, 1)


def test_no_older_windows_for_a_recent_account() -> None:
    assert older_windows(date(2025, 12, 26), date(2026, 3, 1), date(2021, 1, 1)) == []


# ── When to sync ──────────────────────────────────────────────────────────────


def _synced(last_report_date: date | None, hours_ago: float, **values: Any) -> Any:
    at = NOW - timedelta(hours=hours_ago)
    return BrokerConnection(
        **{
            "status": "active",
            "sync_status": "idle",
            "last_report_date": last_report_date,
            "last_synced_at": at,
            "sync_started_at": at,
            **values,
        }
    )


@pytest.mark.parametrize(("hours_ago", "expected"), [(2, False), (7, True)])
def test_needs_sync_is_throttled_on_holidays(hours_ago: float, expected: bool) -> None:
    # The last business day is missing: it may be a holiday.
    assert needs_sync(_synced(date(2026, 12, 24), hours_ago), NOW) is expected


def test_no_sync_needed_with_the_last_day() -> None:
    assert not needs_sync(_synced(date(2026, 12, 25), 24), NOW)


def test_new_connection_needs_sync() -> None:
    new = _synced(None, 0, last_synced_at=None, sync_started_at=None)
    assert needs_sync(new, NOW)


def test_failed_attempt_is_also_throttled() -> None:
    assert not needs_sync(_synced(None, 2, last_synced_at=None), NOW)


def test_rejected_credentials_are_not_retried_alone() -> None:
    # Repeating a rejected token makes IBKR block the user (error 1025).
    assert not needs_sync(_synced(date(2026, 12, 1), 48, status="error"), NOW)


@pytest.mark.parametrize(("minutes", "expected"), [(5, False), (16, True)])
def test_abandoned_sync_can_be_restarted(minutes: int, expected: bool) -> None:
    running = _synced(date(2026, 12, 1), minutes / 60, sync_status="running")
    assert needs_sync(running, NOW) is expected


# ── Claim ─────────────────────────────────────────────────────────────────────


async def _connect(**values: Any) -> uuid.UUID:
    async with TestSessionLocal() as db:
        connection = await add_connection(
            db,
            await add_user(db),
            token_encrypted=encrypt_secret(TEST_TOKEN),
            **values,
        )
        await db.commit()
        return connection.id


async def _claim(connection_id: uuid.UUID, now: datetime = NOW) -> uuid.UUID | None:
    async with TestSessionLocal() as db:
        claimed = await claim_sync(db, connection_id, now)
        await db.commit()
        return claimed


async def test_second_claim_is_rejected() -> None:
    connection_id = await _connect()
    assert await _claim(connection_id)
    assert not await _claim(connection_id, NOW + timedelta(minutes=14))


async def test_stale_claim_can_be_taken() -> None:
    connection_id = await _connect()
    assert await _claim(connection_id)
    assert await _claim(connection_id, NOW + timedelta(minutes=16))


# ── Storing ───────────────────────────────────────────────────────────────────

DATA_TABLES = (
    InvestmentNavSnapshot,
    InvestmentPosition,
    InvestmentTrade,
    InvestmentCashMovement,
    InvestmentDividendAccrual,
    InvestmentFxRate,
)


async def _store(
    connection_id: uuid.UUID, st: ParsedStatement, *, is_latest: bool = True
) -> None:
    async with TestSessionLocal() as db:
        connection = await db.get_one(BrokerConnection, connection_id)
        await store_window(db, connection, [st], is_latest=is_latest)
        await db.commit()


async def _counts() -> list[int | None]:
    async with TestSessionLocal() as db:
        return [
            await db.scalar(select(func.count()).select_from(table))
            for table in DATA_TABLES
        ]


async def _values(column: Any) -> list[Any]:
    async with TestSessionLocal() as db:
        return list(await db.scalars(select(column).order_by(column)))


def _fixture() -> ParsedStatement:
    [statement] = parse_statement(FIXTURE)
    return statement


async def test_storing_twice_does_not_duplicate() -> None:
    connection_id = await _connect()
    await _store(connection_id, _fixture())
    first = await _counts()
    assert first == [3, 1, 1, 5, 1, 3]

    await _store(connection_id, _fixture())

    assert await _counts() == first
    assert len(await _values(InvestmentAccount.id)) == 1


async def test_cancelled_trade_disappears_after_resync() -> None:
    connection_id = await _connect()
    await _store(connection_id, _fixture())
    await _store(connection_id, replace(_fixture(), trades=()))

    assert await _values(InvestmentTrade.id) == []


async def test_rows_outside_the_window_are_kept() -> None:
    connection_id = await _connect()
    await _store(connection_id, _fixture())
    last_day = date(2026, 12, 3)
    st = _fixture()
    await _store(
        connection_id,
        replace(
            st,
            from_date=last_day,
            navs=st.navs[-1:],
            trades=(),
            cash_movements=(),
            fx_rates=st.fx_rates[-1:],
        ),
    )

    # The purchase was on the 2nd; the dividend, its tax and "other", on the 3rd.
    assert await _counts() == [3, 1, 1, 2, 1, 3]


async def test_starting_value_does_not_replace_a_stored_one() -> None:
    connection_id = await _connect()
    st = _fixture()
    start = replace(st.navs[0], report_date=date(2026, 11, 30))
    await _store(connection_id, replace(st, navs=(start, *st.navs)))
    assert len(await _values(InvestmentNavSnapshot.report_date)) == 4

    other = replace(start, total=Decimal(5))
    await _store(connection_id, replace(st, navs=(other, *st.navs)))

    totals = await _values(InvestmentNavSnapshot.total)
    assert totals == [Decimal(1000), Decimal(1000), Decimal(1110), Decimal(1120)]


async def test_rows_from_another_window_are_not_stored() -> None:
    # They would be inserted again on every sync, because only the window is replaced.
    connection_id = await _connect()
    st = _fixture()
    stray = replace(st.trades[0], report_date=date(2026, 11, 30))
    await _store(connection_id, replace(st, trades=(*st.trades, stray)))

    assert await _values(InvestmentTrade.report_date) == [date(2026, 12, 2)]


async def test_only_rates_in_use_are_stored() -> None:
    connection_id = await _connect()
    st = _fixture()
    rate = st.fx_rates[0]
    await _store(
        connection_id,
        replace(
            st,
            positions=(replace(st.positions[0], currency="GBP"),),
            trades=(),
            cash_movements=(),
            fx_rates=(
                rate,
                replace(rate, currency="GBP"),
                replace(rate, currency="JPY"),
                replace(rate, currency="EUR"),
            ),
        ),
    )

    # USD always, for the benchmark. Neither JPY, unused, nor EUR, the base.
    assert await _values(InvestmentFxRate.currency) == ["GBP", "USD"]


async def test_old_window_keeps_the_latest_summary() -> None:
    connection_id = await _connect()
    st = _fixture()
    await _store(connection_id, replace(st, empty_sections=("Trades",)))
    old = replace(
        st,
        from_date=date(2025, 12, 1),
        to_date=date(2025, 12, 3),
        navs=(),
        accruals=(),
        reported_twr=Decimal(50),
        empty_sections=(),
    )
    await _store(connection_id, old, is_latest=False)

    assert len(await _values(InvestmentDividendAccrual.id)) == 1
    assert await _values(InvestmentAccount.reported_twr) == [Decimal("1.9")]
    assert await _values(InvestmentAccount.reported_twr_to) == [date(2026, 12, 3)]
    async with TestSessionLocal() as db:
        connection = await db.get_one(BrokerConnection, connection_id)
        assert connection.empty_sections == ["Trades"]


# ── Whole sync ────────────────────────────────────────────────────────────────


class FakeFlex:
    """Serves the demo account and lets each test break or observe a request."""

    def __init__(self) -> None:
        self.expected_query = "1"
        self.windows: list[Window] = []
        self.before: Callable[[Window], Awaitable[None]] | None = None
        self.content: Callable[[Window], bytes] = lambda w: build_demo_statement(*w)

    async def fetch_statement(
        self, token: str, query_id: str, from_date: date, to_date: date
    ) -> bytes:
        assert (token, query_id) == (TEST_TOKEN, self.expected_query)
        self.windows.append((from_date, to_date))
        if self.before is not None:
            await self.before((from_date, to_date))
        return self.content((from_date, to_date))

    def fail(self, error: Exception, *windows: Window) -> None:
        """Raise the error for those windows, or for all if none is given."""

        async def before(window: Window) -> None:
            if not windows or window in windows:
                raise error

        self.before = before


class FakeRedis:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def delete(self, key: str) -> None:
        self.deleted.append(key)


@pytest.fixture(autouse=True)
def fixed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "investments_encryption_key", TEST_KEY)
    monkeypatch.setattr(settings, "ibkr_backfill_max_years", 5)
    monkeypatch.setattr(sync, "_now", lambda: NOW)


@pytest.fixture
def flex() -> FakeFlex:
    return FakeFlex()


async def _sync(connection_id: uuid.UUID, flex: FakeFlex, **kwargs: Any) -> None:
    claim_id = await _claim(connection_id)
    assert claim_id
    await run_sync(TestSessionLocal, flex, connection_id, claim_id=claim_id, **kwargs)


async def _get(connection_id: uuid.UUID) -> BrokerConnection:
    async with TestSessionLocal() as db:
        return await db.get_one(BrokerConnection, connection_id)


@pytest.mark.parametrize(
    "tag",
    [
        "CashTransactions",
        "Transfers",
        "Trades",
        "OpenPositions",
        "OpenDividendAccruals",
        "ConversionRates",
    ],
)
async def test_missing_section_keeps_previous_window_and_returns(
    flex: FakeFlex, tag: str
) -> None:
    connection_id = await _connect(history_complete=True)
    await _store(connection_id, _fixture())
    before = await _counts()
    partial = re.sub(rf"(?s)<{tag}>.*?</{tag}>".encode(), b"", FIXTURE)
    flex.content = lambda _: partial.replace(b'total="1120"', b'total="9999"')
    await _sync(connection_id, flex)

    conn = await _get(connection_id)
    assert conn.status == "error"
    assert await _counts() == before
    async with TestSessionLocal() as db:
        book = await load_book(db, conn.user_id, Need.NOTHING_ELSE)
        assert metrics.time_weighted_return(book.points()) == pytest.approx(
            1120 / 1100 - 1
        )


async def test_ambiguous_positions_preserve_the_previous_window(flex: FakeFlex) -> None:
    connection_id = await _connect(history_complete=True)
    await _store(connection_id, _fixture())
    before = await _values(InvestmentNavSnapshot.total)
    ambiguous = re.sub(rb' levelOfDetail="[^"]+"', b"", FIXTURE)
    flex.content = lambda _: ambiguous.replace(b'total="1120"', b'total="9999"')

    await _sync(connection_id, flex)

    conn = await _get(connection_id)
    assert (conn.status, conn.sync_status) == ("error", "idle")
    assert "Open Positions: Level of Detail" in (conn.last_error_message or "")
    assert await _values(InvestmentNavSnapshot.total) == before
    assert await _values(InvestmentPosition.quantity) == [Decimal("2.5")]


async def test_selected_empty_cash_section_can_clear_cash_but_keep_transfers() -> None:
    connection_id = await _connect()
    await _store(connection_id, _fixture())
    empty = re.sub(
        rb"(?s)<CashTransactions>.*?</CashTransactions>",
        b"<CashTransactions/>",
        FIXTURE,
    )
    await _store(connection_id, parse_statement(empty)[0])
    assert await _values(InvestmentCashMovement.kind) == ["asset_transfer"]


@pytest.mark.parametrize(
    ("account_id", "currency"),
    [("U0000002", "USD"), ("U0000002", "EUR"), ("U0000001", "USD")],
)
async def test_changed_query_cannot_mix_portfolios(
    flex: FakeFlex, account_id: str, currency: str
) -> None:
    connection_id = await _connect()
    await _store(connection_id, _fixture())
    conn = await _get(connection_id)
    async with TestSessionLocal() as db:
        await service.update_connection(
            db, DemoFlexClient(), conn.user_id, InvestmentConnectionUpdate(query_id="2")
        )
        await db.commit()
    incoming = FIXTURE.replace(b"U0000001", account_id.encode()).replace(
        b'acctAlias="Principal" currency="EUR"',
        f'acctAlias="Principal" currency="{currency}"'.encode(),
    )
    flex.expected_query = "2"
    flex.content = lambda _: incoming
    await _sync(connection_id, flex)

    assert (await _get(connection_id)).status == "error"
    assert await _values(InvestmentAccount.external_account_id) == ["U0000001"]
    assert await _values(InvestmentAccount.base_currency) == ["EUR"]
    assert await _values(InvestmentNavSnapshot.total) == [1000, 1110, 1120]


@pytest.mark.parametrize("fail", [False, True])
async def test_old_worker_cannot_write_or_release_new_query(
    flex: FakeFlex, fail: bool
) -> None:
    connection_id = await _connect()
    conn = await _get(connection_id)
    new_claim = None

    async def change_query(_: Window) -> None:
        nonlocal new_claim
        async with TestSessionLocal() as db:
            await service.update_connection(
                db,
                DemoFlexClient(),
                conn.user_id,
                InvestmentConnectionUpdate(query_id="2"),
            )
            await db.commit()
        new_claim = await _claim(connection_id)
        if fail:
            raise error_for_code(1012)

    flex.before = change_query
    await _sync(connection_id, flex)
    current = await _get(connection_id)
    assert new_claim is not None
    assert current.sync_claim_id == new_claim
    assert (current.query_id, current.sync_status) == ("2", "running")
    assert (current.status, current.last_error_message) == ("active", None)
    assert not current.history_complete
    assert current.last_report_date is None
    assert await _counts() == [0] * 6


async def test_reclaimed_backfill_cannot_publish_or_finish(flex: FakeFlex) -> None:
    connection_id = await _connect()

    async def reclaim(window: Window) -> None:
        if window == OLDER:
            await _claim(connection_id, NOW + timedelta(minutes=16))

    flex.before = reclaim
    await _sync(connection_id, flex)
    current = await _get(connection_id)
    assert current.sync_status == "running"
    assert current.history_from == LATEST[0]
    assert not current.history_complete
    assert min(await _values(InvestmentNavSnapshot.report_date)) == LATEST[0]


async def test_history_is_fetched_newest_first_and_committed_per_window(
    flex: FakeFlex,
) -> None:
    connection_id = await _connect()
    stored: list[date | None] = []

    async def note_progress(_: Window) -> None:
        # A session closed without a commit would have left nothing behind.
        async with TestSessionLocal() as db:
            stored.append(
                await db.scalar(select(func.min(InvestmentNavSnapshot.report_date)))
            )

    flex.before = note_progress
    redis = FakeRedis()
    await _sync(connection_id, flex, redis=redis)

    assert flex.windows == [LATEST, OLDER, OLDEST]
    assert stored == [None, date(2025, 12, 26), date(2024, 12, 26)]
    connection = await _get(connection_id)
    assert connection.status == "active"
    assert connection.sync_status == "idle"
    assert connection.history_complete
    assert connection.history_from == date(2024, 1, 2)
    assert connection.last_report_date == date(2026, 12, 25)
    assert connection.last_synced_at is not None
    assert redis.deleted == [f"dashboard:{connection.user_id}"]


async def test_next_sync_only_asks_for_the_last_year(flex: FakeFlex) -> None:
    connection_id = await _connect()
    await _sync(connection_id, flex)
    flex.windows.clear()

    await _sync(connection_id, flex)

    assert flex.windows == [LATEST]
    assert (await _get(connection_id)).history_from == date(2024, 1, 2)


async def test_backfill_resumes_after_temporary_error(flex: FakeFlex) -> None:
    connection_id = await _connect()
    flex.fail(error_for_code(1009), OLDER)
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert (connection.status, connection.sync_status) == ("active", "idle")
    assert not connection.history_complete
    assert connection.last_report_date == date(2026, 12, 25)
    assert connection.last_error_message is None

    flex.before = None
    flex.windows.clear()
    await _sync(connection_id, flex)

    assert flex.windows == [LATEST, OLDER, OLDEST]
    assert (await _get(connection_id)).history_complete


async def test_no_data_ends_the_backfill(flex: FakeFlex) -> None:
    connection_id = await _connect()
    flex.fail(error_for_code(1003), OLDER)
    await _sync(connection_id, flex)

    assert flex.windows == [LATEST, OLDER]
    assert (await _get(connection_id)).history_complete


async def test_latest_day_not_published_yet(flex: FakeFlex) -> None:
    connection_id = await _connect(history_complete=True)
    flex.fail(error_for_code(1003), LATEST, (LATEST[0], date(2026, 12, 24)))
    await _sync(connection_id, flex)

    assert flex.windows[:3] == [
        (LATEST[0], date(2026, 12, 25)),
        (LATEST[0], date(2026, 12, 24)),
        (LATEST[0], date(2026, 12, 23)),
    ]
    connection = await _get(connection_id)
    assert connection.status == "active"
    assert connection.last_error_code is None
    assert connection.last_report_date == date(2026, 12, 23)


async def test_account_without_any_statement_is_not_an_error(flex: FakeFlex) -> None:
    connection_id = await _connect()
    flex.fail(error_for_code(1003))
    await _sync(connection_id, flex)

    # The first request and three more, one business day earlier each.
    assert [end for _, end in flex.windows] == [
        date(2026, 12, 25),
        date(2026, 12, 24),
        date(2026, 12, 23),
        date(2026, 12, 22),
    ]
    connection = await _get(connection_id)
    assert (connection.status, connection.sync_status) == ("active", "idle")
    assert connection.last_report_date is None


async def test_long_absence_leaves_no_gap(flex: FakeFlex) -> None:
    long_ago = NOW.date() - timedelta(days=500)
    connection_id = await _connect(
        history_complete=True,
        history_from=date(2024, 1, 2),
        last_report_date=long_ago,
    )
    await _sync(connection_id, flex)

    assert flex.windows == [LATEST, OLDER, OLDEST]
    assert (await _get(connection_id)).history_complete


async def test_new_section_downloads_the_history_again(flex: FakeFlex) -> None:
    connection_id = await _connect()

    def without_trades(window: Window) -> bytes:
        content = build_demo_statement(*window)
        return re.sub(rb"(?s)<Trades>.*</Trades>", b"", content)

    flex.content = without_trades
    await _sync(connection_id, flex)
    assert (await _get(connection_id)).empty_sections == ["Trades"]
    assert await _values(InvestmentTrade.id) == []

    flex.content = lambda window: build_demo_statement(*window)
    flex.windows.clear()
    await _sync(connection_id, flex)

    assert flex.windows == [LATEST, OLDER, OLDEST]
    assert min(await _values(InvestmentTrade.report_date)).year == 2024
    assert (await _get(connection_id)).history_complete


async def test_long_backfill_keeps_its_claim(flex: FakeFlex) -> None:
    connection_id = await _connect()
    claims: list[bool] = []

    async def another_tab(window: Window) -> None:
        if window == LATEST:
            # Make the claim look old, as if this window had taken 20 minutes.
            async with TestSessionLocal() as db:
                await db.execute(
                    update(BrokerConnection).values(
                        sync_started_at=NOW - timedelta(minutes=20)
                    )
                )
                await db.commit()
        else:
            claims.append(bool(await _claim(connection_id)))

    flex.before = another_tab
    await _sync(connection_id, flex)

    assert claims == [False, False]


async def test_expired_token_keeps_existing_data(flex: FakeFlex) -> None:
    connection_id = await _connect()
    await _sync(connection_id, flex)
    before = await _counts()

    flex.fail(error_for_code(1012))
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert connection.status == "error"
    assert connection.last_error_code == 1012
    assert "ha caducado" in (connection.last_error_message or "")
    assert connection.sync_status == "idle"
    assert await _counts() == before


async def test_successful_sync_clears_the_error(flex: FakeFlex) -> None:
    connection_id = await _connect(
        status="error", last_error_code=1012, last_error_message="Caducado"
    )
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert connection.status == "active"
    assert (connection.last_error_code, connection.last_error_message) == (None, None)


async def test_temporary_error_is_shown_without_blocking(flex: FakeFlex) -> None:
    connection_id = await _connect()
    flex.fail(error_for_code(1009))
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert (connection.status, connection.sync_status) == ("active", "idle")
    assert connection.last_error_code == 1009
    assert "Volveremos a intentarlo" in (connection.last_error_message or "")


async def test_incomplete_query_names_what_is_missing(flex: FakeFlex) -> None:
    connection_id = await _connect()
    flex.content = lambda _: FIXTURE.replace(b' total="1000"', b"")
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert connection.status == "error"
    assert "Summary in Base: Total" in (connection.last_error_message or "")


async def test_very_long_error_message_fits_in_its_column(flex: FakeFlex) -> None:
    connection_id = await _connect()
    # Every field Wallo needs is missing at once.
    flex.content = lambda _: (
        FIXTURE.replace(b"fxRateToBase", b"a1")
        .replace(b"conid", b"a2")
        .replace(b"reportDate", b"a3")
        .replace(b"currency=", b"a4=")
        .replace(b"quantity", b"a5")
    )
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert connection.status == "error"
    assert 200 < len(connection.last_error_message or "") <= 300


async def test_unexpected_error_releases_the_claim(flex: FakeFlex) -> None:
    connection_id = await _connect()
    flex.fail(RuntimeError("boom"))
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert connection.sync_status == "idle"
    assert connection.last_error_message is not None


async def test_unreadable_token_asks_for_it_again(
    flex: FakeFlex, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection_id = await _connect()
    monkeypatch.setattr(
        settings, "investments_encryption_key", TEST_KEY[::-1].replace("=", "") + "="
    )
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert flex.windows == []
    assert (connection.status, connection.sync_status) == ("error", "idle")
    assert "token" in (connection.last_error_message or "")


async def test_different_base_currencies_are_rejected(flex: FakeFlex) -> None:
    connection_id = await _connect()
    start = FIXTURE.index(b"<FlexStatement ")
    end = FIXTURE.index(b"</FlexStatements>")
    first = FIXTURE[start:end]
    second = first.replace(b"U0000001", b"U0000002").replace(
        b'acctAlias="Principal" currency="EUR"', b'acctAlias="Dos" currency="USD"'
    )
    both = FIXTURE.replace(b'count="1"', b'count="2"').replace(first, first + second)
    flex.content = lambda _: both
    await _sync(connection_id, flex)

    connection = await _get(connection_id)
    assert connection.status == "error"
    assert connection.last_error_message == (
        "Tus cuentas de Interactive Brokers usan divisas base distintas y Wallo "
        "todavía no puede sumarlas."
    )
    assert await _values(InvestmentAccount.id) == []


async def test_connection_deleted_during_sync_is_ignored(flex: FakeFlex) -> None:
    connection_id = await _connect()

    async def disconnect(_: Window) -> None:
        async with TestSessionLocal() as db:
            await db.delete(await db.get_one(BrokerConnection, connection_id))
            await db.commit()

    flex.before = disconnect
    await _sync(connection_id, flex)

    assert flex.windows == [LATEST]
    assert await _counts() == [0] * 6


async def test_token_is_not_logged(
    flex: FakeFlex, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="app")
    connection_id = await _connect()
    for error in (RuntimeError(f"?t={TEST_TOKEN}"), error_for_code(1012)):
        flex.fail(error)
        await _sync(connection_id, flex)

    assert "RuntimeError" in caplog.text
    assert TEST_TOKEN not in caplog.text
