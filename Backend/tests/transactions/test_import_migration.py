"""Upgrade with existing movements, protect the imports and downgrade after undo."""

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.recurring_charges.test_migration_and_schema import _migrate
from tests.servers import empty_postgres
from tests.transfers.factories import add_account, add_user

BEFORE, REVISION = "a7c4e1b9d2f6", "b8d6f2ac905e"


async def test_import_migration() -> None:
    async with empty_postgres() as engine, engine.begin() as conn:
        await conn.run_sync(_migrate, BEFORE)
        async with AsyncSession(conn) as db:
            user = await add_user(db)
            active = await add_account(db, user, "One")
            origin = await add_account(db, user, "Two", status="disconnected")
            ids = {"account": active.id, "user": user, "origin": origin.id}
            await db.commit()
        await conn.execute(
            text(
                "INSERT INTO transactions "
                "(account_id, user_id, amount, date, credit_debit_indicator) "
                "VALUES (:account, :user, -8, '2025-02-01', 'DBIT')"
            ),
            ids,
        )
        await conn.run_sync(_migrate, REVISION)
        row = await conn.execute(
            text("SELECT original_account_id, original_status FROM transactions")
        )
        assert row.one() == (None, None)
        with pytest.raises(IntegrityError, match="original_status_has_account"):
            async with conn.begin_nested():
                await conn.execute(
                    text("UPDATE transactions SET original_status='PDNG'")
                )
        await conn.execute(
            text(
                "UPDATE transactions SET original_account_id=:origin, "
                "original_status='PDNG'"
            ),
            ids,
        )
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(
                    text("DELETE FROM bank_accounts WHERE id=:origin"), ids
                )

        async def cannot_downgrade() -> None:
            with pytest.raises(DBAPIError, match="Undo the imports"):
                async with conn.begin_nested():
                    await conn.run_sync(_migrate, BEFORE)

        # Disconnecting the bank hides the import, but it is not undoing it.
        status = text(
            "UPDATE bank_connections SET status=:status WHERE id="
            "(SELECT connection_id FROM bank_accounts WHERE id=:id)"
        )
        await cannot_downgrade()
        await conn.execute(status, {"status": "disconnected", "id": ids["account"]})
        await cannot_downgrade()

        # After undo, a newly created movement remains marked on its hidden account.
        await conn.execute(
            text("UPDATE transactions SET account_id=:origin, original_status=NULL"),
            ids,
        )
        await conn.execute(status, {"status": "active", "id": ids["origin"]})
        await cannot_downgrade()
        await conn.execute(status, {"status": "disconnected", "id": ids["origin"]})
        await conn.run_sync(_migrate, BEFORE)
        columns = await conn.run_sync(lambda c: inspect(c).get_columns("transactions"))
        assert {"original_account_id", "original_status"}.isdisjoint(
            col["name"] for col in columns
        )
        assert (
            await conn.scalar(text("SELECT account_id FROM transactions"))
            == ids["origin"]
        )
