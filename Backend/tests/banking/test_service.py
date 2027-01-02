"""Unit tests for BankingService.

All Enable Banking HTTP calls are mocked. What only builds a request uses a simulated
session, and what depends on the stored data uses a real database, in memory.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.client import EnableBankingClient
from app.banking.models import BankAccount, BankConnection, BankOAuthState
from app.banking.service import BankingService, _pick_balance, as_aware
from app.transactions.models import Transaction
from app.transactions.service import StorageResult
from tests.banking.support import add_connection, add_user, make_bank
from tests.conftest import engine_test

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_db(
    scalar_one_or_none: object = None,
    scalars_all: list | None = None,
) -> AsyncMock:
    """Return a minimal async SQLAlchemy session mock.

    SQLAlchemy session methods like add/delete are synchronous — we override
    them with plain MagicMock to avoid "coroutine never awaited" warnings.
    """
    db = AsyncMock()
    db.add = MagicMock()  # session.add() is synchronous in SQLAlchemy
    db.get_bind = MagicMock()  # And so is this one
    db.begin_nested = MagicMock(return_value=AsyncMock())  # sync -> async CM
    result = MagicMock()
    result.scalar_one_or_none.return_value = scalar_one_or_none
    result.scalars.return_value.all.return_value = scalars_all or []
    db.execute.return_value = result
    return db


def _make_eb() -> MagicMock:
    """Return an Enable Banking client mock that enforces the real signatures."""
    return create_autospec(EnableBankingClient, instance=True)


@pytest.fixture
async def real_db() -> AsyncGenerator[AsyncSession, None]:
    # Without autoflush, as in production.
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as session:
        yield session


def _make_service(
    db: AsyncMock | None = None,
    eb: MagicMock | None = None,
) -> BankingService:
    return BankingService(db=db or _make_db(), eb_client=eb or _make_eb())


# ---------------------------------------------------------------------------
# _pick_balance — pure logic, no mocks needed
# ---------------------------------------------------------------------------


class TestPickBalance:
    def test_prefers_itav(self) -> None:
        balances = [
            {"balance_type": "CLBD", "amount": Decimal("100.00"), "currency": "EUR"},
            {"balance_type": "ITAV", "amount": Decimal("95.50"), "currency": "EUR"},
            {"balance_type": "XPCD", "amount": Decimal("90.00"), "currency": "EUR"},
        ]
        amount, btype = _pick_balance(balances)
        assert amount == Decimal("95.50")
        assert btype == "ITAV"

    def test_falls_back_to_xpcd_when_no_itav(self) -> None:
        balances = [
            {"balance_type": "CLBD", "amount": Decimal("100.00"), "currency": "EUR"},
            {"balance_type": "XPCD", "amount": Decimal("90.00"), "currency": "EUR"},
        ]
        amount, btype = _pick_balance(balances)
        assert amount == Decimal("90.00")
        assert btype == "XPCD"

    def test_falls_back_to_clbd_as_last_resort(self) -> None:
        balances = [
            {"balance_type": "CLBD", "amount": Decimal("80.00"), "currency": "EUR"},
        ]
        amount, btype = _pick_balance(balances)
        assert amount == Decimal("80.00")
        assert btype == "CLBD"

    def test_empty_list_returns_none(self) -> None:
        amount, btype = _pick_balance([])
        assert amount is None
        assert btype is None

    def test_first_entry_used_when_type_unknown(self) -> None:
        balances = [
            {"balance_type": "UNKN", "amount": Decimal("50.00"), "currency": "EUR"},
        ]
        amount, btype = _pick_balance(balances)
        assert amount == Decimal("50.00")
        assert btype == "UNKN"


# ---------------------------------------------------------------------------
# BankingService.list_aspsps
# ---------------------------------------------------------------------------


class TestListAspsps:
    async def test_returns_bank_list(self) -> None:
        eb = _make_eb()
        eb.list_aspsps.return_value = [
            {"name": "BBVA", "country": "ES", "logo": None},
            {"name": "Santander", "country": "ES", "logo": None},
        ]
        svc = _make_service(eb=eb)

        result = await svc.list_aspsps("es")

        eb.list_aspsps.assert_called_once_with("ES")
        assert len(result) == 2
        assert result[0]["name"] == "BBVA"

    async def test_lists_all_countries_when_none(self) -> None:
        eb = _make_eb()
        eb.list_aspsps.return_value = [
            {"name": "Danske Bank", "country": "DK", "logo": None},
        ]
        svc = _make_service(eb=eb)

        result = await svc.list_aspsps(None)

        eb.list_aspsps.assert_called_once_with(None)
        assert result[0]["country"] == "DK"


# ---------------------------------------------------------------------------
# BankingService.initiate_connection
# ---------------------------------------------------------------------------


class TestInitiateConnection:
    async def test_returns_url_authorization_id_and_random_state(self) -> None:
        eb = _make_eb()
        eb.start_authorization.return_value = {
            "url": "https://sandbox.enablebanking.com/connect?session=abc",
            "authorization_id": "auth-123",
        }
        db = _make_db()
        svc = _make_service(db=db, eb=eb)
        user_id = uuid.uuid4()

        result = await svc.initiate_connection(
            user_id=user_id,
            bank_name="BBVA",
            bank_country="es",
            session_jti="sess-1",
        )

        assert result["url"] == "https://sandbox.enablebanking.com/connect?session=abc"
        assert result["authorization_id"] == "auth-123"
        assert len(result["state"]) >= 32
        assert result["state"] != str(user_id)

    async def test_persists_pending_connection_and_oauth_state_to_db(self) -> None:
        eb = _make_eb()
        eb.start_authorization.return_value = {
            "url": "https://example.com",
            "authorization_id": "auth-456",
        }
        db = _make_db()
        svc = _make_service(db=db, eb=eb)
        user_id = uuid.uuid4()

        await svc.initiate_connection(
            user_id=user_id,
            bank_name="BBVA",
            bank_country="ES",
            session_jti="sess-2",
        )

        added_objs = [call[0][0] for call in db.add.call_args_list]
        conn = next(o for o in added_objs if isinstance(o, BankConnection))
        oauth_state = next(o for o in added_objs if isinstance(o, BankOAuthState))
        assert conn.status == "pending"
        assert conn.user_id == user_id
        assert conn.bank_name == "BBVA"
        assert conn.authorization_id == "auth-456"
        assert oauth_state.user_id == user_id
        assert oauth_state.session_jti == "sess-2"
        assert oauth_state.connection_id == conn.id
        assert oauth_state.status == "pending"

    async def test_uppercases_bank_country(self) -> None:
        eb = _make_eb()
        eb.start_authorization.return_value = {
            "url": "https://example.com",
            "authorization_id": "x",
        }
        db = _make_db()
        svc = _make_service(db=db, eb=eb)

        await svc.initiate_connection(
            user_id=uuid.uuid4(),
            bank_name="BBVA",
            bank_country="es",
            session_jti="sess-3",
        )

        _, kwargs = eb.start_authorization.call_args
        assert kwargs["bank_country"] == "ES"

    async def test_persists_bank_logo_from_institutions(self) -> None:
        eb = _make_eb()
        eb.start_authorization.return_value = {
            "url": "https://example.com",
            "authorization_id": "auth-dk",
        }
        db = _make_db()
        svc = _make_service(db=db, eb=eb)

        await svc.initiate_connection(
            user_id=uuid.uuid4(),
            bank_name="Danske Bank",
            bank_country="dk",
            session_jti="sess-4",
            institutions=[
                {
                    "name": "Danske Bank",
                    "country": "DK",
                    "logo": "https://enablebanking.com/brands/DK/Danske%20Bank/",
                }
            ],
        )

        added: BankConnection = db.add.call_args_list[0][0][0]
        assert added.bank_country == "DK"
        assert added.bank_logo == "https://enablebanking.com/brands/DK/Danske%20Bank/"


# ---------------------------------------------------------------------------
# BankingService.complete_connection
# ---------------------------------------------------------------------------


def _mock_account_row(
    uid: str = "acc-uid-1",
    iban: str = "ES12 3456 7890",
    currency: str = "EUR",
) -> dict:
    return {
        "uid": uid,
        "iban": iban,
        "name": "Cuenta corriente",
        "currency": currency,
        "cash_account_type": "CACC",
    }


class TestCompleteConnection:
    async def _start(
        self,
        db: AsyncSession,
        eb: MagicMock,
        bank_name: str = "BBVA",
        bank_country: str = "ES",
    ) -> tuple[uuid.UUID, str, BankConnection]:
        """Leave for the bank. Returns the user, the state and the connection."""
        user_id = await add_user(db)
        started = await BankingService(db=db, eb_client=eb).initiate_connection(
            user_id, bank_name, bank_country, session_jti="sess-jti"
        )
        await db.commit()
        pending_conn = await db.scalar(
            select(BankConnection).where(
                BankConnection.user_id == user_id, BankConnection.status == "pending"
            )
        )
        assert pending_conn is not None
        return user_id, started["state"], pending_conn

    async def test_activates_pending_connection(self, real_db: AsyncSession) -> None:
        eb = make_bank()
        eb.create_session.return_value = {
            "session_id": "sess-abc",
            "accounts": [_mock_account_row()],
            "aspsp": {"name": "BBVA", "country": "ES"},
            "access": {"valid_until": "2026-12-31T00:00:00.000Z"},
        }
        eb.get_account_balances.return_value = [
            {"balance_type": "ITAV", "amount": Decimal("1500.00"), "currency": "EUR"},
        ]
        user_id, state, pending_conn = await self._start(real_db, eb)

        mock_sync = AsyncMock(return_value=StorageResult(inserted=0, complete=True))
        with (
            patch("app.transactions.service.store_transactions", new=mock_sync),
            patch("app.recurring_charges.service.detect_and_upsert", new=AsyncMock()),
        ):
            accounts = await BankingService(
                db=real_db, eb_client=eb
            ).complete_connection(
                user_id=user_id,
                code="oauth-code-xyz",
                state=state,
                session_jti="sess-jti",
            )

        await real_db.refresh(pending_conn)
        assert pending_conn.status == "active"
        assert pending_conn.session_id == "sess-abc"
        assert pending_conn.session_valid_until is not None
        assert as_aware(pending_conn.session_valid_until) == datetime(
            2026, 12, 31, tzinfo=UTC
        )
        assert len(accounts) == 1
        assert accounts[0].balance_amount == Decimal("1500.00")
        eb.create_session.assert_called_once_with("oauth-code-xyz")
        mock_sync.assert_awaited_once()

    async def test_reuses_connection_that_already_has_the_session(
        self, real_db: AsyncSession
    ) -> None:
        """session_id is unique, so a repeated session must not be stored twice."""
        eb = make_bank()
        eb.create_session.return_value = {
            "session_id": "sess-abc",
            "accounts": [_mock_account_row()],
            "aspsp": {"name": "BBVA", "country": "ES"},
            "access": {},
        }
        user_id, state, pending_conn = await self._start(real_db, eb)
        existing_id = await add_connection(
            real_db, user_id, "acc-uid-1", session_id="sess-abc"
        )

        await BankingService(db=real_db, eb_client=eb).complete_connection(
            user_id=user_id,
            code="code-again",
            state=state,
            session_jti="sess-jti",
        )

        await real_db.refresh(pending_conn)
        existing_conn = await real_db.get(
            BankConnection, existing_id, populate_existing=True
        )
        assert existing_conn is not None
        assert existing_conn.status == "active"
        assert existing_conn.session_id == "sess-abc"
        assert pending_conn.status == "disconnected"
        assert pending_conn.session_id is None
        account = (await real_db.scalars(select(BankAccount))).one()
        assert account.connection_id == existing_id
        # It is still in use.
        eb.delete_session.assert_not_awaited()

    async def test_rejects_unexpected_callback_without_matching_state(
        self, real_db: AsyncSession
    ) -> None:
        """T3.4: Unmatched callback must fail without calling create_session."""
        eb = make_bank()
        user_id, _, pending_conn = await self._start(real_db, eb)
        pending_id = pending_conn.id

        with pytest.raises(HTTPException) as exc:
            await BankingService(db=real_db, eb_client=eb).complete_connection(
                user_id=user_id,
                code="code-unmatched",
                state="unknown-state-token-12345",
                session_jti="sess-jti",
            )

        assert exc.value.status_code == 400
        eb.create_session.assert_not_called()
        await real_db.rollback()
        stored = (await real_db.scalars(select(BankConnection))).all()
        assert [(c.id, c.status) for c in stored] == [(pending_id, "pending")]

    async def test_zero_accounts_marks_pending_connection_disconnected(
        self, real_db: AsyncSession
    ) -> None:
        """Unlinked Restricted Mode accounts must not leave an active 0-account row."""
        eb = make_bank()
        eb.create_session.return_value = {
            "session_id": "sess-empty",
            "accounts": [],
            "aspsp": {"name": "Danske Bank", "country": "DK"},
            "access": {},
        }
        user_id, state, pending_conn = await self._start(
            real_db, eb, "Danske Bank", "DK"
        )

        accounts = await BankingService(db=real_db, eb_client=eb).complete_connection(
            user_id=user_id,
            code="code-empty",
            state=state,
            session_jti="sess-jti",
        )

        await real_db.refresh(pending_conn)
        assert accounts == []
        assert pending_conn.status == "disconnected"
        assert pending_conn.session_id is None
        eb.get_account_balances.assert_not_called()
        eb.get_all_transactions.assert_not_called()


# ---------------------------------------------------------------------------
# BankingService.sync_balances
# ---------------------------------------------------------------------------


class TestSyncBalances:
    async def test_updates_balance_for_each_account(
        self, real_db: AsyncSession
    ) -> None:
        user_id = await add_user(real_db)
        await add_connection(real_db, user_id, "uid-1")
        eb = make_bank()
        eb.get_account_balances.return_value = [
            {"balance_type": "ITAV", "amount": Decimal("999.99"), "currency": "EUR"},
        ]

        await BankingService(db=real_db, eb_client=eb).sync_balances(user_id)

        account = (await real_db.scalars(select(BankAccount))).one()
        assert account.balance_amount == Decimal("999.99")
        assert account.balance_type == "ITAV"
        assert account.last_synced_at is not None
        # No PSU headers: sync_balances is not a user-triggered fetch
        eb.get_account_balances.assert_called_once_with("uid-1")

    async def test_skips_account_when_balance_fetch_fails(
        self, real_db: AsyncSession
    ) -> None:
        """A failing balance fetch should be swallowed, not propagated."""
        user_id = await add_user(real_db)
        await add_connection(real_db, user_id, "uid-fail")
        eb = make_bank()
        eb.get_account_balances.side_effect = RuntimeError("network error")

        # Should not raise — errors are caught and logged
        await BankingService(db=real_db, eb_client=eb).sync_balances(user_id)

        account = (await real_db.scalars(select(BankAccount))).one()
        # Better the last one known than none.
        assert account.balance_amount == Decimal("100.00")
        assert account.last_synced_at is None


# ---------------------------------------------------------------------------
# BankingService.disconnect_bank
# ---------------------------------------------------------------------------


class TestDisconnectBank:
    async def test_soft_deletes_connection(self, real_db: AsyncSession) -> None:
        """The row must survive: deleting it would cascade to the history."""
        user_id = await add_user(real_db)
        connection_id = await add_connection(
            real_db, user_id, "uid-1", payments=("GIMNASIO",)
        )

        resp = await BankingService(db=real_db, eb_client=make_bank()).disconnect_bank(
            user_id=user_id, connection_id=connection_id
        )

        connection = await real_db.get(
            BankConnection, connection_id, populate_existing=True
        )
        assert connection is not None
        assert connection.status == "disconnected"
        assert resp.local_disconnected is True
        assert resp.history_preserved is True
        assert resp.history_deletion_available is False
        assert len((await real_db.scalars(select(BankAccount))).all()) == 1
        assert len((await real_db.scalars(select(Transaction))).all()) == 4

    async def test_raises_404_when_not_found(self, real_db: AsyncSession) -> None:
        user_id = await add_user(real_db)
        svc = BankingService(db=real_db, eb_client=make_bank())

        with pytest.raises(HTTPException) as exc_info:
            await svc.disconnect_bank(user_id=user_id, connection_id=uuid.uuid4())

        assert exc_info.value.status_code == 404
