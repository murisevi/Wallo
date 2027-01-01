"""Shops get their category after the sync. The model is simulated: nothing is sent."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount
from app.categories import merchant_profiles
from app.categories.merchant_model import (
    MODEL,
    PROMPT_VERSION,
    Answer,
    MerchantModel,
    ModelUnavailableError,
    Question,
)
from app.categories.merchant_profiles import (
    KEEP_UNUSED,
    ROUND_SIZE,
    run_merchant_profiles,
    run_round,
)
from app.categories.models import Category, Merchant
from app.categories.seed import seed_default_categories
from app.categories.service import correct_category
from app.refunds.models import Refund
from app.refunds.service import match_refunds
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import store_transactions, update_transaction_category
from tests.banking.test_dashboard_cache import FakeRedis
from tests.categories.test_cascade import movement
from tests.conftest import TestSessionLocal
from tests.transfers.factories import ME, add_account, add_user

BAR = Answer("Restaurantes y Bares", 0.9, "KIOSK INVENTADO")
IBAN = "ES7620770024003102575766"


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        await seed_default_categories(session)
        yield session


@pytest.fixture
async def account(db: AsyncSession) -> BankAccount:
    return await add_account(db, await add_user(db), "Banco Inventado")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[timedelta], None]:
    """Moves the time forward."""
    offset = timedelta()

    def forward(by: timedelta) -> None:
        nonlocal offset
        offset += by

    monkeypatch.setattr(
        merchant_profiles, "_now", lambda: datetime.now(timezone.utc) + offset
    )
    return forward


class FakeModel:
    """Answers the same for every shop, or fails."""

    def __init__(
        self,
        answer: Answer | None = BAR,
        *,
        error: Exception | None = None,
        meanwhile: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self.answer = answer
        self.error = error
        self.meanwhile = meanwhile
        self.asked: list[list[str]] = []

    async def ask(self, questions: list[Question]) -> list[Answer | None]:
        self.asked.append([question.name for question in questions])
        if self.meanwhile:
            await self.meanwhile()
        if self.error:
            raise self.error
        return [self.answer] * len(questions)


def raw(description: str, amount: str = "9.99", **fields: Any) -> dict[str, Any]:
    """An expense as the provider of the banks sends it."""
    return {
        "entry_reference": uuid.uuid4().hex,
        "amount": Decimal(amount),
        "currency": "EUR",
        "credit_debit_indicator": "DBIT",
        "status": "BOOK",
        "booking_date": "2025-03-05",
        "remittance_information": [description],
        "bank_transaction_code": "CARD_PAYMENT",
        **fields,
    }


async def sync(
    db: AsyncSession, account: BankAccount, *movements: dict[str, Any]
) -> list[uuid.UUID]:
    await store_transactions(db, account, list(movements))
    await db.commit()
    references = [each["entry_reference"] for each in movements]
    stored = {
        tx.entry_reference: tx.id
        for tx in await db.scalars(
            select(Transaction).where(Transaction.entry_reference.in_(references))
        )
    }
    return [stored[reference] for reference in references]


async def look(db: AsyncSession, transaction_id: uuid.UUID) -> tuple[Any, ...]:
    """Category, method, suggestion and its method, as they are stored."""
    names = {
        id_: name for id_, name in await db.execute(select(Category.id, Category.name))
    }
    row = (
        await db.execute(
            select(
                Transaction.category_id,
                Transaction.categorization_method,
                Transaction.suggested_category_id,
                Transaction.suggested_categorization_method,
            ).where(Transaction.id == transaction_id)
        )
    ).one()
    return names.get(row[0]), row[1], names.get(row[2]), row[3]


GAP = (None, None, None, None)
SOLVED = ("Restaurantes y Bares", "merchant_profile", None, None)


async def test_a_new_shop_gets_its_category_after_the_sync(
    db: AsyncSession, account: BankAccount
) -> None:
    [first] = await sync(db, account, raw("Kiosk Inventado 12"))
    assert await look(db, first) == GAP

    model = FakeModel()
    await run_round(TestSessionLocal, model)

    assert model.asked == [["KIOSK INVENTADO"]]
    assert await look(db, first) == SOLVED
    shop = await db.get(Merchant, "KIOSK INVENTADO")
    assert shop is not None
    assert (shop.status, shop.confidence, shop.brand) == ("done", 0.9, BAR.brand)
    assert (shop.model, shop.prompt_version) == (MODEL, PROMPT_VERSION)

    # From now on, nobody asks again and the syncs do not have to wait.
    [later] = await sync(db, account, raw("Kiosk Inventado 34"))
    assert await look(db, later) == SOLVED
    await run_round(TestSessionLocal, model)
    assert len(model.asked) == 1


@pytest.mark.parametrize("by", ["the model", "the user"])
async def test_what_the_shops_give_back_is_linked_with_their_new_category(
    db: AsyncSession, account: BankAccount, by: str
) -> None:
    """If not, the figures would change with a sync that brings nothing."""
    refund = {"credit_debit_indicator": "CRDT", "bank_transaction_code": "CARD_REFUND"}
    *charges, money, other = await sync(
        db,
        account,
        raw("Kiosk Inventado"),
        raw("Kiosk Inventado"),
        raw("Movimiento", booking_date="2025-03-06", **refund),
        raw("Kiosk Inventado", "1.00"),
    )
    if by == "the user":
        await correct_category(
            db,
            account.user_id,
            other,
            await db.scalar(select(Category.id).where(Category.name == "Educación")),
        )
        # As if they had come while the user was correcting the other one.
        gap = {"category_id": None, "categorization_method": None}
        await db.execute(
            update(Transaction).where(Transaction.id.in_(charges)).values(gap)
        )
    await match_refunds(db, account.user_id)  # Without a category it is in doubt
    await db.commit()
    link = select(Refund.charge_id).where(Refund.refund_id == money)
    assert (await db.execute(link)).scalar_one() is None

    await run_round(TestSessionLocal, FakeModel() if by == "the model" else None)

    assert (await db.execute(link)).scalar_one() == min(charges)


async def test_a_direct_debit_is_asked_as_such(
    db: AsyncSession, account: BankAccount
) -> None:
    await sync(
        db, account, raw("RECIBO ZURBANO INVENTADO SL", bank_transaction_code=None)
    )
    await run_round(TestSessionLocal, FakeModel())

    shop = await db.get(Merchant, "ZURBANO INVENTADO")
    assert shop is not None
    assert (shop.name, shop.payment_type) == ("ZURBANO INVENTADO", "direct_debit")


@pytest.mark.parametrize(
    "model",
    [
        FakeModel(None),
        FakeModel(Answer(None, 0.0, None)),
        FakeModel(error=ModelUnavailableError("HTTP_500")),
        FakeModel(error=ValueError("unexpected")),
        None,
    ],
)
async def test_without_a_usable_answer_the_gap_stays(
    db: AsyncSession, account: BankAccount, model: FakeModel | None
) -> None:
    [movement] = await sync(db, account, raw("Kiosk Inventado"))
    try:
        await run_round(TestSessionLocal, model)
    except (ModelUnavailableError, ValueError):
        assert model is not None
        assert model.error is not None

    assert await look(db, movement) == GAP
    [another] = await sync(db, account, raw("Kiosk Inventado"))
    assert await look(db, another) == GAP


async def test_nothing_about_the_user_is_sent(
    db: AsyncSession, account: BankAccount
) -> None:
    sent: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(500)

    details = {"debtor_name": ME, "value_date": "2025-03-07"}
    await sync(
        db,
        account,
        raw(
            "COMPRA KIOSK INVENTADO, MADRID ES, TARJETA 4000123412341234",
            "123.45",
            **details,
            bank_transaction_code=None,
        ),
        raw("Tienda Inventada", "67.89", creditor_name="Tienda Inventada", **details),
        raw(f"Otra Tienda Inventada {IBAN}", **details),
        # The bank could write the holder where the shop goes.
        raw(f"Tienda {ME}", creditor_name=f"Tienda {ME}", **details),
        # People, cash, transfers and income are not shops.
        raw("BIZUM A FAVOR DE EVA BIZUMISTA", bank_transaction_code=None),
        raw("MobilePay Eva Bizumista", bank_transaction_code="NTAV-NTAV"),
        raw("To Eva Bizumista", bank_transaction_code="TRANSFER"),
        raw("Cash at Eva Bizumista", bank_transaction_code="ATM"),
        raw("Eva Bizumista", credit_debit_indicator="CRDT"),
        raw("Eva Bizumista", bank_transaction_code="CARD_REFUND"),
        raw("Eva Bizumista", bank_transaction_code=None),
        # It is not known who was paid.
        raw("RECIBO PAYPAL EUROPE S.A.R.L. ET CIE S.C.A", bank_transaction_code=None),
    )
    model = MerchantModel("clave", transport=httpx2.MockTransport(reply), max_retries=0)
    with pytest.raises(ModelUnavailableError):
        await run_round(TestSessionLocal, model)
    await model.close()

    [request] = sent
    turn = json.loads(request.content)["messages"][0]["content"]
    assert json.loads(turn) == [
        {"i": 1, "comercio": "Kiosk Inventado", "pago": "tarjeta"},
        {"i": 2, "comercio": "Tienda Inventada", "pago": "tarjeta"},
    ]
    everything = f"{request.url} {request.headers} {request.content.decode()}".lower()
    for private in (
        *ME.lower().split()[1:],  # The first is also inside "panadería"
        "bizumista",
        "4000",
        IBAN.lower(),
        "madrid",
        "123.45",
        "67.89",
        "2025",
        "banco inventado",
        str(account.user_id),
        str(account.id),
    ):
        assert private not in everything, private
    keys = await db.scalars(select(Merchant.key).order_by(Merchant.key))
    assert keys.all() == ["KIOSK INVENTADO", "TIENDA INVENTADA"]


async def test_two_users_share_the_question_but_not_the_corrections(
    db: AsyncSession, account: BankAccount
) -> None:
    other = await add_account(db, await add_user(db), "Otro Banco")
    [mine] = await sync(db, account, raw("Kiosk Inventado"))
    [theirs] = await sync(db, other, raw("KIOSK INVENTADO"))
    model = FakeModel()
    await run_round(TestSessionLocal, model)
    assert len(model.asked) == 1
    assert await look(db, mine) == await look(db, theirs) == SOLVED

    category = await db.scalar(select(Category.id).where(Category.name == "Ocio"))
    assert category is not None
    await correct_category(db, account.user_id, mine, category)
    await db.commit()

    [my_next] = await sync(db, account, raw("Kiosk Inventado"))
    [their_next] = await sync(db, other, raw("Kiosk Inventado"))
    await run_round(TestSessionLocal, model)
    assert await look(db, my_next) == ("Ocio", "merchant_map", None, None)
    assert await look(db, theirs) == await look(db, their_next) == SOLVED
    assert len(model.asked) == 1


async def test_a_doubtful_answer_only_suggests(
    db: AsyncSession, account: BankAccount, clock: Callable[[timedelta], None]
) -> None:
    [movement] = await sync(db, account, raw("Kiosk Inventado"))
    model = FakeModel(Answer("Restaurantes y Bares", 0.74, None))
    await run_round(TestSessionLocal, model)
    suggested = (None, None, "Restaurantes y Bares", "merchant_suggested")
    assert await look(db, movement) == suggested

    [later] = await sync(db, account, raw("Kiosk Inventado"))
    assert await look(db, later) == suggested


async def test_a_profile_that_is_not_enough_does_not_go_on_forever(
    db: AsyncSession, account: BankAccount
) -> None:
    """It still matches the query, so only what changes is worth saving."""
    ids = await sync(db, account, raw("Kiosk Inventado"), raw("Amazon"))
    redis = FakeRedis()

    await run_round(TestSessionLocal, FakeModel(Answer("Regalos", 0.95, None)), redis)

    suggested = (None, None, "Regalos", "merchant_suggested")
    assert [await look(db, id_) for id_ in ids] == [suggested, GAP]
    assert len(redis.deleted) == 1
    for _ in range(2):
        await run_round(TestSessionLocal, FakeModel(), redis)
    assert len(redis.deleted) == 1


async def test_what_was_there_before_the_catalogue_waits_for_somebody(
    db: AsyncSession, account: BankAccount
) -> None:
    before, after = await sync(
        db, account, raw("Kiosk Inventado"), raw("Barex Inventado")
    )
    installed = await db.scalar(
        select(func.max(Category.created_at)).where(Category.user_id.is_(None))
    )
    await db.execute(
        update(Transaction)
        .where(Transaction.id == before)
        .values(created_at=installed - timedelta(days=1))
    )
    # One of the user does not count: they create them when they want.
    db.add(
        Category(
            name="Mía",
            icon="x",
            is_custom=True,
            user_id=account.user_id,
            created_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
    )
    await db.commit()

    await run_round(TestSessionLocal, FakeModel())

    assert await look(db, before) == GAP
    assert await look(db, after) == SOLVED


async def test_only_imported_gaps_can_predate_the_catalogue(
    db: AsyncSession, account: BankAccount
) -> None:
    origin = await add_account(db, account.user_id, "Anterior", status="disconnected")
    recovered, ordinary, manual = await sync(
        db, account, *(raw("Kiosk Inventado") for _ in range(3))
    )
    await db.execute(
        update(Transaction).values(created_at=datetime(2025, 4, 8, tzinfo=timezone.utc))
    )
    await db.execute(
        update(Transaction)
        .where(Transaction.id.in_([recovered, manual]))
        .values(original_account_id=origin.id, original_status="PDNG")
    )
    await db.execute(
        update(Transaction)
        .where(Transaction.id == manual)
        .values(is_manually_corrected=True)
    )
    await db.commit()

    model = FakeModel()
    await run_round(TestSessionLocal, model)

    assert model.asked == [["KIOSK INVENTADO"]]
    assert await look(db, recovered) == SOLVED
    assert await look(db, ordinary) == GAP
    assert await look(db, manual) == GAP


async def test_what_is_already_decided_is_not_looked_at_again(
    db: AsyncSession, account: BankAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    await sync(db, account, raw("Kiosk Inventado"), raw("Unisport Inventado"))
    calls = []
    decide = merchant_profiles.categorize_batch

    async def record(session: AsyncSession, movements: Any, user_id: Any) -> Any:
        calls.append(len(movements))
        return await decide(session, movements, user_id)

    monkeypatch.setattr(merchant_profiles, "categorize_batch", record)
    await run_round(TestSessionLocal, FakeModel(Answer("Ocio", 0.6, None)))
    await run_round(TestSessionLocal, FakeModel())
    assert calls == [2]


async def test_only_the_dashboards_that_change_are_computed_again(
    db: AsyncSession, account: BankAccount
) -> None:
    other = await add_account(db, await add_user(db), "Otro Banco")
    await sync(db, account, raw("Kiosk Inventado"))
    db.add(movement(other, "Tienda Inventada"))  # Without a key: it waits for nobody
    await db.commit()
    redis = FakeRedis()

    await run_round(TestSessionLocal, FakeModel(), redis)
    assert redis.deleted == [f"dashboard:{account.user_id}"]
    await run_round(TestSessionLocal, FakeModel(), redis)
    assert len(redis.deleted) == 1


async def test_no_category_by_hand_is_respected(
    db: AsyncSession, account: BankAccount
) -> None:
    [cleared, chosen] = await sync(
        db, account, raw("Kiosk Inventado"), raw("Kiosk Inventado")
    )
    await update_transaction_category(
        db, account.user_id, cleared, TransactionCategoryUpdate(category_id=None)
    )
    ocio = await db.scalar(select(Category.id).where(Category.name == "Ocio"))
    await update_transaction_category(
        db, account.user_id, chosen, TransactionCategoryUpdate(category_id=ocio)
    )
    await db.commit()

    await run_round(TestSessionLocal, FakeModel())

    assert await look(db, cleared) == GAP
    assert await look(db, chosen) == ("Ocio", "manual", None, None)


async def test_a_correction_made_while_the_model_thinks_wins(
    db: AsyncSession, account: BankAccount
) -> None:
    [movement] = await sync(db, account, raw("Kiosk Inventado"))
    ocio = await db.scalar(select(Category.id).where(Category.name == "Ocio"))
    assert ocio is not None

    async def correct() -> None:
        async with TestSessionLocal() as session:
            await correct_category(session, account.user_id, movement, ocio)
            await session.commit()

    await run_round(TestSessionLocal, FakeModel(meanwhile=correct))
    assert await look(db, movement) == ("Ocio", "manual", None, None)


async def test_a_sync_that_ends_after_the_answer_is_not_forgotten(
    db: AsyncSession, account: BankAccount
) -> None:
    """It decided before there was a profile, and stored its movements after."""
    await sync(db, account, raw("Kiosk Inventado"))
    late: list[uuid.UUID] = []

    async def store() -> None:
        late.extend(await sync(db, account, raw("Kiosk Inventado")))

    await run_round(TestSessionLocal, FakeModel(meanwhile=store))
    assert await look(db, late[0]) == SOLVED


async def test_it_gives_up_after_three_unusable_answers(
    db: AsyncSession, account: BankAccount, clock: Callable[[timedelta], None]
) -> None:
    await sync(db, account, raw("Kiosk Inventado"), raw("Tienda Inventada"))
    model = FakeModel(None)
    waits = []
    for _ in range(3):
        waited = timedelta()
        while True:
            before = len(model.asked)
            await run_round(TestSessionLocal, model)
            if len(model.asked) > before:
                break
            clock(timedelta(minutes=15))
            waited += timedelta(minutes=15)
        waits.append(waited)

    assert timedelta() == waits[0] < waits[1] < waits[2]
    # Together the first time. Then one by one: only one of them may be the problem.
    assert model.asked == [
        ["KIOSK INVENTADO", "TIENDA INVENTADA"],
        *[["KIOSK INVENTADO"], ["TIENDA INVENTADA"]] * 2,
    ]
    assert set(await db.scalars(select(Merchant.status))) == {"failed"}
    clock(timedelta(days=20))
    await run_round(TestSessionLocal, model)
    assert len(model.asked) == 5


async def test_it_gives_up_after_three_answers_that_arrive_cut(
    db: AsyncSession, account: BankAccount, clock: Callable[[timedelta], None]
) -> None:
    await sync(db, account, raw("Kiosk Inventado"))
    sent = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        headers = {"content-type": "application/json"}
        return httpx2.Response(200, content=b'{"id":', headers=headers)

    model = MerchantModel("clave", transport=httpx2.MockTransport(reply), max_retries=0)
    for _ in range(5):
        await run_round(TestSessionLocal, model)
        clock(timedelta(days=2))
    await model.close()

    assert len(sent) == 3
    assert (await db.scalars(select(Merchant.status))).all() == ["failed"]


async def test_a_server_that_stops_while_asking_uses_up_the_attempt(
    db: AsyncSession, account: BankAccount, clock: Callable[[timedelta], None]
) -> None:
    """Otherwise, a shop that always stops it would be asked for ever."""
    await sync(db, account, raw("Kiosk Inventado"))
    model = FakeModel(error=RuntimeError("stopped"))
    for _ in range(5):
        with suppress(RuntimeError):
            await run_round(TestSessionLocal, model)
        clock(timedelta(days=2))

    assert len(model.asked) == 3
    assert (await db.scalars(select(Merchant.status))).all() == ["failed"]


async def test_a_service_out_of_order_does_not_use_up_the_attempts(
    db: AsyncSession, account: BankAccount
) -> None:
    [movement] = await sync(db, account, raw("Kiosk Inventado"))
    broken = FakeModel(error=ModelUnavailableError("HTTP_401"))
    for _ in range(5):
        with pytest.raises(ModelUnavailableError):
            await run_round(TestSessionLocal, broken)

    await run_round(TestSessionLocal, FakeModel())
    assert await look(db, movement) == SOLVED


async def test_many_shops_take_several_rounds(
    db: AsyncSession, account: BankAccount
) -> None:
    letters = "ABCDEFGHIJKLMNOPQRST"
    names = [f"Zz{a}{b} Inventado" for a in letters for b in letters[:6]]
    await sync(db, account, *(raw(name) for name in names))
    all_shops = await merchant_profiles.find_shops(db, limit=None)
    assert len(all_shops) == len(names)
    assert len(await merchant_profiles.find_shops(db)) == ROUND_SIZE
    assert list(await merchant_profiles.find_shops(db, limit=2)) == list(all_shops)[:2]
    model = FakeModel()

    assert await run_round(TestSessionLocal, model) is True
    assert [len(batch) for batch in model.asked] == [20] * 5
    solved = select(func.count()).where(Transaction.category_id.is_not(None))
    assert await db.scalar(solved) == ROUND_SIZE  # They do not wait for the others
    assert await run_round(TestSessionLocal, model) is False
    assert await db.scalar(solved) == len(names)


async def test_a_profile_expires_without_movements(
    db: AsyncSession, account: BankAccount, clock: Callable[[timedelta], None]
) -> None:
    # SQLite ignores ON DELETE CASCADE unless it is asked to enforce it.
    await db.commit()
    await db.execute(text("PRAGMA foreign_keys=ON"))
    other = await add_account(db, await add_user(db), "Otro Banco")
    await sync(db, account, raw("Kiosk Inventado"), raw("Tienda Inventada"))
    await sync(db, other, raw("Tienda Inventada"))
    await run_round(TestSessionLocal, FakeModel())
    await db.execute(delete(User).where(User.id == account.user_id))
    await db.commit()

    async def keys() -> set[str]:
        return set(await db.scalars(select(Merchant.key)))

    # Also with the model turned off.
    await run_round(TestSessionLocal, None)
    clock(KEEP_UNUSED - timedelta(minutes=1))
    await run_round(TestSessionLocal, None)
    assert await keys() == {"KIOSK INVENTADO", "TIENDA INVENTADA"}
    clock(timedelta(minutes=2))
    await run_round(TestSessionLocal, None)
    assert await keys() == {"TIENDA INVENTADA"}


async def test_a_profile_in_use_again_does_not_expire(
    db: AsyncSession, account: BankAccount, clock: Callable[[timedelta], None]
) -> None:
    [movement] = await sync(db, account, raw("Kiosk Inventado"))
    await run_round(TestSessionLocal, FakeModel())
    await db.execute(delete(Transaction).where(Transaction.id == movement))
    await db.commit()
    await run_round(TestSessionLocal, None)
    clock(KEEP_UNUSED / 2)
    await sync(db, account, raw("Kiosk Inventado"))
    await run_round(TestSessionLocal, None)
    clock(KEEP_UNUSED)
    await run_round(TestSessionLocal, None)
    assert await db.scalar(select(func.count()).select_from(Merchant)) == 1


async def stop(task: asyncio.Task[None]) -> None:
    """Wait for it too: it may be in the middle of something with the database."""
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_sync_wakes_the_task_up(
    db: AsyncSession, account: BankAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    rounds: asyncio.Queue[None] = asyncio.Queue()

    async def record(*_: object) -> bool:
        rounds.put_nowait(None)
        return False

    monkeypatch.setattr(merchant_profiles, "run_round", record)
    merchant_profiles.wake()  # Before it starts, it is not an error
    task = asyncio.create_task(run_merchant_profiles(TestSessionLocal, None))
    try:
        await asyncio.wait_for(rounds.get(), 5)
        await asyncio.sleep(0.05)
        assert rounds.empty()
        merchant_profiles.wake()
        await asyncio.wait_for(rounds.get(), 5)
    finally:
        await stop(task)


async def test_a_rejected_key_is_reported_once_and_tried_again(
    db: AsyncSession,
    account: BankAccount,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    [movement] = await sync(db, account, raw("Kiosk Inventado"))
    model = FakeModel(error=ModelUnavailableError("HTTP_401"))
    monkeypatch.setattr(merchant_profiles, "CHECK_EVERY", timedelta(milliseconds=10))
    task = asyncio.create_task(run_merchant_profiles(TestSessionLocal, model))
    try:
        async with asyncio.timeout(5):
            while len(model.asked) < 4:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
            model.error = None  # Somebody has fixed it
            while (await look(db, movement)) != SOLVED:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
    finally:
        await stop(task)

    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings == ["merchant_profiles_unavailable code=HTTP_401"]
    assert "kiosk" not in caplog.text.lower()
