"""Finds out, in the background, what each shop sells.

A sync only writes down the key of the shop in each movement, so it neither waits for
the model nor fails with it. Here each new key gets a profile, which is the same for all
users, and the movements that were waiting for it get their category.

Only the shops of a movement that Wallo has to decide are asked about, and only if their
name can leave: see app.categories.privacy.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.categories.merchant_model import (
    BATCH_SIZE,
    MIN_CONFIDENCE,
    MODEL,
    PROMPT_VERSION,
    Answer,
    ModelUnavailableError,
    Question,
)
from app.categories.merchant_name import Party, clean_name
from app.categories.models import (
    Category,
    CategoryCorrection,
    CategoryRun,
    CategoryRunChange,
    LearnedCategory,
    Merchant,
)
from app.categories.privacy import may_leave, without_numbers
from app.categories.service import (
    categorize_batch,
    follow_what_was_taught,
    lock_corrections,
    not_by_hand,
    read_merchants,
)
from app.core.cache import commit_and_invalidate_dashboard
from app.refunds.service import match_refunds
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

logger = logging.getLogger(__name__)

# Shops to ask for before giving their movements a category.
ROUND_SIZE = 100
# How long to wait after each attempt without a usable answer. After the last one, the
# shop stays without a profile.
RETRY_AFTER = (timedelta(minutes=30), timedelta(hours=6), timedelta(days=1))
CHECK_EVERY = timedelta(minutes=15)
# A profile without movements goes away after this, so nothing of a deleted account
# stays for longer.
KEEP_UNUSED = timedelta(days=30)
# For how long a sync and a correction could have missed each other. Each round looks
# at it, so this is only for a server that was off in between.
MISSED_FOR = timedelta(days=1)

Sessions = async_sessionmaker[AsyncSession]
# Gives what can be asked now, by the key of each shop.
Find = Callable[[AsyncSession], Awaitable[dict[str, Question]]]

_ITS_PROFILE = Merchant.key == Transaction.merchant_key

_wake: asyncio.Event | None = None


class Model(Protocol):
    async def ask(self, questions: list[Question]) -> list[Answer | None]: ...


def wake() -> None:
    """There may be new shops: look now. Without the task below, nothing happens."""
    if _wake is not None:
        _wake.set()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def needs_a_profile() -> ColumnElement[bool]:
    """Movements that Wallo decides, not the user, and that count somewhere."""
    # Whatever their category says: a sync could store it before knowing.
    is_taught = exists().where(
        LearnedCategory.user_id == Transaction.user_id,
        LearnedCategory.merchant_key == Transaction.merchant_key,
        LearnedCategory.is_income.is_(False),
        LearnedCategory.is_ambiguous.is_(False),
    )
    is_connected = exists().where(
        BankAccount.id == Transaction.account_id,
        BankConnection.id == BankAccount.connection_id,
        BankConnection.status != "disconnected",
    )
    return and_(
        Transaction.merchant_key.is_not(None),
        not_by_hand(),
        Transaction.categorization_method.is_distinct_from("merchant_map"),
        ~is_taught,
        ~is_transfer(),
        is_connected,
    )


def question_about(
    transaction: Transaction, shop: Party, holder: Iterable[str | None]
) -> Question | None:
    """Everything that the model will know about a movement. None if it cannot leave."""
    source = without_numbers(shop.source)
    name = shop.name if source == shop.source else clean_name(source)
    can_ask = may_leave(
        name,
        source=source,
        originals=[transaction.description or "", transaction.creditor_name or ""],
        mcc=transaction.merchant_category_code,
        is_bill=shop.type == "direct_debit",
        people=[name for name in (transaction.debtor_name, *holder) if name],
    )
    return Question(name=name, payment_type=shop.type) if can_ask else None


async def find_questions(
    db: AsyncSession, user_id: uuid.UUID
) -> dict[uuid.UUID, tuple[str, Question | None]]:
    """Every movement of the user that can be asked about, now or in another try.

    With the key of its shop, and None if its name cannot leave. ``find_shops`` looks at
    the last movement of each shop and at those that are due, but both things change on
    their own: these are all the names that they can give.
    """
    rows = (
        await db.execute(
            select(Transaction, User.name, BankAccount.name)
            .join(User, User.id == Transaction.user_id)
            .join(BankAccount, BankAccount.id == Transaction.account_id)
            .outerjoin(Merchant, _ITS_PROFILE)
            .where(
                Transaction.user_id == user_id,
                needs_a_profile(),
                or_(Merchant.key.is_(None), Merchant.status == "pending"),
            )
            .order_by(Transaction.id)
        )
    ).all()
    parties = await read_merchants([transaction for transaction, _, _ in rows])
    return {
        transaction.id: (
            transaction.merchant_key or "",
            question_about(transaction, party, holder),
        )
        for (transaction, *holder), party in zip(rows, parties, strict=True)
    }


async def find_shops(
    db: AsyncSession, limit: int | None = ROUND_SIZE
) -> dict[str, Question]:
    """Shops that can be asked about now, by key. Use limit=None for all of them."""
    latest = (
        select(
            Transaction.id,
            func.row_number()
            .over(
                partition_by=Transaction.merchant_key,
                order_by=(Transaction.date.desc(), Transaction.id),
            )
            .label("position"),
        )
        .outerjoin(Merchant, _ITS_PROFILE)
        .where(
            needs_a_profile(),
            or_(
                Merchant.key.is_(None),
                and_(Merchant.status == "pending", Merchant.next_try_at <= _now()),
            ),
        )
        .subquery()
    )
    rows = (
        await db.execute(
            select(Transaction, User.name, BankAccount.name)
            .join(latest, latest.c.id == Transaction.id)
            .join(User, User.id == Transaction.user_id)
            .join(BankAccount, BankAccount.id == Transaction.account_id)
            .where(latest.c.position == 1)
            .order_by(Transaction.merchant_key)
        )
    ).all()
    shops: dict[str, Question] = {}
    parties = await read_merchants([transaction for transaction, _, _ in rows])
    for (transaction, *holder), party in zip(rows, parties, strict=True):
        if limit is not None and len(shops) >= limit:
            break
        question = question_about(transaction, party, holder)
        if question and transaction.merchant_key:
            shops[transaction.merchant_key] = question
    return shops


async def _claim(db: AsyncSession, shops: dict[str, Question]) -> dict[str, Question]:
    """Take some of these shops, so that no other server asks for them. Commits."""
    now = _now()
    is_due = and_(Merchant.status == "pending", Merchant.next_try_at <= now)
    # The last attempt ended without even a wrong answer.
    await db.execute(
        update(Merchant)
        .where(is_due, Merchant.attempts >= len(RETRY_AFTER))
        .values(status="failed")
    )
    if shops:
        # Always in the same order, so that two servers cannot block each other.
        await db.execute(
            insert(Merchant).on_conflict_do_nothing(),
            [
                {
                    "key": key,
                    "name": question.name,
                    "payment_type": question.payment_type,
                    "next_try_at": now,
                }
                for key, question in sorted(shops.items())
            ],
        )
    pending = (
        await db.scalars(
            select(Merchant)
            .where(is_due, Merchant.key.in_(shops))
            .order_by(Merchant.attempts, Merchant.next_try_at, Merchant.key)
            .limit(BATCH_SIZE)
            .with_for_update(skip_locked=True)
        )
    ).all()
    # Alone after a failure: a name that the model rejects must not spoil the others.
    batch = [shop for shop in pending if not shop.attempts] or pending[:1]
    questions = {shop.key: shops[shop.key] for shop in batch}
    for shop in batch:
        shop.name = questions[shop.key].name
        shop.payment_type = questions[shop.key].payment_type
        shop.next_try_at = now + RETRY_AFTER[min(shop.attempts, len(RETRY_AFTER) - 1)]
        shop.attempts += 1
    await db.commit()
    return questions


async def _release(db: AsyncSession, keys: Sequence[str]) -> None:
    """Give back shops that could not be asked for. Commits."""
    await db.execute(
        update(Merchant)
        .where(Merchant.key.in_(keys), Merchant.status == "pending")
        .values(attempts=Merchant.attempts - 1, next_try_at=_now())
    )
    await db.commit()


async def _save(db: AsyncSession, answers: dict[str, Answer | None]) -> None:
    """Fill in the profiles. Commits."""
    categories = {
        name: id_
        for name, id_ in await db.execute(
            select(Category.name, Category.id).where(
                Category.user_id.is_(None), Category.type == "expense"
            )
        )
    }
    shops = await db.scalars(
        select(Merchant)
        .where(Merchant.key.in_(answers))
        .order_by(Merchant.key)
        .with_for_update()
    )
    for shop in shops:
        answer = answers[shop.key]
        if answer is None:
            if shop.attempts >= len(RETRY_AFTER):
                shop.status = "failed"
            continue
        shop.category_id = categories.get(answer.category)
        shop.confidence = answer.confidence
        shop.brand = answer.brand
        shop.model = MODEL
        shop.prompt_version = PROMPT_VERSION
        shop.status = "done" if shop.category_id else "unknown"
    await db.commit()


async def ask_pending(sessions: Sessions, model: Model, find: Find) -> int:
    """Ask for up to ROUND_SIZE of the shops that ``find`` gives. Returns how many.

    They are looked for again before each batch, because the user may have decided them
    or gone meanwhile. No connection to the database is open while the model thinks.
    """
    asked = 0
    while asked < ROUND_SIZE:
        async with sessions() as db:
            questions = await _claim(db, await find(db))
        if not questions:
            break
        try:
            answers = await model.ask(list(questions.values()))
        except ModelUnavailableError:
            async with sessions() as db:
                await _release(db, list(questions))
            raise
        async with sessions() as db:
            await _save(db, dict(zip(questions, answers, strict=True)))
        asked += len(questions)
        logger.info(
            "merchant_profiles_asked shops=%d answered=%d",
            len(questions),
            sum(answer is not None for answer in answers),
        )
    return asked


def was_undone() -> ColumnElement[bool]:
    """It got its former category back, and keeps it."""
    return exists().where(
        CategoryRunChange.transaction_id == Transaction.id,
        CategoryRun.id == CategoryRunChange.run_id,
        CategoryRun.undone_at.is_not(None),
    )


def _is_after_the_catalogue() -> ColumnElement[bool]:
    """It was stored when all the categories of the system were already there.

    New categories bring new rules. Older movements require review via
    app.categories.lot unless they are part of a reviewed import.
    """
    installed = (
        select(func.max(Category.created_at))
        .where(Category.user_id.is_(None), Category.is_custom.is_(False))
        .scalar_subquery()
    )
    return Transaction.created_at >= installed


def _is_waiting() -> ColumnElement[bool]:
    """Movements without a category whose shop now has a profile to look at.

    It needs no mark, and it finds those that a sync stored while the profile was being
    filled in. A few match although they already took it into account, because a profile
    is not always enough: deciding them again changes nothing.
    """
    return and_(
        Transaction.category_id.is_(None),
        Transaction.is_manually_corrected.is_(False),
        ~was_undone(),
        # A recovered movement retains the date it was first stored.
        or_(Transaction.original_account_id.is_not(None), _is_after_the_catalogue()),
        Merchant.status == "done",
        Merchant.category_id.is_not(None),
        or_(
            Merchant.confidence >= MIN_CONFIDENCE,
            Transaction.suggested_category_id.is_(None),
            Transaction.suggested_confidence_score < Merchant.confidence,
        ),
    )


async def follow_corrections(sessions: Sessions, redis: Any | None) -> None:
    """Give what the user taught to the movements that were being stored meanwhile.

    A sync does not see a correction that is not saved yet, nor the correction what the
    sync has not saved. Neither waits for the other: when both are, it is done here.
    """
    since = _now() - MISSED_FOR
    async with sessions() as db:
        user_ids = (
            await db.scalars(
                select(CategoryCorrection.user_id)
                .where(
                    CategoryCorrection.created_at >= since,
                    CategoryCorrection.is_one_off.is_(False),
                )
                .distinct()
            )
        ).all()
    for user_id in user_ids:
        async with sessions() as db:
            await lock_corrections(db, user_id)
            recent = await db.scalars(
                select(Transaction).where(
                    Transaction.user_id == user_id,
                    Transaction.created_at >= since,
                    not_by_hand(),
                    ~was_undone(),
                )
            )
            if await follow_what_was_taught(db, user_id, recent.all()):
                await match_refunds(db, user_id)
                await commit_and_invalidate_dashboard(db, redis, user_id)


async def fill_gaps(sessions: Sessions, redis: Any | None) -> None:
    """Decide again the movements that were waiting for a profile."""
    async with sessions() as db:
        user_ids = (
            await db.scalars(
                select(Transaction.user_id)
                .join(Merchant, _ITS_PROFILE)
                .where(_is_waiting())
                .distinct()
            )
        ).all()
    for user_id in user_ids:
        async with sessions() as db:
            # What the user is correcting right now is theirs: skip it, do not wait.
            waiting = (
                await db.scalars(
                    select(Transaction)
                    .join(Merchant, _ITS_PROFILE)
                    .where(Transaction.user_id == user_id, _is_waiting())
                    .with_for_update(of=Transaction, key_share=True, skip_locked=True)
                )
            ).all()
            await categorize_batch(db, list(waiting), user_id)
            if any(db.is_modified(movement) for movement in waiting):
                await match_refunds(db, user_id)
                await commit_and_invalidate_dashboard(db, redis, user_id)


async def delete_unused(db: AsyncSession) -> None:
    """Forget the shops where nobody has a movement any longer. Commits."""
    now = _now()
    is_used = exists().where(Transaction.merchant_key == Merchant.key)
    for statement in (
        update(Merchant)
        .where(is_used, Merchant.unused_since.is_not(None))
        .values(unused_since=None),
        update(Merchant)
        .where(~is_used, Merchant.unused_since.is_(None))
        .values(unused_since=now),
        delete(Merchant).where(Merchant.unused_since < now - KEEP_UNUSED),
        # Without an answer there is nothing to keep, unless one is on its way.
        delete(Merchant).where(
            Merchant.status == "pending",
            Merchant.next_try_at <= now,
            ~exists().where(_ITS_PROFILE, needs_a_profile()),
        ),
    ):
        await db.execute(statement, execution_options={"synchronize_session": False})
    await db.commit()


async def run_round(
    sessions: Sessions, model: Model | None, redis: Any | None = None
) -> bool:
    """Do what is pending. Returns whether there may be more shops to ask for."""
    await follow_corrections(sessions, redis)
    async with sessions() as db:
        await delete_unused(db)
    asked = 0
    try:
        if model is not None:
            asked = await ask_pending(sessions, model, find_shops)
    finally:
        await fill_gaps(sessions, redis)
    return asked >= ROUND_SIZE


async def run_merchant_profiles(
    sessions: Sessions, model: Model | None, redis: Any | None = None
) -> None:
    """Runs as long as the server does.

    Also without a model: what it answered before still has to expire.
    """
    global _wake
    awake = _wake = asyncio.Event()
    problem = None
    while True:
        awake.clear()
        try:
            if await run_round(sessions, model, redis):
                continue
            problem = None
        except ModelUnavailableError as exc:
            # Once for each problem. It has the reason and never what was sent.
            if str(exc) != problem:
                problem = str(exc)
                logger.warning("merchant_profiles_unavailable code=%s", problem)
            # A new sync would find the same problem.
            await asyncio.sleep(CHECK_EVERY.total_seconds())
            continue
        except Exception as exc:
            logger.error("merchant_profiles_failed code=%s", type(exc).__name__)
        with suppress(TimeoutError):
            await asyncio.wait_for(awake.wait(), CHECK_EVERY.total_seconds())
