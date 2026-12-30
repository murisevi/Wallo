"""Which layer decides the category of a movement. Every name is made up."""

from collections.abc import AsyncGenerator
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount
from app.categories.merchant_model import PROMPT_VERSION
from app.categories.models import Category, Merchant
from app.categories.seed import DEFAULT_CATEGORIES, seed_default_categories
from app.categories.service import categorize_batch, correct_category
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal
from tests.transfers.factories import DAY, add_account, add_user

PEOPLE = "Pagos a personas"
CASH, FEES = "Efectivo retirado", "Comisiones bancarias"


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        await seed_default_categories(session)
        yield session


@pytest.fixture
async def account(db: AsyncSession) -> BankAccount:
    return await add_account(db, await add_user(db), "Banco Inventado")


def movement(
    account: BankAccount,
    description: str,
    amount: str = "-9.99",
    *,
    code: str | None = None,
    mcc: str | None = None,
    creditor: str | None = None,
    debtor: str | None = None,
) -> Transaction:
    return Transaction(
        user_id=account.user_id,
        account_id=account.id,
        amount=Decimal(amount),
        currency=account.currency,
        date=DAY,
        description=description,
        bank_transaction_code=code,
        merchant_category_code=mcc,
        creditor_name=creditor,
        debtor_name=debtor,
        credit_debit_indicator="DBIT" if amount.startswith("-") else "CRDT",
        status="BOOK",
    )


async def name_of(db: AsyncSession, transaction: Transaction) -> str | None:
    await categorize_batch(db, [transaction], transaction.user_id)
    return await db.scalar(
        select(Category.name).where(Category.id == transaction.category_id)
    )


