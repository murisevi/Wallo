"""What reaches Claude, read from the bytes of each request. Nothing leaves the test."""

import json
import random
from collections.abc import AsyncGenerator, Awaitable, Callable
from decimal import Decimal
from itertools import batched
from string import ascii_uppercase
from typing import Any

import httpx2
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount
from app.categories.history import preview
from app.categories.merchant_model import (
    MerchantModel,
    ModelUnavailableError,
    Question,
    build_merchant_model,
)
from app.categories.merchant_profiles import question_about, run_round
from app.categories.models import Category, Merchant
from app.categories.seed import seed_default_categories
from app.categories.service import correct_category, read_merchant
from app.config import settings
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import update_transaction_category
from app.transfers.models import Transfer
from tests.categories.test_cascade import movement
from tests.categories.test_merchant_model import answer, message
from tests.categories.test_merchant_profiles import raw, sync
from tests.conftest import TestSessionLocal
from tests.transfers.factories import add_account, add_user

DIRECT_DEBIT = "RDDT-PMDD"


class Claude:
    """Keeps what it receives, and answers the same about every shop."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []
        self.status = 200
        self.meanwhile: Callable[[], Awaitable[None]] | None = None
        self.model = MerchantModel(
            "clave", transport=httpx2.MockTransport(self._reply), max_retries=0
        )

    async def _reply(self, request: httpx2.Request) -> httpx2.Response:
        self.bodies.append(request.content)
        if self.meanwhile:
            await self.meanwhile()
        answers = [answer(shop["i"]) for shop in self._shops(request.content)]
        return httpx2.Response(self.status, json=message(answers))

    @staticmethod
    def _shops(body: bytes) -> list[dict[str, Any]]:
        return json.loads(json.loads(body)["messages"][0]["content"])

    @property
    def names(self) -> list[str]:
        return [shop["comercio"] for body in self.bodies for shop in self._shops(body)]


@pytest.fixture
async def claude() -> AsyncGenerator[Claude, None]:
    double = Claude()
    yield double
    await double.model.close()


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        await seed_default_categories(session)
        yield session


@pytest.fixture
async def account(db: AsyncSession) -> BankAccount:
    """Its holder is Ana Perez Gomez."""
    return await add_account(db, await add_user(db), "Banco Inventado")


async def category(db: AsyncSession, name: str) -> Any:
    return await db.scalar(select(Category.id).where(Category.name == name))


async def ask_task(model: MerchantModel) -> None:
    await run_round(TestSessionLocal, model)


async def ask_history(model: MerchantModel) -> None:
    await preview(TestSessionLocal, model)


both = pytest.mark.parametrize("ask", [ask_task, ask_history])

PEOPLE = [
    # Money sent to somebody, whatever the code of the bank says.
    ("BIZUM A FAVOR DE Ada Uno", {"merchant_category_code": "5999"}),
    ("TRANSFERENCIA A FAVOR DE Ada Dos CONCEPTO CERO", {}),
    ("A FAVOR DE Ada Ocho", {"merchant_category_code": "4829"}),
    ("MobilePay Ada Nueve", {"merchant_category_code": "5812"}),
    ("Ada Diez", {"merchant_category_code": "6012"}),
    ("Payment to Zoe Tres", {}),
    ("Payment to Zoe Tres 17/03", {}),
    ("Pago a Zoe Tres", {}),
    ("Pago a Zoe Tres 17/03", {}),
    ("Pagado a Zoe Tres 123456", {}),
    ("PAGO A ZOE TRES CONCEPTO CENA", {"creditor_name": "Zoe Tres"}),
    ("Envío de dinero a Vera Luna", {}),
    ("CONCEPTO CENA", {"creditor_name": "ENVIO_DE_DINERO_A Vera Luna"}),
    ("Betaling til Vera Luna", {"creditor_name": "Vera Luna"}),
    ("- To Vera Luna", {}),
    ("PAGO MÓVIL ENTRE PARTICULARES: Vera Luna 12,40 EUR", {}),
    ("PAGO MÓVIL P2P Vera Luna 12,40 EUR", {}),
    ("PAGO MÓVIL P2P 12,40 EUR", {"creditor_name": "Vera Luna"}),
    # Somebody who works alone, in their own name.
    ("SumUp *Ada Tres", {}),
    ("Zettle_*Ada Once", {}),
    ("Ada Doce", {"creditor_name": "SQUARE *Ada Doce"}),
    ("SP *Zoe Tres 17/03", {"creditor_name": "Zoe Tres 17/03"}),
    ("SQ *Zoe Tres", {"creditor_name": "Zoe Tres"}),
    ("COMPRA SQ *Zoe Tres, MADRID ES", {"creditor_name": "Zoe Tres"}),
    ("Zoe Tres", {"creditor_name": "SQ *Zoe Tres"}),
    ("Zunexa *Zoe Tres", {"creditor_name": "Zoe Tres"}),
    ("SP Zoe Tres", {}),
    ("RECIBO Ada Trece", {"bank_transaction_code": DIRECT_DEBIT}),
    # The holder of the account, with any of their words.
    ("Zetix Ada Cuatro", {"debtor_name": "Ada Cuatro Ruiz"}),
    ("Zetux Ada-Cinco", {"debtor_name": "Ada Cinco"}),
    ("Zetax AdaCinco", {"debtor_name": "Ada Cinco"}),
    ("Tienda O’Neil 17/03", {"debtor_name": "Eli O Neil"}),  # noqa: RUF001
    ("Tienda O Neil", {"debtor_name": "Eli O'Neil"}),
    ("Tienda ONeil", {"debtor_name": "Eli O-Neil"}),
    ("TiendaONeil", {"debtor_name": "Eli O'Neil"}),
    ("Tienda O-Neil", {"debtor_name": "Eli ONeil"}),
    ("Zetex Pérez", {}),
    ("ZetexPérez", {}),
]
# None of their letters can stay behind.
BANK_DATA = [
    ("Zetox GB12 BLZZ 1234 5698 7654 32", {}),
    ("Zetox GB 12 BLZZ 1234 5698 7654 32", {}),
    ("Zetox G B 1 2 B L Z Z 1 2 3 4 5 6 9 8 7 6 5 4 3 2", {}),
    ("Zetox GB_12-BLZZ*1234/5698 7654.32", {}),
    ("ZetoxGB 12 BLZZ 1234 5698 7654 32", {}),
    ("Zetox GB12 BLZZ 1", {}),  # The bank cut it
    ("COMPRA ZETOX GB 12 BLZZ, 1234 5698 7654 32", {}),
    ("Zetox ES 12 3456 7890 1234 5678 9012", {}),
    ("Zetox", {"creditor_name": "Zetox ES 12 3456 7890 1234 5678 9012"}),
    ("Lunex DE12 3456 7890 1234 5678 91", {"bank_transaction_code": DIRECT_DEBIT}),
    ("Trux **** 1111", {}),
    ("Trux * * * * 1111", {}),
    ("Trux 4111 11** **** 1111", {}),
    ("Trux 4111 11XX XXXX 1111", {}),
    ("Trux XXXX1111", {}),
    ("COMPRA TRUX, **** 1111, MADRID ES", {}),
    ("Trux Visa •1234", {}),
    ("Trux Visa *1234", {}),
    ("Trux", {"creditor_name": "Trux •1234"}),
    ("Lunex ada@example.com", {}),
    # The first word has more than the number of a brand.
    ("A1B2C3D4E5 Zetox", {}),
    ("Zetox1234567 Lunex", {}),
    ("Trux4111 1111 1111 1111", {}),
    ("1234 Zetox", {}),
    ("41 11 11 11 11 11 11 11 Zetox", {}),
    ("17/03 Zetox", {}),
    ("9,50 Zetox", {}),
    ("Zetox9.50 Lunex", {}),
    ("17/03 18:45", {}),
    # Without the number, the name is of a person.
    ("SumUp *Ada Tres 17/03", {}),
    ("Zetox *Ada Tres 0123456789", {}),
    ("Zetex Pérez 17/03", {}),
]


@both
@pytest.mark.parametrize(("description", "fields"), PEOPLE + BANK_DATA)
async def test_only_the_name_of_a_shop_leaves(
    db: AsyncSession,
    account: BankAccount,
    claude: Claude,
    description: str,
    fields: dict[str, Any],
    ask: Callable[[MerchantModel], Awaitable[None]],
) -> None:
    await sync(db, account, raw(description, **fields), raw("Kiosk Inventado"))

    await ask(claude.model)

    assert claude.names == ["Kiosk Inventado"]
    # There is not even a profile, because everybody shares them.
    assert (await db.scalars(select(Merchant.key))).all() == ["KIOSK INVENTADO"]


@both
@pytest.mark.parametrize(
    ("description", "fields", "expected"),
    [
        ("SumUp *Cafe Zetox", {}, "Cafe Zetox"),
        ("SumUp *Zoe Tres Bar", {}, "Zoe Tres Bar"),
        (
            "RECIBO Zetox Lunex SL",
            {"bank_transaction_code": DIRECT_DEBIT},
            "Zetox Lunex",
        ),
        ("Zetox", {"creditor_name": "ZETOX", "debtor_name": "Ada Cuatro"}, "Zetox"),
        # An ordinary terminal does not say that somebody works alone.
        ("concepto cena", {"creditor_name": "Zoe Uno"}, "Zoe Uno"),
        # Neither initials nor articles are the name of the holder.
        ("Zetox E Lunex", {"debtor_name": "Ada E De La Uno"}, "Zetox E Lunex"),
        ("Zetox De La Luna", {"debtor_name": "Ada De La Uno"}, "Zetox De La Luna"),
        # Some brands have a number.
        ("3Zetox", {}, "3Zetox"),
        ("7-Zetox Lunex", {}, "7-Zetox Lunex"),
        ("24 Zetox", {}, "24 Zetox"),
        # Any other word with a number goes away, and then the name can leave.
        ("Zetox 12", {}, "Zetox"),
        ("Zetox 17/03", {}, "Zetox"),
        ("Zetox 18:45 Lunex", {}, "Zetox Lunex"),
        ("Zetox 12,45", {}, "Zetox"),
        ("Zetox 45,90€", {}, "Zetox"),
        ("Zetox 12 45,90", {}, "Zetox"),
        ("Zetox 2026-03-17", {}, "Zetox"),
        ("Zetox 2GO 17/03", {}, "Zetox"),
        ("Zetox REF A1 B2 C3 D4 E5", {}, "Zetox Ref"),
        ("Trux 4111 1111 1111 1111", {}, "Trux"),
        ("Trux 4111-1111-1111-1111", {}, "Trux"),
        ("Trux 600 123 456", {}, "Trux"),
        ("Trux*A0123456789", {}, "Trux"),
        ("Trux_0123456789 Lunex", {}, "Trux Lunex"),
        ("Trux 1B23456CD7", {}, "Trux"),
        ("COMPRA ZETOX, MADRID ES, TARJETA 4000123412341234", {}, "Zetox"),
        ("COMPRA ZETOX, MADRID ES, TARJ. :*123456", {}, "Zetox"),
        ("Tienda Vela 25,- DKK", {"currency": "DKK"}, "Tienda Vela Dkk"),
        ("Zunexa 80.- EUR", {}, "Zunexa Eur"),
        ("Zunexa 75,- kr.", {"currency": "DKK"}, "Zunexa Kr"),
        ("Zunexa 120 MXN", {"currency": "MXN"}, "Zunexa Mxn"),
        ("Zunexa 17th May", {}, "Zunexa May"),
    ],
)
async def test_the_name_of_a_shop_can_leave(
    db: AsyncSession,
    account: BankAccount,
    claude: Claude,
    description: str,
    fields: dict[str, Any],
    expected: str,
    ask: Callable[[MerchantModel], Awaitable[None]],
) -> None:
    await sync(db, account, raw(description, **fields))
    await ask(claude.model)
    assert claude.names == [expected]
    assert (await db.scalars(select(Merchant.name))).all() == [expected.upper()]


# How banks and apps say it, in each language that Wallo reads.
FOR_SOMEBODY = [
    "Pago móvil entre amigos",
    "Pago móvil a",
    "Pago con tarjeta persona a persona",
    "Pago inmediato",
    "Pago móvil beneficiario",
    "Pago móvil solicitud de dinero",
    "Compra a particular",
    "Card payment person-to-person",
    "Card payment peer to peer",
    "Card payment C2C",
    "Card payment friends & family",
    "Card payment family and friends",
    "Card payment recipient",
    "Purchase Zelle",
    "You sent",
    "Kartenzahlung von Person zu Person",
    "Kartenzahlung Freunde und Familie",
    "Kartenzahlung an Privatperson",
    "Kartenzahlung Empfänger",
    "Kartenzahlung Wero",
    "Paiement carte entre particuliers",
    "Paiement carte entre proches",
    "Paiement carte amis et famille",
    "Paiement mobile à",
    "Pagamento POS tra privati",
    "Pagamento POS amici e familiari",
    "Pagamento POS invio denaro",
    "Betaalpas tussen particulieren",
    "Betaalpas aan een vriend",
    "Betaalpas Tikkie",
    "Dankort mellem privatpersoner",
    "Dankort venner og familie",
    "Dankort til",
    "Mobilbetaling til",
    "Varekjøp mellom venner",
    "Kortköp person till person",
    "Kortköp vänner och familj",
    "Korttiosto yksityishenkilö",
    "Korttiosto kaverille",
    "Zakup między osobami",
    "Zakup dla znajomego",
    "Platba kartou mezi přáteli",
    "Platba kartou příjemce",
    "Compra pagamento pessoa a pessoa",
    "Compra amigos e família",
]


def ask_about(description: str, creditor: str | None = None) -> Question | None:
    transaction = Transaction(
        description=description,
        creditor_name=creditor,
        amount=Decimal(-1),
        bank_transaction_code="CARD",
    )
    return question_about(transaction, read_merchant(transaction), [])


@pytest.mark.parametrize("sentence", FOR_SOMEBODY)
def test_what_was_for_somebody_is_not_asked(sentence: str) -> None:
    """Neither with something that goes away with its number, nor without it."""
    for ending in ("", " 12,40 EUR", " 17 MAR", " REF A1"):
        text = f"{sentence} Vera Luna{ending}"
        assert ask_about(text) is None, text
        assert ask_about(text, "Vera Luna") is None, text


@pytest.mark.parametrize(
    "shop",
    [
        "Amigos Zetox",
        "La Familia Zetox",
        "Zetox Friends",
        "Zetox Personal",
        "Pro Zetox",
    ],
)
def test_a_shop_can_have_one_of_those_words(shop: str) -> None:
    for text in (shop, f"COMPRA {shop}, MADRID ES", f"Card payment {shop} 12,40 EUR"):
        assert ask_about(text) is not None, text


SHOPS = ["Zetox", "Tienda Lunex", "Trux Vela Bar", "3Zunexa", "24 Aurex", "7-Zurbax"]


def random_number(chance: random.Random) -> str:
    """Something with numbers that is neither an account nor a hidden card."""
    digits = "".join(chance.choices("0123456789", k=chance.randint(1, 16)))
    day, month = chance.randint(1, 28), chance.randint(1, 12)
    return chance.choice(
        [
            digits,
            " ".join(digits[i : i + 4] for i in range(0, len(digits), 4)),
            "".join(digit + chance.choice("QXZK") for digit in digits),
            f"{chance.randint(1, 999)},{chance.choice(['50', '-'])} MXN",
            f"{day}{chance.choice('/.-')}{month:02}",
            f"2025-{month:02}-{day:02} {day % 24:02}:{month:02}",
        ]
    )


def random_secret(chance: random.Random) -> str:
    """An account or a hidden card, with anything between its characters."""
    digits = "".join(chance.choices("0123456789", k=16))
    if chance.random() < 0.4:
        hidden = chance.choice(["*", "•", "X"]) * chance.randint(2, 8)
        return hidden + chance.choice(["", " ", "-"]) + digits[:4]
    account = chance.choice(["ES", "GB", "DK", "FR"]) + digits[:2]
    account += chance.choice(["", "QXZK"]) + digits[2:]
    if chance.random() < 0.3:
        return "".join(each + chance.choice(["", " ", "-", "_"]) for each in account)
    pieces = [account[:2], account[2:4]]
    pieces += [account[i : i + 4] for i in range(4, len(account), 4)]
    return "".join(each + chance.choice(["", " ", "-", ".", "/"]) for each in pieces)


async def test_whatever_the_bank_writes_the_rule_is_the_same(claude: Claude) -> None:
    """The only number that leaves is one of three digits at most in the first word."""
    chance = random.Random(2025)  # noqa: S311
    texts: list[tuple[str, str, bool]] = []
    for _ in range(3000):
        shop, has_secret = chance.choice(SHOPS), chance.random() < 0.4
        others = [random_number(chance) for _ in range(chance.randint(1, 3))]
        if has_secret:
            others.insert(chance.randint(0, len(others)), random_secret(chance))
        is_first = chance.random() < 0.8
        text = chance.choice([" ", " ", "_", ", "]).join(
            [shop, *others] if is_first else [*others, shop]
        )
        if chance.random() < 0.3:
            text = f"COMPRA {text}, MADRID ES, TARJETA 4000123412341234"
        texts.append((text, shop, has_secret))

    left = 0
    for batch in batched(texts, 20):
        asked = []
        for text, shop, has_secret in batch:
            if question := ask_about(text):
                assert not has_secret, text
                asked.append((question, text, shop))
        before = len(claude.names)
        await claude.model.ask([question for question, _, _ in asked])
        names = claude.names[before:]
        assert len(names) == len(asked)
        for name, (_, text, shop) in zip(names, asked, strict=True):
            first, *others = name.split()
            assert sum(each.isdigit() for each in first) <= 3, text
            assert not any(each.isdigit() for each in "".join(others)), text
            letters = [word for word in name.split() if word.isalpha()]
            assert {*letters} <= {*shop.title().split(), "Mxn"}, text
        left += len(names)
    # And it is not because nothing leaves.
    assert left > len(texts) / 4


async def test_nothing_that_was_waiting_leaves_either(
    db: AsyncSession, account: BankAccount, claude: Claude
) -> None:
    """A profile from before these rules, or that somebody else wrote."""
    await sync(db, account, raw("SumUp *Ada Tres"), raw("Kiosk Inventado"))
    for name in ("ADA TRES", "KIOSK INVENTADO"):
        if not await db.get(Merchant, name):
            db.add(Merchant(key=name, name=f"{name} 4111 1111", payment_type="card"))
    await db.commit()

    await run_round(TestSessionLocal, claude.model)

    assert claude.names == ["Kiosk Inventado"]


async def test_the_model_has_the_last_word(claude: Claude) -> None:
    questions = [
        Question(name, "card")
        for name in (
            "ZETOX 4111 1111",
            "ZETOX 12",
            "1234 ZETOX",
            "ZETOX XXXX 12",
            "PAGO A ADA",
            "KIOSK",
        )
    ]
    answers = await claude.model.ask(questions)

    assert claude.names == ["Kiosk"]
    assert [bool(each) for each in answers] == [False] * 5 + [True]
    await claude.model.ask(questions[:5])
    assert len(claude.bodies) == 1


async def test_what_a_deleted_user_had_is_not_asked_again(
    db: AsyncSession, account: BankAccount, claude: Claude
) -> None:
    ids = await sync(db, account, raw("Kiosk Inventado"), raw("Tienda Inventada"))
    claude.status = 401
    with pytest.raises(ModelUnavailableError):
        await run_round(TestSessionLocal, claude.model)
    assert len(claude.bodies) == 1

    await db.execute(delete(Transaction).where(Transaction.id.in_(ids)))
    await db.execute(delete(User).where(User.id == account.user_id))
    await db.commit()
    claude.status = 200
    await run_round(TestSessionLocal, claude.model)

    assert len(claude.bodies) == 1
    assert (await db.scalars(select(Merchant.key))).all() == []


@both
@pytest.mark.parametrize("change", ["user", "blank", "transfer", "taught"])
async def test_what_changes_between_two_requests_is_not_asked(
    db: AsyncSession,
    account: BankAccount,
    claude: Claude,
    ask: Callable[[MerchantModel], Awaitable[None]],
    change: str,
) -> None:
    ids = await sync(
        db, account, *(raw(f"Zunexa {letter * 3}") for letter in ascii_uppercase[:21])
    )
    user = account.user_id

    async def decide() -> None:
        if len(claude.bodies) > 1:
            return
        async with TestSessionLocal() as other:
            if change == "user":
                await other.execute(delete(Transaction))
                await other.execute(delete(User))
            elif change == "blank":
                await update_transaction_category(
                    other, user, ids[-1], TransactionCategoryUpdate(category_id=None)
                )
            elif change == "transfer":
                other.add(Transfer(user_id=user, outflow_id=ids[-1], reason="manual"))
            else:
                fun = await category(other, "Ocio")
                await correct_category(other, user, ids[-1], fun)
            await other.commit()

    claude.meanwhile = decide
    await ask(claude.model)

    assert len(claude.bodies) == 1
    assert "Zunexa Uuu" not in claude.names


async def test_a_preview_without_a_key_queues_nothing(
    db: AsyncSession, account: BankAccount, claude: Claude
) -> None:
    db.add(movement(account, "Kiosk Inventado", code="CARD_PAYMENT"))  # An old one
    await db.commit()

    await preview(TestSessionLocal, None)
    await run_round(TestSessionLocal, claude.model)

    assert claude.bodies == []


async def test_what_the_user_decides_is_not_asked(
    db: AsyncSession, account: BankAccount, claude: Claude
) -> None:
    chosen, blank, taught, _, sent, _ = await sync(
        db,
        account,
        raw("Aureox"),
        raw("Aurey"),
        raw("Aurez"),
        raw("Aurez"),
        raw("Aurix"),
        raw("Kiosk Inventado"),
    )
    user, fun = account.user_id, await category(db, "Ocio")
    for id_, chosen_id in ((chosen, fun), (blank, None)):
        await update_transaction_category(
            db, user, id_, TransactionCategoryUpdate(category_id=chosen_id)
        )
    await correct_category(db, user, taught, fun)
    db.add(Transfer(user_id=user, outflow_id=sent, reason="manual"))
    await db.commit()

    await preview(TestSessionLocal, claude.model)
    await run_round(TestSessionLocal, claude.model)

    assert claude.names == ["Kiosk Inventado"]


def test_the_console_does_not_ask_from_the_demo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {
        "wallo_isolated_demo": True,
        "enable_banking_environment": "demo",
        "ibkr_flex_environment": "sandbox",
        "exchange_rates_mode": "demo",
        "tiingo_api_token": "",
        "banking_auto_sync": False,
        "merchant_model_api_key": "clave",
    }.items():
        monkeypatch.setattr(settings, name, value)

    with pytest.raises(RuntimeError, match="MERCHANT_MODEL_API_KEY must be empty"):
        build_merchant_model()
