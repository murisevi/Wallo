"""Categorisation service - orchestrates the transaction classification cascade."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import batched

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.categories.catalog import BY_HAND
from app.categories.keyword_rules import match_keyword_rule, match_reason
from app.categories.mcc_mapping import match_mcc_category
from app.categories.merchant_dictionary import (
    is_mixed_shop,
    match_known_merchant,
    suggest_for_mixed_shop,
)
from app.categories.merchant_model import MIN_CONFIDENCE, has_changed
from app.categories.merchant_name import (
    Party,
    find_reason,
    fold,
    is_specific,
    merchant_key,
    names_only_a_gateway,
    read_party,
)
from app.categories.models import (
    Category,
    CategoryCorrection,
    LearnedCategory,
    Merchant,
)
from app.categories.schemas import CategoryResponse, CorrectionScope
from app.refunds.service import match_refunds
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

logger = logging.getLogger(__name__)

# A keyword below this only suggests: it does not affect reports or budgets.
THRESHOLD_AUTO = 0.70
# Values in each query: PostgreSQL does not accept more than 32767.
QUERY_SIZE = 1000


@dataclass(frozen=True, slots=True)
class _Item:
    """What the cascade needs to know about a transaction."""

    description: str
    creditor: str
    debtor: str
    bank_code: str | None
    mcc: str | None
    amount: Decimal

    @classmethod
    def of(cls, transaction: Transaction) -> _Item:
        return cls(
            description=transaction.description or "",
            creditor=transaction.creditor_name or "",
            debtor=transaction.debtor_name or "",
            bank_code=transaction.bank_transaction_code,
            mcc=transaction.merchant_category_code,
            amount=transaction.amount or Decimal(0),
        )

    @property
    def text(self) -> str:
        return fold(f"{self.description} {self.creditor} {self.debtor}")

    def party(self) -> Party:
        return read_party(
            description=self.description,
            creditor=self.creditor,
            debtor=self.debtor,
            bank_code=self.bank_code,
            mcc=self.mcc,
            is_income=self.amount > 0,
        )


@dataclass(frozen=True, slots=True)
class _Decision:
    category_id: uuid.UUID
    confidence: float
    method: str
    suggestion: bool = False


# The key of a merchant, and whether it is about its income.
_Taught = tuple[str, bool]
# The brand and what it sells. Two chains can have the same name. The last value tells
# apart the profiles whose category meant something else: they may not be the same.
_Chain = tuple[str, uuid.UUID | None, bool]


def _chain_of(
    brand: str | None,
    sells: uuid.UUID | None,
    category: str | None,
    version: int | None,
) -> _Chain | None:
    if not brand or not is_specific(merchant_key(brand)):
        return None
    return brand, sells, has_changed(category, version)


@dataclass(frozen=True, slots=True)
class _Profile:
    """What a shop sells, for everyone."""

    category: str | None
    confidence: float
    chain: _Chain | None
    # Its category meant something else, so now it is only good to suggest.
    has_changed: bool


@dataclass(frozen=True)
class _Catalogue:
    """The categories and merchants of a user, for a whole batch."""

    # (name, type) → id. Only those of the system: a custom one with the same name is
    # of the user, who decides what goes there.
    by_name: dict[tuple[str, str], uuid.UUID]
    # What the user taught about a merchant, its expenses and its income apart. The
    # expenses also tell about the other shops of its chain.
    learned: dict[_Taught, uuid.UUID]
    chains: dict[_Chain, uuid.UUID]
    profiles: dict[str, _Profile]


async def _load_catalogue(
    db: AsyncSession, user_id: uuid.UUID, shops: set[str]
) -> _Catalogue:
    categories = (
        await db.execute(
            select(Category.id, Category.name, Category.type)
            .where(Category.user_id.is_(None), Category.is_custom.is_(False))
            # If there are two, the first one that was created, as in the seed.
            .order_by(Category.created_at.desc(), Category.id.desc())
        )
    ).all()
    rules = (
        await db.execute(
            select(
                LearnedCategory,
                Merchant.brand,
                Merchant.category_id,
                Category.name,
                Merchant.prompt_version,
            )
            .outerjoin(Merchant, Merchant.key == LearnedCategory.merchant_key)
            .outerjoin(Category, Category.id == Merchant.category_id)
            .where(LearnedCategory.user_id == user_id)
        )
    ).all()
    of_chain: dict[_Chain, list[LearnedCategory]] = defaultdict(list)
    for rule, brand, category_id, category, version in rules:
        chain = _chain_of(brand, category_id, category, version)
        if chain and not rule.is_income:
            of_chain[chain].append(rule)
    profiles: dict[str, _Profile] = {}
    for keys in batched(sorted(shops), QUERY_SIZE):
        for key, confidence, brand, category_id, category, version in await db.execute(
            select(
                Merchant.key,
                Merchant.confidence,
                Merchant.brand,
                Merchant.category_id,
                Category.name,
                Merchant.prompt_version,
            )
            .outerjoin(Category, Category.id == Merchant.category_id)
            .where(Merchant.key.in_(keys), Merchant.status.in_(("done", "unknown")))
        ):
            profiles[key] = _Profile(
                category,
                confidence or 0.0,
                _chain_of(brand, category_id, category, version),
                has_changed(category, version),
            )
    return _Catalogue(
        by_name={(name, kind): id_ for id_, name, kind in categories},
        learned={
            (rule.merchant_key, rule.is_income): rule.category_id
            for rule, *_ in rules
            if not rule.is_ambiguous
        },
        chains={
            chain: agreed
            for chain, taught in of_chain.items()
            if (agreed := _agreed_category(taught))
        },
        profiles=profiles,
    )


def _agreed_category(rules: Collection[LearnedCategory]) -> uuid.UUID | None:
    """The category of a chain, or None if the user chose several."""
    chosen = {None if rule.is_ambiguous else rule.category_id for rule in rules}
    return chosen.pop() if len(chosen) == 1 else None


def _decide(item: _Item, party: Party, catalogue: _Catalogue) -> _Decision | None:
    """The first layer that is sure, from most to least reliable.

    If none is, the best suggestion. None if there is nothing to say.
    """
    is_income = item.amount > 0
    category_type = "income" if is_income else "expense"

    def say(
        name: str | None, confidence: float, method: str, *, sure: bool = True
    ) -> _Decision | None:
        category_id = catalogue.by_name.get((name, category_type)) if name else None
        if category_id is None:
            return None
        suggestion = not sure or name in BY_HAND
        return _Decision(category_id, confidence, method, suggestion)

    # Without a key there is nothing learned.
    if taught := catalogue.learned.get((party.key, is_income)):
        return _Decision(taught, 1.0, "merchant_map")

    if is_income:
        return say(_income_category(item, party), 0.88, "rule_based")
    # Elsewhere, the names of shops only cause mistakes: "Ana Netflix" is a person.
    if party.type not in ("card", "direct_debit"):
        if party.type == "interest":  # The bank charges it, but it is not a fee
            return say("Comisiones bancarias", 0.60, "keyword_suggested", sure=False)
        return say(_expense_category(item, party), 0.85, "rule_based")

    profile = catalogue.profiles.get(party.key)
    if profile and profile.chain and (taught := catalogue.chains.get(profile.chain)):
        return _Decision(taught, 1.0, "merchant_map")

    # Neither its profile nor its code say what was bought there.
    if is_mixed_shop(party.name):
        guess = suggest_for_mixed_shop(party.name)
        return say(guess, 0.60, "merchant_suggested", sure=False)

    answers = []
    if known := match_known_merchant(party.name):
        answers.append(say(*known, "global_dict"))
    if word := match_keyword_rule(party.name):
        is_sure = word[1] >= THRESHOLD_AUTO
        answers.append(say(*word, "keyword_rule", sure=is_sure))
    if profile:
        is_sure = profile.confidence >= MIN_CONFIDENCE and not profile.has_changed
        sold = profile.category
        if profile.has_changed and sold == "Vivienda" and party.type == "card":
            sold = "Muebles y hogar"  # A rent is hardly ever paid by card
        answers.append(say(sold, profile.confidence, "merchant_profile", sure=is_sure))
    # The code of a bill that only names the gateway is the one of the gateway.
    is_blind = party.type == "direct_debit" and names_only_a_gateway(party.name)
    if not is_blind and (code := match_mcc_category(item.mcc)):
        answers.append(say(*code, "mcc", sure=code[1] >= THRESHOLD_AUTO))

    found = [answer for answer in answers if answer]
    for answer in found:
        if not answer.suggestion:
            return answer
    best = max(found, key=lambda each: each.confidence, default=None)
    if best is None:
        return None
    is_word = best.method == "keyword_rule"
    method = "keyword_suggested" if is_word else "merchant_suggested"
    return replace(best, method=method)


def _classify(
    items: list[_Item], parties: list[Party], catalogue: _Catalogue
) -> list[_Decision | None]:
    """Run the cascade. CPU-bound: call it from a worker thread."""
    return [
        _decide(item, party, catalogue)
        for item, party in zip(items, parties, strict=True)
    ]


def read_merchant(transaction: Transaction) -> Party:
    """Who is on the other side of a transaction."""
    return _Item.of(transaction).party()


async def read_merchants(transactions: Collection[Transaction]) -> list[Party]:
    """Who is on the other side of each one."""
    items = [_Item.of(tx) for tx in transactions]
    return await asyncio.to_thread(lambda: [item.party() for item in items])


def scope_of(party: Party, *, in_transfer: bool = False) -> CorrectionScope:
    """Whether this movement says something about the others of its merchant.

    What somebody is paid for changes each time, and so does what is bought in a shop
    with everything: there it is only learned if the user asks for it.
    """
    if not party.key or in_transfer:
        return "single_only"
    is_shop = party.type in ("card", "direct_debit", "refund", "payroll")
    if is_shop and not is_mixed_shop(party.name):
        return "merchant_default"
    return "single_default"


def _is_for_all(
    scope: CorrectionScope, category: Category, apply_to_similar: bool | None
) -> bool:
    if scope == "single_only":
        return False
    if scope == "single_default" or category.is_one_off:
        return apply_to_similar is True
    return apply_to_similar is not False


async def find_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    category_id: uuid.UUID,
    *,
    current_id: uuid.UUID | None = None,
) -> Category | None:
    """A category that the user can choose now, or that it already had.

    None if it is not theirs. Raises 422 if it is a former one.
    """
    category = await db.scalar(
        select(Category).where(
            Category.id == category_id,
            or_(Category.user_id.is_(None), Category.user_id == user_id),
        )
    )
    if category and not category.selectable and category.id != current_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Esa categoría es antigua y ya no se puede elegir",
        )
    return category


def shop_key(party: Party) -> str | None:
    """The merchant whose profile says what was bought, if it was a purchase."""
    return (party.key or None) if party.is_purchase else None


async def decide_all(
    db: AsyncSession, transactions: Collection[Transaction], user_id: uuid.UUID
) -> tuple[list[str | None], list[_Decision | None]]:
    """The shop and the category of each one, without changing them."""
    # Plain values only: the worker thread must not touch the session's objects.
    items = [_Item.of(tx) for tx in transactions]
    parties = await asyncio.to_thread(lambda: [item.party() for item in items])
    shops = [shop_key(party) for party in parties]
    catalogue = await _load_catalogue(db, user_id, {shop for shop in shops if shop})
    return shops, await asyncio.to_thread(_classify, items, parties, catalogue)


async def categorize_batch(
    db: AsyncSession,
    transactions: list[Transaction],
    user_id: uuid.UUID,
) -> list[Transaction]:
    """Categorise a list of transactions. Returns the same list mutated in-place.

    Costs three queries, and one more for every QUERY_SIZE shops.
    """
    if not transactions:
        return transactions
    shops, decisions = await decide_all(db, transactions, user_id)
    for transaction, shop, decision in zip(transactions, shops, decisions, strict=True):
        transaction.merchant_key = shop
        if decision is None:
            _clear_category_and_suggestion(transaction)
        elif decision.suggestion:
            _assign_suggestion(
                transaction, decision.category_id, decision.confidence, decision.method
            )
        else:
            _assign_category(
                transaction, decision.category_id, decision.confidence, decision.method
            )
    logger.debug(
        "Categorised %d transactions, %d without a category",
        len(transactions),
        sum(1 for tx in transactions if tx.category_id is None),
    )
    return transactions


def not_by_hand() -> ColumnElement[bool]:
    """Movements that the user has not decided one by one: only those can follow."""
    return and_(
        Transaction.is_manually_corrected.is_(False),
        Transaction.categorization_method.is_distinct_from("manual"),
    )


async def lock_corrections(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Teach the merchants of a user one at a time, until the caller commits.

    Two corrections change many movements, and could wait for each other forever. It is
    not the lock of the row of the user: a sync takes that one after writing movements.
    """
    if db.get_bind().dialect.name == "postgresql":
        name = func.hashtextextended(f"corrections {user_id}", 0)
        await db.execute(select(func.pg_advisory_xact_lock(name)))


