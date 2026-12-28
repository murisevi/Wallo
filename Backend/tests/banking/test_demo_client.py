"""T2.2 — The simulated banks go through the same checks as the real ones."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select

from app.banking.demo import DEMO_INSTITUTIONS, DemoEnableBankingClient
from app.banking.models import BankAccount
from app.banking.service import BankingService
from app.config import settings
from app.transactions.models import Transaction
from tests.banking.support import JTI, Sessions, add_user


async def _go_through_the_bank(
    sessions: Sessions,
    demo: Any,
    user_id: uuid.UUID,
    bank: dict[str, Any],
    renews: uuid.UUID | None = None,
) -> uuid.UUID:
    """Connect a bank, or renew it. Returns the connection that is left."""
    async with sessions() as db:
        service = BankingService(db, demo)
        started = await service.initiate_connection(
            user_id,
            bank["name"],
            bank["country"],
            session_jti=JTI,
            operation="renew" if renews else "connect",
            source_connection_id=renews,
        )
        await db.commit()
        code = started["url"].split("code=")[1].split("&")[0]
        accounts = await service.complete_connection(
            user_id, code, state=started["state"], session_jti=JTI
        )
        assert [account.currency for account in accounts] == ["EUR", "DKK"]
        (connection,) = await service.get_connections(user_id)
        assert (connection.bank_name, connection.status) == (bank["name"], "active")
        return connection.id


@pytest.mark.parametrize("bank", DEMO_INSTITUTIONS, ids=lambda bank: bank["name"])
async def test_every_bank_can_be_connected_and_renewed(
    committed: Sessions, monkeypatch: pytest.MonkeyPatch, bank: dict[str, Any]
) -> None:
    monkeypatch.setattr(settings, "enable_banking_environment", "demo")
    demo: Any = DemoEnableBankingClient()
    async with committed() as db:
        user_id = await add_user(db)

    async def stored() -> tuple[set[uuid.UUID], set[uuid.UUID]]:
        async with committed() as db:
            accounts = await db.scalars(select(BankAccount.id))
            movements = await db.scalars(select(Transaction.id))
            return set(accounts), set(movements)

    first = await _go_through_the_bank(committed, demo, user_id, bank)
    before = await stored()
    second = await _go_through_the_bank(committed, demo, user_id, bank, renews=first)

    assert second != first
    # The same accounts and movements, not a copy of them.
    assert await stored() == before
    assert len(before[0]) == 2
    assert len(demo.closed_sessions) == 1


async def test_two_banks_do_not_share_their_accounts() -> None:
    demo = DemoEnableBankingClient()
    ibans = set()
    for bank in DEMO_INSTITUTIONS:
        url = "https://localhost/banking/callback"
        started = await demo.start_authorization(bank["name"], bank["country"], url)
        session = await demo.create_session(started["url"].split("code=")[1])
        assert session["aspsp"] == {"name": bank["name"], "country": bank["country"]}
        ibans |= {account["iban"] for account in session["accounts"]}
    assert len(ibans) == 2 * len(DEMO_INSTITUTIONS)
