"""Categorisation service - orchestrates the transaction classification cascade."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import uuid
from collections import defaultdict
from dataclasses import dataclass, replace

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.categories.keyword_rules import match_keyword_rule
from app.categories.mcc_mapping import match_mcc_category
from app.categories.merchant_dictionary import match_known_merchant
from app.categories.merchant_mapping import MerchantMapping
from app.categories.ml_categorizer import TransactionCategorizer
from app.categories.models import Category, CategoryCorrection
from app.categories.schemas import CategoryResponse
from app.categories.text_cleaner import (
    clean_bank_description,
    detect_transaction_type,
    extract_merchant_key,
    normalize_text,
)
from app.transactions.models import Transaction

logger = logging.getLogger(__name__)

# Confidence thresholds:
# >= 0.70 -> confirmed ML category
# 0.40..0.70 -> suggestion only (does not affect reports/budgets)
# < 0.40 -> uncategorised, no suggestion
THRESHOLD_AUTO = 0.70
THRESHOLD_SUGGEST = 0.40
THRESHOLD_AUTO_MARGIN = 0.12

BLOCKED_MERCHANT_KEYS: frozenset[str] = frozenset(
    {
        "",
        "K",
        "K 2",
        "SAN JUAN",
        "SERVICIOS",
        "CAMPANA",
        "CAMPANA CONTRATO",
    }
)

_categorizer: TransactionCategorizer | None = None
_categorizer_lock = threading.Lock()


def get_categorizer() -> TransactionCategorizer:
    """Return the process-level ML categoriser, loading it from disk on first call.

    The first call also imports scikit-learn (seconds, not milliseconds), so async
    code must make it from a worker thread.
    """
    global _categorizer
    categorizer = _categorizer
    if categorizer is None:
        with _categorizer_lock:
            categorizer = _categorizer
            if categorizer is None:
                categorizer = _load_categorizer()
                _categorizer = categorizer
    return categorizer


def _load_categorizer() -> TransactionCategorizer:
    """Load the model from disk, or an untrained categoriser if that fails."""
    try:
        return TransactionCategorizer.load()
    except FileNotFoundError:
        logger.warning(
            "No trained model found. Run scripts/train_base_model.py first. "
            "Categorisation will be skipped until a model is available."
        )
    except Exception as exc:
        logger.warning(
            "Could not load trained categorisation model (%s). "
            "Categorisation will skip ML until the model is retrained.",
            exc,
        )
    return TransactionCategorizer()


def reload_categorizer() -> None:
    """Force a reload of the model from disk (call after retraining)."""
    global _categorizer
    with _categorizer_lock:
        _categorizer = _load_categorizer()


@dataclass(frozen=True, slots=True)
class _Item:
    """What the cascade needs to know about a transaction."""

    text: str
    amount: float
    bank_transaction_code: str | None
    merchant_category_code: str | None


@dataclass(frozen=True, slots=True)
class _Decision:
    category_id: uuid.UUID
    confidence: float
    method: str
    suggestion: bool = False


@dataclass(frozen=True)
class _Catalogue:
    """The categories and learned merchants of a user, for a whole batch."""

    # (name, type) → id
    by_name: dict[tuple[str, str], uuid.UUID]
    types: dict[uuid.UUID, str]
    merchants: dict[str, uuid.UUID]


async def _load_catalogue(db: AsyncSession, user_id: uuid.UUID) -> _Catalogue:
    categories = (
        await db.execute(
            select(Category.id, Category.name, Category.type)
            .where(or_(Category.user_id.is_(None), Category.user_id == user_id))
            # System ones last: they win over a custom one with the same name.
            .order_by(Category.user_id.is_(None), Category.created_at)
        )
    ).all()
    merchants = await db.execute(
        select(MerchantMapping.merchant_name, MerchantMapping.category_id).where(
            MerchantMapping.user_id == user_id,
            MerchantMapping.is_ambiguous.is_(False),
        )
    )
    return _Catalogue(
        by_name={(name, kind): id_ for id_, name, kind in categories},
        types={id_: kind for id_, _, kind in categories},
        merchants={name: category_id for name, category_id in merchants},
    )


def _decide_by_rules(item: _Item, catalogue: _Catalogue) -> _Decision | None:
    """Deterministic layers, from most to least reliable. None if none applies."""
    category_type = _category_type_for_amount(item.amount)
    cleaned = clean_bank_description(item.text)
    merchant_key = extract_merchant_key(cleaned)
    tx_type = detect_transaction_type(item.text)

    def decide(
        name: str, confidence: float, method: str, kind: str = category_type
    ) -> _Decision | None:
        category_id = catalogue.by_name.get((name, kind))
        return _Decision(category_id, confidence, method) if category_id else None

    income_rule = _income_rule_category_name(item.text, item.amount, tx_type)
    if income_rule is not None and (
        decision := decide(income_rule, 0.88, "rule_based", "income")
    ):
        return decision

    if tx_type == "bizum_received" and (
        decision := decide("Transferencias recibidas", 0.85, "rule_based", "income")
    ):
        return decision

    if tx_type in ("bizum_sent", "cash") and (
        decision := decide("Otros gastos", 0.85, "rule_based", "expense")
    ):
        return decision

    if _can_use_merchant_key(merchant_key):
        mapped = catalogue.merchants.get(merchant_key)
        if mapped is not None and catalogue.types.get(mapped) == category_type:
            return _Decision(mapped, 1.0, "merchant_map")

    mcc_match = match_mcc_category(item.merchant_category_code)
    if mcc_match and (decision := decide(*mcc_match, "mcc")):
        return decision

    dict_match = match_known_merchant(cleaned)
    if dict_match and (decision := decide(*dict_match, "global_dict")):
        return decision

    kw_match = match_keyword_rule(cleaned)
    if kw_match and (decision := decide(*kw_match, "keyword_rule")):
        if decision.confidence >= THRESHOLD_AUTO:
            return decision
        return replace(decision, method="keyword_suggested", suggestion=True)
    return None


def _classify(items: list[_Item], catalogue: _Catalogue) -> list[_Decision | None]:
    """Run the cascade. CPU-bound: call it from a worker thread.

    The first use of the model also imports scikit-learn and loads it from disk.
    """
    decisions = [_decide_by_rules(item, catalogue) for item in items]
    undecided = [i for i, decision in enumerate(decisions) if decision is None]
    if not undecided:
        return decisions
    categorizer = get_categorizer()
    if not categorizer.is_trained:
        return decisions

    predictions = categorizer.predict_many(
        [
            (
                items[i].text,
                items[i].amount,
                items[i].bank_transaction_code,
                items[i].merchant_category_code,
            )
            for i in undecided
        ]
    )
    for i, (name, confidence, margin) in zip(undecided, predictions, strict=True):
        category_type = _category_type_for_amount(items[i].amount)
        category_id = catalogue.by_name.get((name, category_type))
        if category_id is None:
            continue
        if confidence >= THRESHOLD_AUTO and margin >= THRESHOLD_AUTO_MARGIN:
            decisions[i] = _Decision(category_id, confidence, "ml_auto")
        elif confidence >= THRESHOLD_SUGGEST:
            decisions[i] = _Decision(category_id, confidence, "ml_suggested", True)
    return decisions


async def categorize_transaction(
    db: AsyncSession,
    transaction: Transaction,
    user_id: uuid.UUID,
) -> Transaction:
    """Categorise a single transaction using deterministic layers before ML."""
    await categorize_batch(db, [transaction], user_id)
    return transaction


async def categorize_batch(
    db: AsyncSession,
    transactions: list[Transaction],
    user_id: uuid.UUID,
) -> list[Transaction]:
    """Categorise a list of transactions. Returns the same list mutated in-place.

    Costs two queries and at most one model prediction, whatever the size.
    """
    if not transactions:
        return transactions
    catalogue = await _load_catalogue(db, user_id)
    # Plain values only: the worker thread must not touch the session's objects.
    items = [
        _Item(
            text=_categorization_text(tx),
            amount=float(tx.amount or 0),
            bank_transaction_code=tx.bank_transaction_code,
            merchant_category_code=tx.merchant_category_code,
        )
        for tx in transactions
    ]
    decisions = await asyncio.to_thread(_classify, items, catalogue)
    for transaction, decision in zip(transactions, decisions, strict=True):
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


async def correct_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    transaction_id: uuid.UUID,
    new_category_id: uuid.UUID,
) -> tuple[Transaction, int]:
    """Process a user correction and teach the merchant mapping layer.

    Raises ValueError if the transaction or the category is not the user's.
    """
    transaction = await db.scalar(
        select(Transaction).where(
            Transaction.id == transaction_id, Transaction.user_id == user_id
        )
    )
    if transaction is None:
        raise ValueError(f"Transaction {transaction_id} not found")
    category_id = await db.scalar(
        select(Category.id).where(
            Category.id == new_category_id,
            or_(Category.user_id.is_(None), Category.user_id == user_id),
        )
    )
    if category_id is None:
        raise ValueError(f"Category {new_category_id} not found")

    corrections = await _Corrections.load(db, user_id, [transaction])
    also_updated = corrections.apply(transaction, category_id)
    await corrections.save()

    logger.info(
        "Category corrected: tx=%s -> category=%s (%d additional updated)",
        transaction_id,
        new_category_id,
        also_updated,
    )
    return transaction, also_updated


async def accept_suggestions(
    db: AsyncSession,
    user_id: uuid.UUID,
    transaction_ids: list[uuid.UUID],
) -> dict[str, int]:
    """Accept suggested categories for a bounded list of transactions."""
    transactions = {
        tx.id: tx
        for tx in await db.scalars(
            select(Transaction).where(
                Transaction.id.in_(transaction_ids), Transaction.user_id == user_id
            )
        )
    }
    corrections = await _Corrections.load(
        db,
        user_id,
        [tx for tx in transactions.values() if tx.suggested_category_id is not None],
    )
    accepted = also_updated = 0
    for transaction_id in transaction_ids:
        transaction = transactions.get(transaction_id)
        # Accepting one also settles the others of its merchant, which then have no
        # suggestion left.
        if transaction is None or transaction.suggested_category_id is None:
            continue
        also_updated += corrections.apply(
            transaction, transaction.suggested_category_id
        )
        accepted += 1
    await corrections.save()

    return {
        "accepted": accepted,
        "skipped": len(transaction_ids) - accepted,
        "also_updated": also_updated,
    }


class _Corrections:
    """Applies corrections one after another, in memory, and saves them together.

    Every correction sees the effect of the previous ones, as if each had been saved,
    but the number of queries does not depend on how many there are.
    """

    def __init__(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        keys: dict[uuid.UUID, str],
        corrected: dict[str, set[uuid.UUID]],
        mappings: dict[str, MerchantMapping],
        same_merchant: dict[str, set[uuid.UUID]],
        loaded: dict[uuid.UUID, Transaction],
    ) -> None:
        self._db = db
        self._user_id = user_id
        # Merchant of each transaction to correct, "" if it says nothing useful.
        self._keys = keys
        # Categories that the user has chosen for each merchant.
        self._corrected = corrected
        self._mappings = mappings
        # Transactions of each merchant that the user has not corrected.
        self._same_merchant = same_merchant
        self._loaded = loaded
        self._propagated: dict[uuid.UUID, uuid.UUID] = {}

    @classmethod
    async def load(
        cls, db: AsyncSession, user_id: uuid.UUID, transactions: list[Transaction]
    ) -> _Corrections:
        keys = {}
        for tx in transactions:
            key = extract_merchant_key(clean_bank_description(_categorization_text(tx)))
            keys[tx.id] = key if _can_use_merchant_key(key) else ""
        merchants = set(keys.values()) - {""}
        corrected: dict[str, set[uuid.UUID]] = defaultdict(set)
        mappings: dict[str, MerchantMapping] = {}
        same_merchant: dict[str, set[uuid.UUID]] = {}
        if merchants:
            for merchant, category_id in await db.execute(
                select(
                    CategoryCorrection.cleaned_merchant,
                    CategoryCorrection.corrected_category_id,
                )
                .where(
                    CategoryCorrection.user_id == user_id,
                    CategoryCorrection.cleaned_merchant.in_(merchants),
                )
                .distinct()
            ):
                corrected[merchant].add(category_id)
            mappings = {
                mapping.merchant_name: mapping
                for mapping in await db.scalars(
                    select(MerchantMapping).where(
                        MerchantMapping.user_id == user_id,
                        MerchantMapping.merchant_name.in_(merchants),
                    )
                )
            }
            rows = (
                await db.execute(
                    select(
                        Transaction.id,
                        Transaction.description,
                        Transaction.creditor_name,
                        Transaction.debtor_name,
                        Transaction.bank_transaction_code,
                    ).where(
                        Transaction.user_id == user_id,
                        Transaction.is_manually_corrected.is_(False),
                    )
                )
            ).all()
            same_merchant = await asyncio.to_thread(
                _group_by_merchant,
                [(id_, _join_text_parts(*parts)) for id_, *parts in rows],
                merchants,
            )
        return cls(
            db,
            user_id,
            keys,
            corrected,
            mappings,
            same_merchant,
            {tx.id: tx for tx in transactions},
        )

    def apply(self, transaction: Transaction, category_id: uuid.UUID) -> int:
        """Correct one transaction. Returns how many others follow it."""
        merchant = self._keys[transaction.id]
        text = _categorization_text(transaction)
        self._db.add(
            CategoryCorrection(
                user_id=self._user_id,
                transaction_id=transaction.id,
                original_description=transaction.description or text,
                cleaned_merchant=(
                    merchant or extract_merchant_key(clean_bank_description(text))
                ),
                amount=transaction.amount or 0,
                predicted_category_id=(
                    transaction.category_id or transaction.suggested_category_id
                ),
                corrected_category_id=category_id,
            )
        )
        _assign_category(transaction, category_id, 1.0, "manual")
        transaction.is_manually_corrected = True
        self._propagated.pop(transaction.id, None)
        if not merchant:
            return 0

        # Contradictory corrections mean that the merchant does not tell the category.
        is_ambiguous = bool(self._corrected[merchant] - {category_id})
        self._corrected[merchant].add(category_id)
        self._learn(merchant, category_id, is_ambiguous=is_ambiguous)

        others = self._same_merchant.get(merchant, set())
        others.discard(transaction.id)
        if is_ambiguous:
            return 0
        for other_id in others:
            if other := self._loaded.get(other_id):
                _assign_category(other, category_id, 1.0, "merchant_map")
            else:
                self._propagated[other_id] = category_id
        return len(others)

    def _learn(
        self, merchant: str, category_id: uuid.UUID, *, is_ambiguous: bool
    ) -> None:
        """Create or update the merchant -> category mapping."""
        mapping = self._mappings.get(merchant)
        if mapping is None:
            mapping = MerchantMapping(
                user_id=self._user_id,
                merchant_name=merchant,
                category_id=category_id,
                confidence=0 if is_ambiguous else 1,
                is_ambiguous=is_ambiguous,
            )
            self._db.add(mapping)
            self._mappings[merchant] = mapping
        elif is_ambiguous:
            mapping.is_ambiguous = True
            mapping.confidence = 0
        else:
            mapping.category_id = category_id
            mapping.confidence += 1
            mapping.is_ambiguous = False

    async def save(self) -> None:
        await self._db.flush()
        by_category: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        for transaction_id, category_id in self._propagated.items():
            by_category[category_id].append(transaction_id)
        for category_id, transaction_ids in by_category.items():
            await self._db.execute(
                update(Transaction)
                .where(Transaction.id.in_(transaction_ids))
                .values(
                    category_id=category_id,
                    confidence_score=1.0,
                    categorization_method="merchant_map",
                    suggested_category_id=None,
                    suggested_confidence_score=None,
                    suggested_categorization_method=None,
                )
            )


def _group_by_merchant(
    texts: list[tuple[uuid.UUID, str]], merchants: set[str]
) -> dict[str, set[uuid.UUID]]:
    """Transactions of each given merchant. CPU-bound: call it from a worker thread.

    Cleaning a description takes some hundred regular expressions, so it is left for
    those that contain the words of a merchant, and done once per distinct text.
    """
    wanted = [key.split() for key in merchants]
    key_of: dict[str, str | None] = {}
    groups: dict[str, set[uuid.UUID]] = {key: set() for key in merchants}
    for transaction_id, text in texts:
        if text not in key_of:
            plain = normalize_text(text)
            candidate = any(all(word in plain for word in words) for words in wanted)
            key_of[text] = (
                extract_merchant_key(clean_bank_description(text))
                if candidate
                else None
            )
        key = key_of[text]
        if key in groups:
            groups[key].add(transaction_id)
    return groups


async def recategorize_all_transactions(
    db: AsyncSession,
    user_id: uuid.UUID,
) -> dict:
    """Re-run the categorization cascade on all non-manual transactions."""
    stmt = select(Transaction).where(
        Transaction.user_id == user_id,
        Transaction.is_manually_corrected.is_(False),
    )
    result = await db.execute(stmt)
    transactions = list(result.scalars().all())

    if not transactions:
        return {
            "total": 0,
            "rule_based": 0,
            "merchant_map": 0,
            "mcc": 0,
            "global_dict": 0,
            "keyword_rule": 0,
            "keyword_suggested": 0,
            "ml_auto": 0,
            "ml_suggested": 0,
            "uncategorized": 0,
        }

    await categorize_batch(db, transactions, user_id)
    await db.flush()

    summary = {
        "total": len(transactions),
        "rule_based": sum(
            1 for t in transactions if t.categorization_method == "rule_based"
        ),
        "merchant_map": sum(
            1 for t in transactions if t.categorization_method == "merchant_map"
        ),
        "mcc": sum(1 for t in transactions if t.categorization_method == "mcc"),
        "global_dict": sum(
            1 for t in transactions if t.categorization_method == "global_dict"
        ),
        "keyword_rule": sum(
            1 for t in transactions if t.categorization_method == "keyword_rule"
        ),
        "ml_auto": sum(1 for t in transactions if t.categorization_method == "ml_auto"),
        "ml_suggested": sum(
            1
            for t in transactions
            if t.suggested_categorization_method == "ml_suggested"
        ),
        "keyword_suggested": sum(
            1
            for t in transactions
            if t.suggested_categorization_method == "keyword_suggested"
        ),
        "uncategorized": sum(1 for t in transactions if t.category_id is None),
    }

    logger.info(
        "Recategorized %d transactions for user %s: %s",
        summary["total"],
        user_id,
        summary,
    )
    return summary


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


def _category_type_for_amount(amount: float) -> str:
    return "income" if amount > 0 else "expense"


def _join_text_parts(*parts: object) -> str:
    return " ".join(str(part).strip() for part in parts if part)


def _categorization_text(transaction: Transaction) -> str:
    """Build the richest safe text available for categorisation."""
    return _join_text_parts(
        transaction.description,
        transaction.creditor_name,
        transaction.debtor_name,
        transaction.bank_transaction_code,
        transaction.merchant_category_code,
    )


def _can_use_merchant_key(merchant_key: str) -> bool:
    normalized = normalize_text(merchant_key)
    if normalized in BLOCKED_MERCHANT_KEYS:
        return False
    words = normalized.split()
    return any(len(word) > 2 for word in words)


def _income_rule_category_name(
    raw_desc: str,
    amount: float,
    tx_type: str,
) -> str | None:
    """Return a deterministic income category for unambiguous patterns."""
    if amount <= 0:
        return None

    normalized = normalize_text(raw_desc)
    if re.search(
        r"(?<![A-Z0-9])(?:INTERACTIVE\s+BROKERS|IBKR)(?![A-Z0-9])", normalized
    ):
        return "Retirada de inversión"
    if re.search(r"\b(?:ABONO\s+)?NOMINA\b|\bSALARIO\b", normalized):
        return "Nómina"
    if re.search(
        r"\b(?:DEVOLUCION|REEMBOLSO|RETROCESION|BONIFICACION|LIQUIDACION)\b",
        normalized,
    ):
        return "Devoluciones"
    if tx_type in {"transfer", "bizum_received"} or re.search(
        r"\bTRANSFERENCIA\b", normalized
    ):
        return "Transferencias recibidas"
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