@pytest.mark.parametrize(
    ("description", "fields", "expected"),
    [
        # The name of a person is never read as the name of a shop.
        ("To Ana Netflix", {"code": "TRANSFER"}, PEOPLE),
        ("TRANSFERENCIA A FAVOR DE ANA NETFLIX CONCEPTO cena rica", {}, PEOPLE),
        ("BIZUM A FAVOR DE ANA IKEA CONCEPTO: Sin concepto", {}, PEOPLE),
        ("MobilePay Ana Inventada", {"code": "NTAV-NTAV"}, PEOPLE),
        ("MobilePay Ana Inventada", {"code": "NTAV-NTAV", "mcc": "4829"}, PEOPLE),
        ("Overførsel til Ana", {"code": "ICDT-DMCT"}, PEOPLE),
        # What it was for, if the bank writes it apart and all of it is clear.
        (
            "TRANSFERENCIA A FAVOR DE ANA INVENTADA CONCEPTO mi parte de la cena",
            {},
            "Restaurantes y Bares",
        ),
        ("BIZUM A FAVOR DE ANA INVENTADA CONCEPTO: Alquiler mayo", {}, "Vivienda"),
        ("BIZUM A FAVOR DE ANA INVENTADA CONCEPTO: cena y taxi", {}, PEOPLE),
        ("BIZUM A FAVOR DE ANA INVENTADA CONCEPTO: comida", {}, PEOPLE),
        ("BIZUM A FAVOR DE ANA CENA CONCEPTO: Sin concepto", {}, PEOPLE),
        ("To Ana Cena", {"code": "TRANSFER"}, PEOPLE),
        # A company is not a person, and a transfer does not say what it sells.
        ("To Netflix Inventada GmbH", {"code": "TRANSFER"}, None),
        ("TRANSFERENCIA A FAVOR DE PISOS IKEA SL CONCEPTO junio", {}, None),
        ("Overførsel", {"code": "ICDT-DMCT", "creditor": "Inventada A/S"}, None),
        # The broker keeps its own category.
        ("TRANSFERENCIA A IBKR INVENTADA LIMITED", {}, "Inversión"),
        # Cash and fees do not depend on where they happened.
        ("Cash withdrawal at Mercadona", {"code": "ATM"}, CASH),
        ("RETIRADA DE EFECTIVO EN CAJERO AUTOMATICO 0049737", {}, CASH),
        ("Efectivo Inventado", {"code": "CARD_PAYMENT", "mcc": "6011"}, CASH),
        ("Netflix plan fee", {"code": "CHARGE"}, FEES),
        ("Gebyr", {"code": "MDOP-CHRG"}, FEES),
        ("COMISION POR RETIRADA EN CAJERO", {}, FEES),
        ("Ingreso Inventado", {"code": "CAJT-CDPT"}, None),
        # Buying in another currency is not paying a fee, nor is a shop a cash machine.
        ("COMPRA EN KEBAB INVENTADO, COMISION 0,35", {}, "Restaurantes y Bares"),
        ("COMPRA EN CAFE EL CAJERO, MADRID ES", {}, "Restaurantes y Bares"),
        # Nor does a settlement say what it is for.
        ("LIQUIDACION CUENTA", {}, None),
        ("Chargeback Inventado", {"code": "CHARGEBACK"}, None),
        # Shops, by the code of the bank or by the sentence.
        ("Mercadona", {"code": "CARD_PAYMENT"}, "Alimentación"),
        ("Tienda X", {"code": "NTAV-NTAV", "mcc": "5411"}, "Alimentación"),
        ("Kiosk X", {"mcc": "5813"}, "Restaurantes y Bares"),
        ("Kiosk X", {"code": "CARD_PAYMENT", "mcc": "4829"}, None),
        # The other names in a movement do not count.
        (
            "Kiosk X",
            {"code": "CARD_PAYMENT", "creditor": "Kiosk X", "debtor": "Ana Ikea"},
            None,
        ),
        ("COMPRA BIZUM IKEA, MADRID ES", {}, "Muebles y hogar"),
        ("RECIBO ENDESA ENERGIA", {}, "Suministros"),
        # A policy is not a visit to the doctor.
        ("RECIBO SANITAS INVENTADA", {}, "Seguros"),
        ("COMPRA SANITAS DENTAL INVENTADA, MADRID ES", {}, "Salud"),
        ("Peluqueria Inventada", {"code": "CARD_PAYMENT"}, "Cuidado personal"),
        ("Peluqueria Canina Inventada", {"code": "CARD_PAYMENT"}, "Mascotas"),
        # PayPal says nothing about what was bought; the shop after it, yes.
        ("RECIBO PAYPAL EUROPE S.A.R.L. ET CIE S.C.A", {}, None),
        ("COMPRA PAYPAL *IKEA, MADRID ES", {}, "Muebles y hogar"),
        # Words that are too common to be a supermarket or a cinema.
        ("COMPRA CASH INVENTADO, MADRID ES", {}, None),
        # They sell a bit of everything, whatever their code says.
        ("COMPRA NORMAL, MADRID ES", {}, None),
        ("Flying Tiger", {"code": "CARD_PAYMENT", "mcc": "5712"}, None),
        # Travelling has its own category.
        ("Ryanair", {"code": "CARD_PAYMENT"}, "Viajes"),
        # Nothing says that this is a shop.
        ("Mercadona", {}, None),
    ],
)
async def test_expenses(
    db: AsyncSession,
    account: BankAccount,
    description: str,
    fields: dict[str, str],
    expected: str | None,
) -> None:
    transaction = movement(account, description, **fields)

    assert await name_of(db, transaction) == expected
    if expected is None:
        assert transaction.suggested_category_id is None