async def correct_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    transaction_id: uuid.UUID,
    new_category_id: uuid.UUID,
    *,
    apply_to_similar: bool | None = None,
) -> tuple[Transaction, int]:
    """Correct a movement and the others of its merchant, also the next ones.

    ``apply_to_similar`` is what the user chose. Without it, only the others of a shop
    follow: see ``scope_of``. Returns how many others changed. Raises ValueError if the
    transaction or the category is not the user's.
    """
    await lock_corrections(db, user_id)
    transaction = await db.scalar(
        select(Transaction)
        .where(Transaction.id == transaction_id, Transaction.user_id == user_id)
        # The background task must not write at the same time
        .with_for_update(key_share=True)
    )
    if transaction is None:
        raise ValueError(f"Transaction {transaction_id} not found")
    category = await find_category(
        db, user_id, new_category_id, current_id=transaction.category_id
    )
    if category is None:
        raise ValueError(f"Category {new_category_id} not found")

    also_updated = await _correct(
        db, user_id, [(transaction, category)], apply_to_similar
    )

    logger.info(
        "Category corrected: tx=%s -> category=%s (%d additional updated)",
        transaction_id,
        new_category_id,
        also_updated,
    )
    return transaction, also_updated


async def accept_suggestions(
    db: AsyncSession, user_id: uuid.UUID, seen: Mapping[uuid.UUID, uuid.UUID]
) -> dict[str, int]:
    """Accept the category that the user saw as a suggestion for each movement.

    Meanwhile it may have changed, or the user may have decided it somewhere else. The
    others of its merchant only follow if one movement is enough to tell: here nobody
    was asked about it.
    """
    await lock_corrections(db, user_id)
    transactions = await db.scalars(
        select(Transaction)
        .where(
            Transaction.id.in_(seen),
            Transaction.user_id == user_id,
            not_by_hand(),
            ~is_transfer(),
        )
        .order_by(Transaction.id)
        .with_for_update(key_share=True)
    )
    categories = {
        category.id: category
        for category in await db.scalars(
            select(Category).where(
                Category.id.in_(set(seen.values())),
                or_(Category.user_id.is_(None), Category.user_id == user_id),
            )
        )
        if category.selectable
    }
    choices = [
        (transaction, categories[seen[transaction.id]])
        for transaction in transactions
        if transaction.suggested_category_id == seen[transaction.id]
        and seen[transaction.id] in categories
    ]
    also_updated = await _correct(db, user_id, choices)
    return {
        "accepted": len(choices),
        "skipped": len(seen) - len(choices),
        "also_updated": also_updated,
    }


