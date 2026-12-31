"""Downloads Flex statements in the background and stores them.

A sync always asks for the last 365 days again: it costs the same requests as a
shorter window, picks up corrections and refreshes the return IBKR reports. The
first one then goes back year by year until the account's opening.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, NamedTuple, Protocol

from sqlalchemy import delete, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.core.cache import commit_and_invalidate_dashboard
from app.core.crypto import SecretDecryptionError, decrypt_secret
from app.investments.benchmark import (
    MAX_PRICE_AGE,
    BenchmarkProvider,
    refresh_benchmark,
)
from app.investments.exceptions import (
    FlexError,
    FlexNoDataError,
    FlexParseError,
    FlexQueryIncompleteError,
    FlexTemporaryError,
)
from app.investments.flex_parser import (
    ParsedFxRate,
    ParsedNav,
    ParsedStatement,
    parse_statement,
)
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

logger = logging.getLogger(__name__)

SessionFactory = async_sessionmaker[AsyncSession]

# IBKR serves 365 days per request at most.
WINDOW = timedelta(days=364)
ONE_DAY = timedelta(days=1)
# A sync without progress for this long was interrupted, e.g. by a restart.
CLAIM_EXPIRES_AFTER = timedelta(minutes=15)
MIN_TIME_BETWEEN_AUTOMATIC_SYNCS = timedelta(hours=6)
# How many business days to go back if the last one is not published yet.
MAX_DAYS_BACK = 3
# The benchmark is quoted in dollars.
ALWAYS_STORED_CURRENCY = "USD"

_MAX_ERROR_LENGTH = 300


class StatementSource(Protocol):
    """What a sync needs from FlexClient or DemoFlexClient."""

    async def fetch_statement(
        self, token: str, query_id: str, from_date: date, to_date: date
    ) -> bytes: ...

    async def retrieve_statement(self, token: str, reference_code: str) -> bytes: ...


class RequestedStatement(NamedTuple):
    """A statement that IBKR is already preparing."""

    from_date: date
    to_date: date
    reference_code: str


class _ClaimLostError(Exception):
    """The connection was deleted, reconfigured or claimed by another worker."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── Dates ─────────────────────────────────────────────────────────────────────


def previous_business_day(today: date) -> date:
    """Last weekday before today. Holidays are not taken into account."""
    day = today - ONE_DAY
    while day.weekday() >= 5:
        day -= ONE_DAY
    return day


def latest_window(today: date) -> tuple[date, date]:
    end = previous_business_day(today)
    return end - WINDOW, end


def older_windows(
    before: date, opened: date | None, oldest: date
) -> list[tuple[date, date]]:
    """Windows that cover everything before a date, newest first."""
    floor = max(opened, oldest) if opened else oldest
    windows = []
    end = before - ONE_DAY
    while end >= floor:
        start = max(end - WINDOW, floor)
        windows.append((start, end))
        end = start - ONE_DAY
    return windows


def _oldest_date(today: date) -> date:
    # Day 28 at most, because February 29 does not exist every year.
    year = today.year - settings.ibkr_backfill_max_years
    return date(year, today.month, min(today.day, 28))


# ── State of the connection ───────────────────────────────────────────────────


def _aware(value: datetime) -> datetime:
    """SQLite, used in tests, returns datetimes without their time zone."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def claim_expired(conn: BrokerConnection, now: datetime) -> bool:
    return conn.sync_status == "running" and (
        conn.sync_started_at is None
        or _aware(conn.sync_started_at) < now - CLAIM_EXPIRES_AFTER
    )


def needs_sync(conn: BrokerConnection, now: datetime) -> bool:
    """Whether opening the app should start a sync."""
    # Repeating rejected credentials makes IBKR block the user.
    if conn.status == "error":
        return False
    if conn.sync_status == "running":
        return claim_expired(conn, now)
    if conn.last_report_date and conn.last_report_date >= previous_business_day(
        now.date()
    ):
        return False
    attempts = [
        _aware(conn.sync_started_at) if conn.sync_started_at else None,
        _aware(conn.last_synced_at) if conn.last_synced_at else None,
    ]
    last_attempt = max((at for at in attempts if at), default=None)
    return last_attempt is None or last_attempt < now - MIN_TIME_BETWEEN_AUTOMATIC_SYNCS


async def claim_sync(
    db: AsyncSession, connection_id: uuid.UUID, now: datetime
) -> uuid.UUID | None:
    """Reserve the connection and return this worker's claim, if successful."""
    claim_id = uuid.uuid4()
    result = await db.execute(
        update(BrokerConnection)
        .where(
            BrokerConnection.id == connection_id,
            or_(
                BrokerConnection.sync_status != "running",
                BrokerConnection.sync_started_at.is_(None),
                BrokerConnection.sync_started_at < now - CLAIM_EXPIRES_AFTER,
            ),
        )
        .values(sync_status="running", sync_started_at=now, sync_claim_id=claim_id)
        .returning(BrokerConnection.sync_claim_id)
        .execution_options(synchronize_session=False)
    )
    return result.scalar_one_or_none()


