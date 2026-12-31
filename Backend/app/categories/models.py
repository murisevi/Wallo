"""Categories, corrections and merchants."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ColumnElement,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    and_,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.categories.catalog import (
    FORMER_CATEGORIES,
    NON_SPENDING_CATEGORIES,
    Entry,
    find_entry,
)
from app.database import Base


class Category(Base):
    """Predefined and user-custom transaction categories."""

    __tablename__ = "categories"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    # NULL = system-wide default; set = user-created custom category
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    icon: Mapped[str] = mapped_column(String(50), nullable=False)
    color: Mapped[str] = mapped_column(
        String(7), nullable=False, default="#6B7280", server_default="'#6B7280'"
    )
    type: Mapped[str] = mapped_column(
        Enum("expense", "income", name="category_type"),
        nullable=False,
        default="expense",
        server_default="expense",
    )
    is_custom: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    corrections: Mapped[list[CategoryCorrection]] = relationship(
        "CategoryCorrection",
        foreign_keys="CategoryCorrection.corrected_category_id",
        back_populates="corrected_category",
    )

    # ── What the API says about it, which is not stored ──────────────────────

    @property
    def is_system(self) -> bool:
        return self.user_id is None and not self.is_custom

    @property
    def _entry(self) -> Entry | None:
        return find_entry(self.name, self.type, is_system=self.is_system)

    @property
    def display_name(self) -> str:
        return self._entry.display_name if self._entry else self.name

    @property
    def description(self) -> str:
        return self._entry.description if self._entry else ""

    @property
    def aliases(self) -> list[str]:
        """Other words to look for it, also the name before the present one."""
        return [*self._entry.aliases, self.name] if self._entry else []

    @property
    def quick_order(self) -> int | None:
        return self._entry.quick_order if self._entry else None

    @property
    def selectable(self) -> bool:
        return not (self._entry and self._entry.is_former)

    @property
    def is_special(self) -> bool:
        """An investment: that money is neither spent nor earned."""
        return self._entry is not None and self._entry.is_special

    @property
    def budgetable(self) -> bool:
        return self.type == "expense" and self.selectable and not self.is_special

    @property
    def is_one_off(self) -> bool:
        return self._entry is not None and self._entry.is_one_off


def _is_system_one_of(
    names: Collection[str], category: type[Category] = Category
) -> ColumnElement[bool]:
    """False, and not NULL, for a movement without a category."""
    return and_(
        category.user_id.is_(None),
        category.is_custom.is_(False),
        func.coalesce(category.name, "").in_(names),
    )


def is_special(category: type[Category] = Category) -> ColumnElement[bool]:
    """The same as ``Category.is_special``, for a query."""
    return _is_system_one_of(NON_SPENDING_CATEGORIES, category)


def is_refunds() -> ColumnElement[bool]:
    """The category for what is given back. Wallo also puts other income in it."""
    return and_(Category.type == "income", _is_system_one_of({"Devoluciones"}))


def is_budgetable() -> ColumnElement[bool]:
    """The same as ``Category.budgetable``, for a query."""
    left_out = NON_SPENDING_CATEGORIES | FORMER_CATEGORIES
    return and_(Category.type == "expense", ~_is_system_one_of(left_out))


class CategoryCorrection(Base):
    """What the user corrected, and what Wallo had said before."""

    __tablename__ = "category_corrections"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
    )
    original_description: Mapped[str] = mapped_column(Text, nullable=False)
    # The key of the merchant, or NULL if nothing identifies it.
    merchant_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # The one that the version before this column gave it. That version wrote it, or the
    # migration when going back: this one leaves it empty and does not read it.
    cleaned_merchant: Mapped[str | None] = mapped_column(String(255), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    # What it had, or was suggested if it had nothing.
    predicted_category_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Its categorization_method. NULL if it had no category.
    previous_method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # NULL if the user left it without a category.
    corrected_category_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="CASCADE"),
        nullable=True,
    )
    # Only for that movement: it teaches nothing about the others of its merchant.
    is_one_off: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # When it is written, and not when the transaction started, as now() says: the last
    # choice of the user is the one that counts.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    # Relationships
    corrected_category: Mapped[Category | None] = relationship(
        "Category",
        foreign_keys=[corrected_category_id],
        back_populates="corrections",
    )


class LearnedCategory(Base):
    """What the user taught about a merchant: its expenses and its income, apart."""

    __tablename__ = "learned_categories"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    merchant_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    is_income: Mapped[bool] = mapped_column(Boolean, primary_key=True)
    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE")
    )
    # The user chose several categories, so the merchant does not tell which one.
    is_ambiguous: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )


class CategoryBackup(Base):
    """What the migrations changed in the rows of a user, to give it back.

    The application does not use it.
    """

    __tablename__ = "category_backups"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    table_name: Mapped[str] = mapped_column(String(63))
    row_id: Mapped[uuid.UUID]
    previous: Mapped[dict[str, object]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )


class Merchant(Base):
    """What a shop sells, for all users. It does not say who has paid there."""

    __tablename__ = "merchants"

    # The same as in transactions.merchant_key, which has no foreign key on purpose: a
    # sync must not wait for this table, nor depend on what it has.
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    # What the model was asked.
    name: Mapped[str] = mapped_column(String(100))
    payment_type: Mapped[str] = mapped_column(String(20))  # card | direct_debit
    # What it answered.
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    confidence: Mapped[float | None] = mapped_column(Float)  # 0.0 - 1.0
    brand: Mapped[str | None] = mapped_column(String(80))
    model: Mapped[str | None] = mapped_column(String(50))
    prompt_version: Mapped[int | None] = mapped_column(Integer)
    # pending | done | unknown (its name does not tell) | failed (no usable answer)
    status: Mapped[str] = mapped_column(
        String(10), default="pending", server_default="pending"
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_try_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Since when no movement has it. NULL if some does.
    unused_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'done', 'unknown', 'failed')", name="status"
        ),
    )


class CategoryRun(Base):
    """A time that app.categories.history changed what was stored. It can be undone."""

    __tablename__ = "category_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # While it is the last word about its movements, the background task leaves them.
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CategoryRunChange(Base):
    """What a movement had before a run, in the columns with the same name."""

    __tablename__ = "category_run_changes"

    transaction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), primary_key=True
    )
    run_id: Mapped[int] = mapped_column(
        ForeignKey("category_runs.id", ondelete="CASCADE"), primary_key=True
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    categorization_method: Mapped[str | None] = mapped_column(String(20))
    confidence_score: Mapped[float | None] = mapped_column(Float)
    suggested_category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    suggested_confidence_score: Mapped[float | None] = mapped_column(Float)
    suggested_categorization_method: Mapped[str | None] = mapped_column(String(20))
    merchant_key: Mapped[str | None] = mapped_column(String(100))
    # What it got, to tell it from what the user teaches later.
    new_category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    new_method: Mapped[str | None] = mapped_column(String(20))