async def _correct(
    db: AsyncSession,
    user_id: uuid.UUID,
    choices: Sequence[tuple[Transaction, Category]],
    apply_to_similar: bool | None = None,
) -> int:
    """Do what the user says of some movements, and learn it for the others.

    First everything that the user said, and then what follows from all of it together:
    that way no choice changes another one. Returns how many others changed.
    """
    in_transfer = set(
        await db.scalars(
            select(Transaction.id).where(
                Transaction.id.in_([transaction.id for transaction, _ in choices]),
                is_transfer(),
            )
        )
    )
    said: dict[_Taught, dict[uuid.UUID, uuid.UUID]] = defaultdict(dict)
    for transaction, category in choices:
        category_id = category.id
        party = read_merchant(transaction)
        is_income = transaction.amount > 0
        scope = scope_of(party, in_transfer=transaction.id in in_transfer)
        # A refund can go to a category of expenses, but only that one: Wallo does not
        # give those categories to what comes in.
        teaches = is_income == (category.type == "income") and _is_for_all(
            scope, category, apply_to_similar
        )
        db.add(
            CategoryCorrection(
                user_id=user_id,
                transaction_id=transaction.id,
                original_description=transaction.description or party.name,
                merchant_key=party.key or None,
                amount=transaction.amount or 0,
                predicted_category_id=(
                    transaction.category_id or transaction.suggested_category_id
                ),
                previous_method=transaction.categorization_method,
                corrected_category_id=category_id,
                is_one_off=not teaches,
            )
        )
        _assign_category(transaction, category_id, 1.0, "manual")
        transaction.is_manually_corrected = True
        if teaches:
            said[party.key, is_income][transaction.id] = category_id
    await db.flush()
    also_updated = 0
    if said:
        await _learn(db, user_id, said)
        also_updated = await _apply_to_the_others(db, user_id, set(said))
    await match_refunds(db, user_id)
    return also_updated