# ── Storing ───────────────────────────────────────────────────────────────────


async def store_window(
    db: AsyncSession,
    conn: BrokerConnection,
    statements: Sequence[ParsedStatement],
    *,
    is_latest: bool,
) -> None:
    """Validate the entire window before replacing any account's history."""
    if not statements:
        raise FlexParseError()
    accounts = {
        account.external_account_id: account
        for account in await db.scalars(
            select(InvestmentAccount).where(InvestmentAccount.connection_id == conn.id)
        )
    }
    incoming = {st.account.external_account_id for st in statements}
    if len(incoming) != len(statements):
        raise FlexParseError()
    currencies = {st.account.base_currency for st in statements}
    currencies.update(account.base_currency for account in accounts.values())
    if len(currencies) != 1:
        raise FlexError(
            None,
            "Tus cuentas de Interactive Brokers usan divisas base distintas y "
            "Wallo todavía no puede sumarlas.",
        )
    # Older windows can predate an account. A different portfolio must never
    # silently replace or extend the one whose NAV we already report.
    if accounts and (
        not incoming.issubset(accounts) or (is_latest and incoming != accounts.keys())
    ):
        raise FlexError(
            None,
            "La consulta no coincide con las cuentas guardadas. Revisa las cuentas "
            "seleccionadas en Client Portal. Se conserva el histórico anterior.",
        )

    # A query selects the same sections for every account. Missing tags are
    # different from explicitly empty sections (e.g. a cancelled trade).
    missing = statements[0].empty_sections
    if any(st.empty_sections != missing for st in statements):
        raise FlexParseError("El informe trae secciones distintas para cada cuenta.")
    if accounts and (lost := set(missing) - set(conn.empty_sections)):
        raise FlexQueryIncompleteError(tuple(sorted(lost)))
    for st in statements:
        account = accounts.get(st.account.external_account_id)
        await _store_account(db, conn, account, st, is_latest=is_latest)
    if is_latest:
        conn.empty_sections = list(missing)
    await db.flush()


async def _store_account(
    db: AsyncSession,
    conn: BrokerConnection,
    account: InvestmentAccount | None,
    st: ParsedStatement,
    *,
    is_latest: bool,
) -> None:
    if account is None:
        account = InvestmentAccount(
            id=uuid.uuid4(),
            connection_id=conn.id,
            user_id=conn.user_id,
            external_account_id=st.account.external_account_id,
            base_currency=st.account.base_currency,
        )
        db.add(account)
    account.alias = st.account.alias
    account.account_type = st.account.account_type
    account.date_opened = st.account.date_opened
    if is_latest:
        account.reported_twr = st.reported_twr
        account.reported_twr_from = st.from_date
        account.reported_twr_to = st.to_date
    await db.flush()
    owner = {"account_id": account.id, "user_id": conn.user_id}

    for model, rows in (
        (InvestmentNavSnapshot, st.navs),
        (InvestmentPosition, st.positions),
        (InvestmentTrade, st.trades),
        (InvestmentCashMovement, st.cash_movements),
    ):
        await db.execute(
            delete(model).where(
                model.account_id == account.id,
                model.report_date.between(st.from_date, st.to_date),
            )
        )
        await _insert(
            db,
            model,
            owner,
            [row for row in rows if st.from_date <= row.report_date <= st.to_date],
        )
    await _insert_starting_values(db, account.id, owner, st)

    await db.execute(
        delete(InvestmentFxRate).where(
            InvestmentFxRate.account_id == account.id,
            InvestmentFxRate.rate_date.between(st.from_date, st.to_date),
        )
    )
    await _insert(db, InvestmentFxRate, owner, _rates_in_use(st))

    if is_latest:
        await db.execute(
            delete(InvestmentDividendAccrual).where(
                InvestmentDividendAccrual.account_id == account.id
            )
        )
        await _insert(db, InvestmentDividendAccrual, owner, st.accruals)


