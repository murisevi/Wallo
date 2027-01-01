from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.categories.models import Category


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
        # Without this, SQLAlchemy inserts row by row because of the server default.
        insert_sentinel=True,
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bank_accounts.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    # An import keeps its source account for undo. Only recovered rows had a status.
    # A hidden row whose origin is a visible account waits there for somebody to decide
    # whether it is an import: see is_held in app.transactions.service.
    original_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bank_accounts.id")
    )
    original_status: Mapped[str | None] = mapped_column(String(10))
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,  # Indexed by the composite indexes in __table_args__
    )
    # What the bank calls this movement in this account, from pending to booked. Some
    # banks omit it, and nothing in the database prevents repeating it.
    entry_reference: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Monetary fields — amount is signed (positive = CRDT, negative = DBIT)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="EUR", server_default="EUR"
    )

    # Dates
    date: Mapped[date] = mapped_column(Date, nullable=False)
    value_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Narrative fields
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    debtor_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    creditor_name: Mapped[str | None] = mapped_column(String(200), nullable=True)

    # Classification
    credit_debit_indicator: Mapped[str] = mapped_column(
        String(4), nullable=False
    )  # CRDT | DBIT
    bank_transaction_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    merchant_category_code: Mapped[str | None] = mapped_column(
        String(10), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(10), nullable=False, default="BOOK", server_default="BOOK"
    )  # BOOK | PDNG | RJCT | CNCL | HOLD | SCHD, or what the bank said

    # Legacy string placeholder — column kept as-is in DB ("category")
    category_text: Mapped[str | None] = mapped_column(
        "category", String(50), nullable=True
    )

    # Who was paid, to find their profile in merchants. Only card payments and direct
    # debits have it.
    merchant_key: Mapped[str | None] = mapped_column(
        String(100), nullable=True, index=True
    )

    # Category and why it has it
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    categorization_method: Mapped[str | None] = mapped_column(
        # manual | merchant_map | rule_based | global_dict | keyword_rule
        # | merchant_profile | mcc
        String(20),
        nullable=True,
    )
    confidence_score: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,  # 0.0 - 1.0
    )
    # The user decided, also if they decided that it has no category.
    is_manually_corrected: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    # Suggestions are intentionally separate from category_id so reports and budgets
    # only use confirmed/high-confidence categories.
    suggested_category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    suggested_confidence_score: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    suggested_categorization_method: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,  # keyword_suggested | merchant_suggested
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # ORM relationship (unidirectional: Transaction → Category)
    # Named category_rel to avoid conflicting with the CategoryResponse
    # schema field of the same logical name in TransactionResponse.
    category_rel: Mapped[Category | None] = relationship(
        "Category",
        foreign_keys=[category_id],
    )
    suggested_category_rel: Mapped[Category | None] = relationship(
        "Category",
        foreign_keys=[suggested_category_id],
    )

    # The index of entry_reference is not unique: migration 479f64e97a2f dropped the one
    # that was, and earlier versions may have stored duplicates.
    __table_args__ = (
        CheckConstraint(
            "original_status IS NULL OR original_account_id IS NOT NULL",
            name="original_status_has_account",
        ),
        Index("ix_transactions_account_entry_ref", "account_id", "entry_reference"),
        Index("idx_transactions_user_date", "user_id", "date"),
        Index("idx_transactions_user_category", "user_id", "category_id"),
    )