async def _learn(
    db: AsyncSession,
    user_id: uuid.UUID,
    said: dict[_Taught, dict[uuid.UUID, uuid.UUID]],
) -> None:
    """Keep what the user has just said of each merchant."""
    keys = {key for key, _ in said}
    # Only the last choice of each movement counts, also if it is just for that one.
    last: dict[uuid.UUID, tuple[_Taught, uuid.UUID] | None] = {}
    for transaction_id, key, kind, category_id, is_one_off in await db.execute(
        select(
            CategoryCorrection.transaction_id,
            CategoryCorrection.merchant_key,
            Category.type,
            CategoryCorrection.corrected_category_id,
            CategoryCorrection.is_one_off,
        )
        .outerjoin(Category, Category.id == CategoryCorrection.corrected_category_id)
        .where(
            CategoryCorrection.user_id == user_id,
            CategoryCorrection.merchant_key.in_(keys),
        )
        .order_by(CategoryCorrection.created_at)
    ):
        taught = ((key, kind == "income"), category_id)
        last[transaction_id] = None if is_one_off else taught
    for merchant, now in said.items():
        last |= {id_: (merchant, category_id) for id_, category_id in now.items()}
    chosen: dict[_Taught, set[uuid.UUID]] = defaultdict(set)
    for choice in last.values():
        if choice:
            merchant, category_id = choice
            chosen[merchant].add(category_id)
    rules = {
        (rule.merchant_key, rule.is_income): rule
        for rule in await db.scalars(
            select(LearnedCategory).where(
                LearnedCategory.user_id == user_id,
                LearnedCategory.merchant_key.in_(keys),
            )
        )
    }
    for merchant, now in said.items():
        rule = rules.get(merchant)
        if rule is None:
            key, is_income = merchant
            rule = LearnedCategory(
                user_id=user_id, merchant_key=key, is_income=is_income
            )
            db.add(rule)
        rule.category_id = list(now.values())[-1]
        # Contradictory corrections mean that the merchant does not tell the category.
        rule.is_ambiguous = len(chosen[merchant]) > 1
    await db.flush()