async def _insert(
    db: AsyncSession, model: type[Any], owner: dict[str, Any], rows: Iterable[Any]
) -> None:
    values = [{**owner, **asdict(row)} for row in rows]
    if values:
        await db.execute(insert(model), values)


async def _insert_starting_values(
    db: AsyncSession, account_id: uuid.UUID, owner: dict[str, Any], st: ParsedStatement
) -> None:
    """IBKR adds the value before the first day. Another window may have it already."""
    before: list[ParsedNav] = [n for n in st.navs if n.report_date < st.from_date]
    if not before:
        return
    stored = set(
        await db.scalars(
            select(InvestmentNavSnapshot.report_date).where(
                InvestmentNavSnapshot.account_id == account_id,
                InvestmentNavSnapshot.report_date.in_([n.report_date for n in before]),
            )
        )
    )
    missing = [n for n in before if n.report_date not in stored]
    await _insert(db, InvestmentNavSnapshot, owner, missing)


def _rates_in_use(st: ParsedStatement) -> list[ParsedFxRate]:
    """IBKR sends every currency it knows: some 12,000 rows a year."""
    base = st.account.base_currency
    used = {ALWAYS_STORED_CURRENCY}
    used.update(row.currency for row in st.positions)
    used.update(row.currency for row in st.cash_movements)
    for trade in st.trades:
        used.update((trade.currency, trade.commission_currency))
    used.discard(base)
    by_key = {
        (rate.currency, rate.rate_date): rate
        for rate in st.fx_rates
        if rate.currency in used
        and rate.base_currency == base
        and st.from_date <= rate.rate_date <= st.to_date
    }
    return list(by_key.values())


# ── Whole sync ────────────────────────────────────────────────────────────────


async def run_sync(
    session_factory: SessionFactory,
    client: StatementSource,
    connection_id: uuid.UUID,
    *,
    claim_id: uuid.UUID,
    redis: Any | None = None,
    benchmark: BenchmarkProvider | None = None,
    requested: RequestedStatement | None = None,
) -> None:
    """Bring a connection up to date. Its sync must have been claimed before.

    ``requested`` is a statement already asked for. IBKR limits the requests of each
    token, so using it brings the first figures several seconds earlier.
    Runs in the background, so it never raises: the connection keeps the error.
    """
    worker = _Sync(
        session_factory, client, connection_id, claim_id, redis, benchmark, requested
    )
    try:
        await worker.run()
    except _ClaimLostError:
        logger.info("Investment sync stopped: its claim is no longer valid")
    except FlexError as exc:
        logger.warning(
            "Investment sync failed: %s (code %s)", type(exc).__name__, exc.code
        )
        await worker.record_error(
            exc.user_message,
            code=exc.code,
            blocking=not isinstance(exc, FlexTemporaryError),
        )
    except SecretDecryptionError:
        logger.error("Investment sync failed: the stored token cannot be decrypted")
        await worker.record_error(
            "No podemos leer el token que guardaste. Vuelve a introducirlo.",
            blocking=True,
        )
    except Exception as exc:
        # Type only: the message could include the token.
        logger.error("Investment sync failed unexpectedly: %s", type(exc).__name__)
        await worker.record_error(
            "No hemos podido actualizar tus inversiones. Volveremos a intentarlo.",
            blocking=False,
        )
    finally:
        await worker.update_connection(sync_status="idle", sync_claim_id=None)