@pytest.mark.parametrize(
    ("description", "fields", "expected"),
    [
        ("From Ana Netflix", {"code": "TRANSFER"}, "Transferencias recibidas"),
        ("BIZUM DE ANA INVENTADA CONCEPTO b", {}, "Transferencias recibidas"),
        ("MobilePay Ana", {"code": "NTAV-NTAV"}, "Transferencias recibidas"),
        ("Ikea", {"code": "CARD_REFUND"}, "Devoluciones"),
        ("Ikea", {"code": "CCRD-POSD", "mcc": "5712"}, "Devoluciones"),
        ("ANULACION COMPRA EN IKEA, MADRID ES", {}, "Devoluciones"),
        ("TRANSFERENCIA DE INVENTADA SL CONCEPTO NOMINA", {}, "Nómina"),
        ("Lønoverførsel", {"code": "RCDT-SALA"}, "Nómina"),
        ("Salary march", {"code": "TRANSFER"}, "Nómina"),
        # In the name of a company, it says nothing of this money.
        (
            "Overførsel",
            {"code": "ICDT-DMCT", "debtor": "Payroll Inventada A/S"},
            "Transferencias recibidas",
        ),
        ("DEVOLUCION SALARY INVENTADA", {}, "Devoluciones"),
        # Money given back by the bank is not a fee.
        ("BONIFICACION COMISION", {}, "Devoluciones"),
        ("Cash deposit", {"code": "CAJT-CDPT"}, None),
        # A top-up or some interest may be many things.
        ("Apple Pay top-up by *2222", {"code": "TOPUP"}, None),
        ("Interest", {"code": "INTEREST"}, None),
    ],
)
async def test_income(
    db: AsyncSession,
    account: BankAccount,
    description: str,
    fields: dict[str, str],
    expected: str | None,
) -> None:
    transaction = movement(account, description, "9.99", **fields)

    assert await name_of(db, transaction) == expected


@pytest.mark.parametrize(
    ("description", "corrected_to"),
    [
        ("BIZUM A FAVOR DE ANA INVENTADA CONCEPTO: Sin concepto", "Salud"),
        ("RETIRADA DE EFECTIVO EN CAJERO SUCURSAL INVENTADA", "Regalos"),
    ],
)
async def test_what_the_user_taught_wins_over_the_kind_of_movement(
    db: AsyncSession, account: BankAccount, description: str, corrected_to: str
) -> None:
    categories = await seed_default_categories(db)
    corrected, stored = movement(account, description), movement(account, description)
    db.add_all([corrected, stored])
    await db.flush()

    await correct_category(
        db,
        account.user_id,
        corrected.id,
        categories[corrected_to],
        apply_to_similar=True,
    )

    # Both the one that was already there and the next one that arrives.
    await db.refresh(stored)
    assert await name_of(db, stored) == corrected_to
    assert await name_of(db, movement(account, description)) == corrected_to


@pytest.mark.parametrize(
    ("amount", "name", "others"),
    [
        # What a shop returns is not another purchase.
        ("-1.00", "Educación", ["Educación", None]),
        ("1.00", "Nómina", [None, "Nómina"]),
    ],
)
async def test_a_correction_reaches_the_movements_in_the_same_direction(
    db: AsyncSession,
    account: BankAccount,
    amount: str,
    name: str,
    others: list[str | None],
) -> None:
    description = "COMPRA TIENDA INVENTADA, MADRID ES"
    categories = await seed_default_categories(db)
    corrected = movement(account, description, amount)
    stored = [movement(account, description, other) for other in ("-2.00", "2.00")]
    db.add_all([corrected, *stored])
    await db.flush()

    _, also_updated = await correct_category(
        db, account.user_id, corrected.id, categories[name]
    )

    assert also_updated == 1
    for transaction, expected in zip(stored, others, strict=True):
        await db.refresh(transaction)
        assert transaction.category_id == (expected and categories[expected])


async def test_changing_your_mind_is_not_a_contradiction(
    db: AsyncSession, account: BankAccount
) -> None:
    categories = await seed_default_categories(db)
    description = "COMPRA TIENDA INVENTADA, MADRID ES"
    corrected, stored = movement(account, description), movement(account, description)
    db.add_all([corrected, stored])
    await db.flush()

    for name in ("Educación", "Regalos"):
        await correct_category(
            db, account.user_id, corrected.id, categories[name], apply_to_similar=True
        )

    await db.refresh(stored)
    assert stored.category_id == categories["Regalos"]
    assert await name_of(db, movement(account, description)) == "Regalos"