async def _apply_to_the_others(
    db: AsyncSession, user_id: uuid.UUID, taught: set[_Taught]
) -> int:
    """Give the category of a merchant to its other movements. Returns how many."""
    chain_mates = await _load_chain_mates(db, {key for key, _ in taught})
    affected = {key for key, _ in taught}.union(*chain_mates.values())
    rules = {
        (rule.merchant_key, rule.is_income): rule
        for rule in await db.scalars(
            select(LearnedCategory).where(
                LearnedCategory.user_id == user_id,
                LearnedCategory.merchant_key.in_(affected),
            )
        )
    }
    categories: dict[_Taught, uuid.UUID] = {}
    for key, is_income in taught:
        rule = rules[key, is_income]
        if rule.is_ambiguous:
            continue
        categories[key, is_income] = rule.category_id
        # The other shops of its chain, except those that the user taught apart.
        shops = set() if is_income else chain_mates.get(key, set())
        apart = {shop for shop in shops if (shop, False) in rules}
        if _agreed_category([rules[shop, False] for shop in apart]):
            for shop in shops - apart:
                categories[shop, False] = rule.category_id
    if not categories:
        return 0

    rows = await db.execute(
        select(
            Transaction.id,
            Transaction.merchant_key,
            Transaction.description,
            Transaction.creditor_name,
            Transaction.debtor_name,
            Transaction.bank_transaction_code,
            Transaction.merchant_category_code,
            Transaction.amount,
        ).where(
            Transaction.user_id == user_id,
            not_by_hand(),
            # People and income have no key, nor do old movements.
            or_(
                Transaction.merchant_key.is_(None),
                Transaction.merchant_key.in_(affected),
            ),
        )
    )
    groups = await asyncio.to_thread(
        _group_by_merchant,
        [
            (id_, key, _Item(name or "", creditor or "", debtor or "", *codes))
            for id_, key, name, creditor, debtor, *codes in rows
        ],
        affected,
    )
    to_change: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for merchant, category_id in categories.items():
        to_change[category_id] |= groups.get(merchant, set())
    return await _give_categories(db, user_id, to_change)