class _Sync:
    """One run. No database session stays open while IBKR prepares a statement."""

    def __init__(
        self,
        session_factory: SessionFactory,
        client: StatementSource,
        connection_id: uuid.UUID,
        claim_id: uuid.UUID,
        redis: Any | None,
        benchmark: BenchmarkProvider | None,
        requested: RequestedStatement | None,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        self._connection_id = connection_id
        self._claim_id = claim_id
        self._redis = redis
        self._benchmark = benchmark
        self._requested = requested
        self._token = ""
        self._query_id = ""

    async def record_error(
        self, message: str, *, blocking: bool, code: int | None = None
    ) -> None:
        if len(message) > _MAX_ERROR_LENGTH:
            message = message[: _MAX_ERROR_LENGTH - 1] + "…"
        values: dict[str, Any] = {
            "last_error_code": code,
            "last_error_message": message,
            # A restart after this commit must not leave the error running.
            "sync_status": "idle",
            "sync_claim_id": None,
        }
        if blocking:
            values["status"] = "error"
        await self.update_connection(**values)

    async def update_connection(self, **values: Any) -> None:
        # A late error or finally must not mutate a newer worker's reservation.
        async with self._session_factory() as db:
            await db.execute(
                update(BrokerConnection)
                .where(
                    BrokerConnection.id == self._connection_id,
                    BrokerConnection.sync_claim_id == self._claim_id,
                )
                .values(**values)
            )
            await db.commit()

    async def run(self) -> None:
        async with self._session_factory() as db:
            conn = await self._load(db)
            self._token = decrypt_secret(conn.token_encrypted)
            self._query_id = conn.query_id
        today = _now().date()
        if await self._sync_latest(today):
            await self._refresh_benchmark(today)
            await self._backfill(today)

    async def _refresh_benchmark(self, today: date) -> None:
        """Optional data: without it, the sync goes on."""
        if self._benchmark is None:
            return
        # IBKR adds the value before the first day, which may be a holiday.
        start = _oldest_date(today) - MAX_PRICE_AGE
        try:
            async with self._session_factory() as db:
                await refresh_benchmark(
                    db,
                    self._benchmark,
                    settings.investments_benchmark_symbol,
                    start,
                    previous_business_day(today),
                )
                await db.commit()
        except Exception as exc:
            logger.warning("Benchmark not updated: %s", type(exc).__name__)

    async def _load(self, db: AsyncSession, *, lock: bool = False) -> BrokerConnection:
        conn = await db.get(BrokerConnection, self._connection_id, with_for_update=lock)
        if conn is None or conn.sync_claim_id != self._claim_id:
            raise _ClaimLostError
        return conn

    async def _fetch(self, start: date, end: date) -> Sequence[ParsedStatement]:
        requested, self._requested = self._requested, None
        if requested is not None and requested[:2] == (start, end):
            content = await self._client.retrieve_statement(
                self._token, requested.reference_code
            )
        else:
            content = await self._client.fetch_statement(
                self._token, self._query_id, start, end
            )
        # Reading a year takes long enough to freeze every other request.
        return await asyncio.to_thread(parse_statement, content)

    async def _sync_latest(self, today: date) -> bool:
        """Store the last year. False if IBKR has nothing for this account yet."""
        start, end = latest_window(today)
        for _ in range(MAX_DAYS_BACK + 1):
            try:
                statements = await self._fetch(start, end)
                break
            except FlexNoDataError:
                logger.info("No IBKR statement yet for the last requested day")
                end = previous_business_day(end)
        else:
            return False

        async with self._session_factory() as db:
            conn = await self._load(db, lock=True)
            missing_before = set(conn.empty_sections)
            await store_window(db, conn, statements, is_latest=True)
            section_added = bool(missing_before - set(conn.empty_sections))
            away_too_long = conn.last_report_date and conn.last_report_date < start
            if section_added or away_too_long:
                # Older years lack that section, or there is a gap to fill.
                conn.history_from = start
                conn.history_complete = False
            elif conn.history_from is None:
                conn.history_from = start
            days = [nav.report_date for st in statements for nav in st.navs]
            conn.last_report_date = max(days, default=conn.last_report_date)
            conn.last_synced_at = conn.sync_started_at = _now()
            conn.status = "active"
            conn.last_error_code = conn.last_error_message = None
            await commit_and_invalidate_dashboard(db, self._redis, conn.user_id)
        return True

    async def _backfill(self, today: date) -> None:
        async with self._session_factory() as db:
            conn = await self._load(db)
            if conn.history_complete or conn.history_from is None:
                return
            opened = list(
                await db.scalars(
                    select(InvestmentAccount.date_opened).where(
                        InvestmentAccount.connection_id == conn.id
                    )
                )
            )
            before = conn.history_from
        known = [day for day in opened if day is not None]
        first_opened = min(known) if known and len(known) == len(opened) else None

        for start, end in older_windows(before, first_opened, _oldest_date(today)):
            try:
                statements = await self._fetch(start, end)
            except FlexNoDataError:
                break
            except FlexTemporaryError as exc:
                logger.warning("IBKR history paused (code %s)", exc.code)
                return
            async with self._session_factory() as db:
                conn = await self._load(db, lock=True)
                await store_window(db, conn, statements, is_latest=False)
                conn.history_from = start
                # Renew the claim: five years can take longer than it lasts.
                conn.sync_started_at = _now()
                await db.commit()

        await self.update_connection(history_complete=True)