async def test_paypal_alone_teaches_nothing(
    db: AsyncSession, account: BankAccount
) -> None:
    """Each of those receipts is another shop."""
    categories = await seed_default_categories(db)
    description = "RECIBO PAYPAL EUROPE S.A.R.L. ET CIE S.C.A"
    corrected, stored = movement(account, description), movement(account, description)
    db.add_all([corrected, stored])
    await db.flush()

    await correct_category(db, account.user_id, corrected.id, categories["Ropa"])

    await db.refresh(stored)
    assert stored.category_id is None
    assert await name_of(db, movement(account, description)) is None


async def test_a_weak_word_only_suggests_and_does_not_hide_the_code(
    db: AsyncSession, account: BankAccount
) -> None:
    alone = movement(account, "Bar Inventado", code="CARD_PAYMENT")
    with_code = movement(account, "Bar Inventado", code="CARD_PAYMENT", mcc="7832")

    assert await name_of(db, alone) is None
    assert alone.suggested_categorization_method == "keyword_suggested"
    assert await name_of(db, with_code) == "Ocio"
    assert with_code.suggested_category_id is None


async def suggestion_of(db: AsyncSession, transaction: Transaction) -> str | None:
    assert await name_of(db, transaction) is None
    return await db.scalar(
        select(Category.name).where(Category.id == transaction.suggested_category_id)
    )


@pytest.mark.parametrize(
    ("description", "fields", "expected"),
    [
        ("Glovo", {"code": "CARD_PAYMENT", "mcc": "5411"}, "Restaurantes y Bares"),
        ("Discoteca Inventada", {"code": "CARD_PAYMENT"}, "Ocio"),
        # What only the user knows is never decided for them.
        ("MediaMarkt", {"code": "CARD_PAYMENT"}, "Otros gastos"),
        ("Kiosk X", {"code": "CARD_PAYMENT", "mcc": "5992"}, "Regalos"),
        # It may be a subscription, or something bought once.
        ("Kiosk X", {"code": "CARD_PAYMENT", "mcc": "5815"}, "Suscripciones"),
        ("Overdraft", {"code": "INTEREST"}, FEES),
    ],
)
async def test_what_is_only_suggested(
    db: AsyncSession,
    account: BankAccount,
    description: str,
    fields: dict[str, str],
    expected: str,
) -> None:
    transaction = movement(account, description, **fields)
    assert await suggestion_of(db, transaction) == expected


async def test_a_category_of_the_user_is_not_that_of_the_system(
    db: AsyncSession, account: BankAccount
) -> None:
    """Also if they are called the same."""
    mine = Category(
        name="Alimentación",
        icon="x",
        type="expense",
        is_custom=True,
        user_id=account.user_id,
    )
    db.add(mine)
    await db.flush()
    transaction = movement(account, "Mercadona", code="CARD_PAYMENT")

    assert await name_of(db, transaction) == "Alimentación"
    assert transaction.category_id != mine.id


async def add_profile(
    db: AsyncSession,
    key: str,
    category: str,
    confidence: float,
    *,
    version: int = PROMPT_VERSION,
    brand: str | None = None,
) -> None:
    category_id = await db.scalar(select(Category.id).where(Category.name == category))
    db.add(
        Merchant(
            key=key,
            name=key,
            payment_type="card",
            status="done",
            category_id=category_id,
            confidence=confidence,
            prompt_version=version,
            brand=brand,
        )
    )
    await db.flush()


@pytest.mark.parametrize(
    ("name", "confidence", "mcc", "expected"),
    [
        # What Wallo knows by itself goes first, and the code of the bank last.
        ("Mercadona", 1.0, None, ("Alimentación", "global_dict")),
        ("Kebab Inventado", 1.0, None, ("Restaurantes y Bares", "keyword_rule")),
        ("Kiosk Inventado", 0.75, "5411", ("Ropa", "merchant_profile")),
        ("Kiosk Inventado", 0.74, "5411", ("Alimentación", "mcc")),
        # Without anything better, the most likely suggestion.
        ("Kiosk Inventado", 0.74, None, ("Ropa", "merchant_suggested")),
        ("Bar Inventado", 0.74, None, ("Ropa", "merchant_suggested")),
        ("Bar Inventado", 0.1, None, ("Restaurantes y Bares", "keyword_suggested")),
    ],
)
async def test_the_place_of_the_profile(
    db: AsyncSession,
    account: BankAccount,
    name: str,
    confidence: float,
    mcc: str | None,
    expected: tuple[str, str],
) -> None:
    await add_profile(db, name.upper(), "Ropa", confidence)
    transaction = movement(account, name, code="CARD_PAYMENT", mcc=mcc)

    assigned = await name_of(db, transaction)

    suggested = await db.scalar(
        select(Category.name).where(Category.id == transaction.suggested_category_id)
    )
    is_suggestion = expected[1].endswith("suggested")
    assert (assigned, suggested) == (
        (None, expected[0]) if is_suggestion else (expected[0], None)
    )
    assert expected[1] == (
        transaction.suggested_categorization_method
        if is_suggestion
        else transaction.categorization_method
    )