async def _give_categories(
    db: AsyncSession,
    user_id: uuid.UUID,
    to_change: Mapping[uuid.UUID, Collection[uuid.UUID]],
    *,
    skip_locked: bool = False,
) -> int:
    """``to_change`` has the movements that follow each category."""
    changed = 0
    for category_id, transaction_ids in to_change.items():
        for ids in batched(sorted(transaction_ids), QUERY_SIZE):
            changed += await _follow(db, user_id, ids, category_id, skip_locked)
    return changed


async def _follow(
    db: AsyncSession,
    user_id: uuid.UUID,
    transaction_ids: Sequence[uuid.UUID],
    category_id: uuid.UUID,
    skip_locked: bool,
) -> int:
    """The user may have decided some of them since they were read: those stay."""
    # Always in the same order, so that a sync and this one do not block each other.
    locked = await db.scalars(
        select(Transaction.id)
        .where(
            Transaction.id.in_(transaction_ids),
            Transaction.user_id == user_id,
            not_by_hand(),
        )
        .order_by(Transaction.id)
        .with_for_update(key_share=True, skip_locked=skip_locked)
    )
    changed = await db.scalars(
        update(Transaction)
        .where(Transaction.id.in_(locked.all()))
        .values(
            category_id=category_id,
            confidence_score=1.0,
            categorization_method="merchant_map",
            suggested_category_id=None,
            suggested_confidence_score=None,
            suggested_categorization_method=None,
        )
        .returning(Transaction.id)
    )
    return len(changed.all())


async def follow_what_was_taught(
    db: AsyncSession, user_id: uuid.UUID, transactions: Collection[Transaction]
) -> int:
    """Give these the category that the user taught, if any. Returns how many change.

    Take ``lock_corrections`` before reading them.
    """
    _, decisions = await decide_all(db, transactions, user_id)
    to_change: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for transaction, decision in zip(transactions, decisions, strict=True):
        if decision and decision.method == "merchant_map":
            taught = (decision.category_id, decision.method)
            if taught != (transaction.category_id, transaction.categorization_method):
                to_change[decision.category_id].append(transaction.id)
    # What somebody else is writing is for the next time: the corrections of the user
    # are waiting for this one.
    return await _give_categories(db, user_id, to_change, skip_locked=True)


async def _load_chain_mates(
    db: AsyncSession, merchants: set[str]
) -> dict[str, set[str]]:
    """The merchants of the same chain as each one, itself included."""
    brands = select(Merchant.brand).where(Merchant.key.in_(merchants))
    chains: dict[_Chain, set[str]] = defaultdict(set)
    for key, brand, category_id, category, version in await db.execute(
        select(
            Merchant.key,
            Merchant.brand,
            Merchant.category_id,
            Category.name,
            Merchant.prompt_version,
        )
        .outerjoin(Category, Category.id == Merchant.category_id)
        .where(Merchant.brand.in_(brands))
    ):
        if chain := _chain_of(brand, category_id, category, version):
            chains[chain].add(key)
    return {key: mates for mates in chains.values() for key in mates & merchants}


