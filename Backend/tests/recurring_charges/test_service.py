"""Integration tests for recurring_charges.service (Option C + lifecycle)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.recurring_charges import service as svc
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.recurring_charges.schemas import RecurringChargeResponse
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from tests.conftest import TestSessionLocal


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session
        await session.rollback()


@pytest.fixture
async def user(db: AsyncSession) -> User:
    u = User(
        email=f"rc-test-{uuid.uuid4()}@example.com",
        name="RC Test User",
        hashed_password="hashed",  # noqa: S106
    )
    db.add(u)
    await db.flush()
    return u


@pytest.fixture
async def connection(db: AsyncSession, user: User) -> BankConnection:
    conn = BankConnection(
        user_id=user.id,
        bank_name="Test Bank",
        bank_country="ES",
        session_id=str(uuid.uuid4()),
        status="active",
    )
    db.add(conn)
    await db.flush()
    return conn


@pytest.fixture
async def account(
    db: AsyncSession, user: User, connection: BankConnection
) -> BankAccount:
    acc = BankAccount(
        connection_id=connection.id,
        user_id=user.id,
        external_uid=str(uuid.uuid4()),
        name="Main Account",
        currency="EUR",
    )
    db.add(acc)
    await db.flush()
    return acc


def make_txn(
    account: BankAccount,
    user: User,
    d: date,
    amount: str = "-9.99",
    description: str = "NETFLIX",
    *,
    currency: str = "EUR",
    direction: str = "DBIT",
    creditor: str | None = None,
    debtor: str | None = None,
    status: str = "BOOK",
) -> Transaction:
    return Transaction(
        account_id=account.id,
        user_id=user.id,
        amount=Decimal(amount),
        currency=currency,
        date=d,
        credit_debit_indicator=direction,
        description=description,
        creditor_name=creditor,
        debtor_name=debtor,
        status=status,
    )


AS_OF = date(2026, 12, 20)


async def in_use(
    db: AsyncSession, user_id: uuid.UUID, day: date
) -> list[RecurringChargeResponse]:
    """What the dashboard shows, with a horizon that leaves nothing out."""
    return (await svc.get_upcoming_feed(db, user_id, days=400, as_of=day)).items


class TestDetectAndUpsertOptionC:
    async def test_cross_currency_series_unified_via_fx(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        """9.99 EUR + 9.99 EUR + 75.00 DKK (~10.06 EUR) unify into 1 active series."""
        db.add_all(
            [
                make_txn(account, user, date(2026, 10, 15), "-9.99", "STREAMCO"),
                make_txn(account, user, date(2026, 11, 15), "-9.99", "STREAMCO"),
                make_txn(
                    account,
                    user,
                    date(2026, 12, 15),
                    "-75.00",
                    "STREAMCO",
                    currency="DKK",
                ),
            ]
        )
        await db.flush()

        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)

        [charge] = await in_use(db, user.id, AS_OF)
        assert (charge.amount, charge.currency) == (Decimal("75.00"), "DKK")
        assert charge.status == "active"
        assert charge.occurrence_count == 3

    async def test_two_occurrences_suggested_and_three_auto_confirmed(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        """Product rule: 2 hits -> suggested; >=3 solid hits -> active."""
        db.add_all(
            [
                make_txn(account, user, date(2026, 11, 10), "-11.99", "CLOUDTWO"),
                make_txn(account, user, date(2026, 12, 10), "-11.99", "CLOUDTWO"),
                make_txn(account, user, date(2026, 10, 12), "-9.99", "SPOTIFY"),
                make_txn(account, user, date(2026, 11, 12), "-9.99", "SPOTIFY"),
                make_txn(account, user, date(2026, 12, 12), "-9.99", "SPOTIFY"),
            ]
        )
        await db.flush()

        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)

        listing = await svc.list_recurring(db, user.id, as_of=AS_OF)
        by_name = {c.display_name.upper(): c for c in listing.items}
        assert by_name["CLOUDTWO"].status == "suggested"
        assert by_name["SPOTIFY"].status == "active"
        assert listing.summary.suggested_count == 1
        assert listing.summary.active_count == 1

    async def test_idempotent_across_three_runs_and_links_occurrences(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        """Running detect_and_upsert 3x produces identical series & occurrences."""
        db.add_all(
            [
                make_txn(
                    account, user, date(2026, 10, 5), "-5.00", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 11, 5), "-5.00", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 12, 5), "-5.00", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 10, 10), "-7.49", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 11, 10), "-7.49", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 12, 10), "-7.49", "RECIBO PayPal Europe"
                ),
            ]
        )
        await db.flush()

        for _ in range(3):
            await svc.detect_and_upsert(db, user.id, as_of=AS_OF)

        charges = (
            await db.scalars(
                select(RecurringCharge).where(RecurringCharge.user_id == user.id)
            )
        ).all()
        occs = (
            await db.scalars(
                select(RecurringOccurrence).where(
                    RecurringOccurrence.user_id == user.id
                )
            )
        ).all()
        assert len(charges) == 2
        assert sorted(c.amount for c in charges) == [Decimal("5.00"), Decimal("7.49")]
        assert len(occs) == 6

    async def test_transfers_pending_and_zero_txns_excluded(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        for i in range(3):
            d = date(2026, 10 + i, 5)
            out = make_txn(account, user, d, "-500.00", "TRANSFERENCIA PROPIA")
            db.add(out)
            await db.flush()
            db.add(
                Transfer(
                    user_id=user.id,
                    outflow_id=out.id,
                    status="active",
                    reason="own_name",
                )
            )
            db.add(
                make_txn(account, user, d, "-14.99", "PENDING SERVICE", status="PDNG")
            )
            db.add(make_txn(account, user, d, "0.00", "ZERO AUTH"))
        await db.flush()

        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)

        assert await in_use(db, user.id, AS_OF) == []

    async def test_rejected_only_suppresses_matching_band_on_gateway(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        """Rejecting PayPal 5.00 keeps it suppressed while allowing PayPal 8.99."""
        db.add_all(
            [
                make_txn(
                    account, user, date(2026, 10, 5), "-5.00", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 11, 5), "-5.00", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 12, 5), "-5.00", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 10, 10), "-7.49", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 11, 10), "-7.49", "RECIBO PayPal Europe"
                ),
                make_txn(
                    account, user, date(2026, 12, 10), "-7.49", "RECIBO PayPal Europe"
                ),
            ]
        )
        await db.flush()

        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)
        charges = await in_use(db, user.id, AS_OF)
        five = next(c for c in charges if c.amount == Decimal("5.00"))
        await svc.dismiss(db, user.id, five.id)

        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)
        remaining = await in_use(db, user.id, AS_OF)
        assert [c.amount for c in remaining] == [Decimal("7.49")]


class TestLifecycleReconciliation:
    async def test_installment_ignores_prior_purchases_and_ends_without_recreating(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        """installment_paid counts only >= start_date and transitions to ended."""
        for m in (8, 9, 10, 11, 12):
            db.add(make_txn(account, user, date(2026, m, 10), "-100.00", "TECHSTORE"))
        await db.flush()

        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)
        [charge] = await in_use(db, user.id, AS_OF)

        # Installment of 3 started Oct 10 -> 3 paid (Oct, Nov, Dec) -> ended!
        updated = await svc.set_installment(
            db, user.id, charge.id, total=3, start_date=date(2026, 10, 10)
        )
        assert updated.installment_paid == 3
        assert updated.status == "ended"

        # Next sync must NOT recreate or reopen it
        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)
        assert await in_use(db, user.id, AS_OF) == []
        row = await svc.get_by_id(db, user.id, charge.id)
        assert row is not None
        assert row.status == "ended"
        assert row.end_reason == "installment_completed"

    async def test_paused_series_auto_reactivates_on_new_charge(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        for m in (9, 10, 11):
            db.add(make_txn(account, user, date(2026, m, 5), "-29.99", "GYMFIT"))
        await db.flush()
        await svc.detect_and_upsert(db, user.id, as_of=date(2026, 11, 10))
        [charge] = await in_use(db, user.id, date(2026, 11, 10))

        row = await svc.get_by_id(db, user.id, charge.id)
        assert row is not None
        row.status = "paused"
        row.paused_at = date(2026, 11, 10)
        await db.flush()

        # Sync without new charge -> stays paused
        await svc.detect_and_upsert(db, user.id, as_of=date(2026, 11, 25))
        assert row.status == "paused"

        # New charge arrives Dec 5 (> paused_at) -> auto-reactivates to active!
        db.add(make_txn(account, user, date(2026, 12, 5), "-29.99", "GYMFIT"))
        await db.flush()
        await svc.detect_and_upsert(db, user.id, as_of=date(2026, 12, 10))
        assert row.status == "active"
        assert row.paused_at is None

    async def test_ended_series_stays_ended_until_resubscription(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        for m in (8, 9, 10):
            db.add(make_txn(account, user, date(2026, m, 15), "-12.99", "VIDEOHUB"))
        await db.flush()
        await svc.detect_and_upsert(db, user.id, as_of=date(2026, 10, 20))
        [charge] = await in_use(db, user.id, date(2026, 10, 20))

        row = await svc.get_by_id(db, user.id, charge.id)
        assert row is not None
        row.status = "ended"
        row.end_reason = "user_cancelled"
        row.ended_at = date(2026, 10, 25)
        await db.flush()

        # Old transactions must NOT reopen it
        await svc.detect_and_upsert(db, user.id, as_of=date(2026, 11, 1))
        assert row.status == "ended"

        # New charge after ended_at -> re-surfaces as suggested!
        db.add(make_txn(account, user, date(2026, 11, 15), "-12.99", "VIDEOHUB"))
        await db.flush()
        await svc.detect_and_upsert(db, user.id, as_of=date(2026, 11, 20))
        assert row.status == "suggested"
        assert row.ended_at is None

    async def test_user_modified_series_preserves_custom_name_and_amount(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        for m in (9, 10, 11):
            db.add(make_txn(account, user, date(2026, m, 12), "-9.99", "MUSICAPP"))
        await db.flush()
        await svc.detect_and_upsert(db, user.id, as_of=date(2026, 11, 20))
        [charge] = await in_use(db, user.id, date(2026, 11, 20))

        row = await svc.get_by_id(db, user.id, charge.id)
        assert row is not None
        row.display_name = "Mi Música Familiar"
        row.amount = Decimal("10.00")
        row.is_user_modified = True
        await db.flush()

        db.add(make_txn(account, user, date(2026, 12, 12), "-9.99", "MUSICAPP"))
        await db.flush()
        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)

        assert row.display_name == "Mi Música Familiar"
        assert row.amount == Decimal("10.00")
        assert row.occurrence_count == 4
        assert row.last_seen_date == date(2026, 12, 12)

    async def test_legacy_row_reconciles_across_v1_to_v2_alias_key(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        """Migrated v1 |legacy rows upgrade in-place across v2 brand aliases."""
        legacy = RecurringCharge(
            user_id=user.id,
            series_key="CHATGPT|legacy",
            merchant_key="CHATGPT",
            display_name="ChatGPT Plus",
            direction="DBIT",
            source="auto",
            amount=Decimal("20.00"),
            currency="EUR",
            periodicity="MONTHLY",
            status="suggested",
            user_confirmed=False,
            confidence=0.5,
            occurrence_count=3,
            next_predicted_date=date(2027, 1, 5),
            last_seen_date=date(2026, 12, 5),
        )
        db.add(legacy)
        for m in (10, 11, 12):
            db.add(
                make_txn(
                    account,
                    user,
                    date(2026, m, 5),
                    "-20.00",
                    "OPENAI *CHATGPT SUBSCR",
                    creditor="OPENAI *CHATGPT SUBSCR",
                )
            )
        await db.flush()

        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)

        all_rows = (
            await db.scalars(
                select(RecurringCharge).where(RecurringCharge.user_id == user.id)
            )
        ).all()
        assert len(all_rows) == 1
        assert all_rows[0].id == legacy.id
        assert all_rows[0].merchant_key == "OPENAI CHATGPT"
        assert all_rows[0].series_key is not None
        assert not all_rows[0].series_key.endswith("|legacy")
        assert all_rows[0].status == "active"
        assert all_rows[0].occurrence_count == 3

    async def test_unmatched_unconfirmed_legacy_suggested_row_auto_lapses(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        """Orphan unconfirmed v1 suggestions end cleanly; confirmed ones stay active."""
        orphan_suggested = RecurringCharge(
            user_id=user.id,
            series_key="OLD_NOISE|legacy",
            merchant_key="OLD_NOISE",
            display_name="Old Noise",
            direction="DBIT",
            source="auto",
            amount=Decimal("15.00"),
            currency="EUR",
            periodicity="MONTHLY",
            status="suggested",
            user_confirmed=False,
            confidence=0.5,
            occurrence_count=2,
            next_predicted_date=date(2027, 1, 5),
            last_seen_date=date(2026, 12, 5),
        )
        confirmed_legacy = RecurringCharge(
            user_id=user.id,
            series_key="OLD_CONFIRMED|legacy",
            merchant_key="OLD_CONFIRMED",
            display_name="Old Confirmed",
            direction="DBIT",
            source="auto",
            amount=Decimal("45.00"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            user_confirmed=True,
            confidence=0.8,
            occurrence_count=3,
            next_predicted_date=date(2027, 1, 5),
            last_seen_date=date(2026, 12, 5),
        )
        db.add_all([orphan_suggested, confirmed_legacy])
        await db.flush()

        await svc.detect_and_upsert(db, user.id, as_of=AS_OF)

        assert orphan_suggested.status == "ended"
        assert orphan_suggested.end_reason == "auto_lapsed"
        assert confirmed_legacy.status == "active"


class TestBasicMutations:
    async def test_confirm_and_dismiss_and_delete(
        self, db: AsyncSession, user: User
    ) -> None:
        today = date.today()
        rc = RecurringCharge(
            user_id=user.id,
            merchant_key="SPOTIFY",
            display_name="Spotify",
            amount=Decimal("9.99"),
            currency="EUR",
            periodicity="MONTHLY",
            status="suggested",
            occurrence_count=2,
            next_predicted_date=today + timedelta(days=15),
            last_seen_date=today - timedelta(days=15),
        )
        db.add(rc)
        await db.flush()

        confirmed = await svc.confirm(db, user.id, rc.id)
        assert confirmed.status == "active"
        assert confirmed.user_confirmed is True

        assert await svc.dismiss(db, user.id, rc.id) is True
        assert rc.status == "rejected"
        assert await svc.dismiss(db, user.id, uuid.uuid4()) is False

        assert await svc.delete(db, user.id, rc.id) is True
        # Auto series becomes rejected on delete (never recreated)
        assert rc.status == "rejected"

        manual = RecurringCharge(
            user_id=user.id,
            merchant_key="MANUAL_INS",
            display_name="Manual Insurance",
            source="manual",
            amount=Decimal("120.00"),
            currency="EUR",
            periodicity="ANNUAL",
            status="active",
            occurrence_count=0,
            next_predicted_date=today + timedelta(days=30),
            last_seen_date=today,
        )
        db.add(manual)
        await db.flush()
        manual_id = manual.id
        assert await svc.delete(db, user.id, manual_id) is True
        assert await svc.get_by_id(db, user.id, manual_id) is None
        assert await svc.delete(db, user.id, uuid.uuid4()) is False