@pytest.mark.parametrize(
    ("sells", "code", "assigned", "suggested"),
    [
        # It was the category of the furniture too.
        ("Vivienda", "CARD_PAYMENT", None, "Muebles y hogar"),
        ("Vivienda", "RDDT-ESDD", None, "Vivienda"),
        ("Otros gastos", "CARD_PAYMENT", None, "Otros gastos"),
        ("Regalos", "CARD_PAYMENT", None, "Regalos"),
        # The others mean the same as always.
        ("Ropa", "CARD_PAYMENT", "Ropa", None),
    ],
)
async def test_a_profile_of_the_former_categories(
    db: AsyncSession,
    account: BankAccount,
    sells: str,
    code: str,
    assigned: str | None,
    suggested: str | None,
) -> None:
    await add_profile(db, "KIOSK INVENTADO", sells, 0.95, version=1)
    transaction = movement(account, "Kiosk Inventado", code=code)

    if assigned:
        assert await name_of(db, transaction) == assigned
    else:
        assert await suggestion_of(db, transaction) == suggested


async def test_a_chain_does_not_mix_what_its_category_meant(
    db: AsyncSession, account: BankAccount
) -> None:
    """One is a residence and the other a shop of furniture, with the same brand."""
    for name, sells, version in (
        ("Domex Norte", "Vivienda", 1),
        ("Domex Sur", "Vivienda", 1),
        ("Domex Este", "Vivienda", 2),
        ("Ropex Norte", "Ropa", 1),
        ("Ropex Sur", "Ropa", 2),
    ):
        await add_profile(
            db, name.upper(), sells, 0.95, version=version, brand=name.split()[0]
        )
    categories = await seed_default_categories(db)
    for name in ("Domex Norte", "Ropex Norte"):
        corrected = movement(account, name, code="CARD_PAYMENT")
        db.add(corrected)
        await db.flush()
        await correct_category(
            db, account.user_id, corrected.id, categories["Educación"]
        )

    async def card(name: str) -> str | None:
        return await name_of(db, movement(account, name, code="CARD_PAYMENT"))

    assert await card("Domex Sur") == "Educación"
    assert await card("Domex Este") == "Vivienda"
    # Clothes were always clothes.
    assert await card("Ropex Sur") == "Educación"


async def test_a_profile_is_only_for_what_was_bought(
    db: AsyncSession, account: BankAccount
) -> None:
    await add_profile(db, "KIOSK INVENTADO", "Ropa", 1.0)

    for amount, code, expected in (
        ("-1.00", "CARD_PAYMENT", "Ropa"),
        ("-1.00", "TRANSFER", PEOPLE),
        ("1.00", "CARD_REFUND", "Devoluciones"),
        ("1.00", "TRANSFER", "Transferencias recibidas"),
    ):
        transaction = movement(account, "Kiosk Inventado", amount, code=code)
        assert await name_of(db, transaction) == expected
        assert bool(transaction.merchant_key) == (expected == "Ropa")


async def test_seeding_twice_adds_nothing(db: AsyncSession) -> None:
    first = await seed_default_categories(db)
    second = await seed_default_categories(db)

    assert first == second
    assert {PEOPLE, "Viajes"} < set(first)
    total = await db.scalar(select(func.count()).select_from(Category))
    assert total == len(DEFAULT_CATEGORIES)