def _group_by_merchant(
    movements: list[tuple[uuid.UUID, str | None, _Item]], merchants: set[str]
) -> dict[tuple[str, bool], set[uuid.UUID]]:
    """Movements of each given merchant, income apart. CPU-bound: call it from a thread.

    Most of them already have their key. For the others, reading who was paid takes some
    regular expressions, so it is left for those that contain the words of a merchant,
    and done once per distinct movement.
    """
    wanted = [key.split() for key in merchants]
    key_of: dict[_Item, str] = {}
    groups: dict[tuple[str, bool], set[uuid.UUID]] = defaultdict(set)
    for transaction_id, known_key, item in movements:
        is_income = item.amount > 0
        if known_key:
            groups[known_key, is_income].add(transaction_id)
            continue
        # The amount does not change who was paid.
        same = replace(item, amount=Decimal(1 if is_income else -1))
        if same not in key_of:
            text = same.text
            candidate = any(all(word in text for word in words) for words in wanted)
            key_of[same] = same.party().key if candidate else ""
        if key_of[same] in merchants:
            groups[key_of[same], is_income].add(transaction_id)
    return groups


async def get_user_categories(
    db: AsyncSession,
    user_id: uuid.UUID,
) -> list[CategoryResponse]:
    """Return all categories available to a user: global + custom."""
    stmt = (
        select(Category)
        .where(or_(Category.user_id.is_(None), Category.user_id == user_id))
        .order_by(Category.type, Category.name)
    )
    rows = (await db.execute(stmt)).scalars().all()
    return [CategoryResponse.model_validate(c) for c in rows]


async def create_custom_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    name: str,
    icon: str,
    color: str,
    category_type: str,
) -> Category:
    """Create a user-owned custom category."""
    category = Category(
        name=name,
        icon=icon,
        color=color,
        type=category_type,
        is_custom=True,
        user_id=user_id,
    )
    db.add(category)
    await db.flush()
    await db.refresh(category)
    return category


_BROKER = re.compile(r"\b(?:INTERACTIVE\s+BROKERS|IBKR)\b")
_PAYROLL = re.compile(r"\b(?:NOMINA|SALARIO)\b")
# Only in the description: they are also in the name of some companies.
_PAYROLL_IN_ENGLISH = re.compile(r"\b(?:SALARY|PAYROLL|WAGES)\b")
_REFUND = re.compile(
    r"\b(?:DEVOLUCION|REEMBOLSO|RETROCESION|BONIFICACION|LIQUIDACION)\b"
)


def _income_category(item: _Item, party: Party) -> str | None:
    text = item.text
    if _BROKER.search(text):
        return "Retirada de inversión"
    if party.type == "payroll" or _PAYROLL.search(text):
        return "Nómina"
    if party.type in ("refund", "card") or _REFUND.search(text):
        return "Devoluciones"
    if _PAYROLL_IN_ENGLISH.search(fold(item.description)):
        return "Nómina"
    if party.type in ("transfer", "person") or "TRANSFERENCIA" in text.split():
        return "Transferencias recibidas"
    return None


def _expense_category(item: _Item, party: Party) -> str | None:
    """For what is neither a card payment nor a direct debit."""
    if party.type in ("transfer", "person"):
        if _BROKER.search(item.text):
            return "Inversión"
        if reason := match_reason(find_reason(item.description)):
            return reason
        # A company sells something, but the transfer does not say what.
        return "Pagos a personas" if party.is_person else None
    if party.type == "fee":
        return "Comisiones bancarias"
    # The code of a deposit is also of cash, but that money does not go out.
    if party.type == "cash" and "CDPT" not in (item.bank_code or "").upper():
        return "Efectivo retirado"
    return None


def _assign_category(
    transaction: Transaction,
    category_id: uuid.UUID,
    confidence: float,
    method: str,
) -> None:
    transaction.category_id = category_id
    transaction.confidence_score = confidence
    transaction.categorization_method = method
    _clear_suggestion(transaction)


def _assign_suggestion(
    transaction: Transaction,
    category_id: uuid.UUID,
    confidence: float,
    method: str,
) -> None:
    transaction.category_id = None
    transaction.confidence_score = 0.0
    transaction.categorization_method = None
    transaction.suggested_category_id = category_id
    transaction.suggested_confidence_score = confidence
    transaction.suggested_categorization_method = method


def _clear_suggestion(transaction: Transaction) -> None:
    transaction.suggested_category_id = None
    transaction.suggested_confidence_score = None
    transaction.suggested_categorization_method = None


def _clear_category_and_suggestion(transaction: Transaction) -> None:
    transaction.category_id = None
    transaction.confidence_score = 0.0
    transaction.categorization_method = None
    _clear_suggestion(transaction)
