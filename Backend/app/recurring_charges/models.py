"""RecurringCharge and RecurringOccurrence SQLAlchemy models."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

_ACTIVE_SERIES_KEY = text("series_key IS NOT NULL AND status <> 'rejected'")
_IGNORED_HINT = text("charge_id IS NULL")
_JSON_TYPE = JSON().with_variant(JSONB, "postgresql")


class RecurringCharge(Base):
    """A recurring payment or income series detected or created manually."""

    __tablename__ = "recurring_charges"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    series_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    merchant_key: Mapped[str] = mapped_column(String(120), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # DBIT (expense/outflow) | CRDT (income/inflow)
    direction: Mapped[str] = mapped_column(
        String(4), nullable=False, default="DBIT", server_default="DBIT"
    )
    # auto | manual
    source: Mapped[str] = mapped_column(
        String(10), nullable=False, default="auto", server_default="auto"
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), nullable=True
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bank_accounts.id", ondelete="SET NULL"), nullable=True
    )

    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    amount_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    amount_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    # fixed | fx_variable | variable
    amount_type: Mapped[str] = mapped_column(
        String(15), nullable=False, default="fixed", server_default="fixed"
    )
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="EUR", server_default="EUR"
    )
    previous_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    price_changed_at: Mapped[date | None] = mapped_column(Date, nullable=True)

    # WEEKLY | BIWEEKLY | SEMI_MONTHLY | MONTHLY | BIMONTHLY | QUARTERLY |
    # SEMIANNUAL | ANNUAL
    periodicity: Mapped[str] = mapped_column(String(16), nullable=False)
    # FIXED_DOW | FIXED_DOM | END_OF_MONTH | LAST_BUSINESS_DAY |
    # SEMI_MONTHLY | FIXED_MONTH_DAY
    anchor_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="FIXED_DOM", server_default="FIXED_DOM"
    )
    anchor_value: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    # none | before | after | in_month
    weekend_mode: Mapped[str] = mapped_column(
        String(10), nullable=False, default="none", server_default="none"
    )

    # suggested | active | overdue | paused | ended | rejected | suspended
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="suggested", server_default="suggested"
    )
    # user_cancelled | auto_lapsed | installment_completed | merged
    end_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    user_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.5, server_default="0.5"
    )
    occurrence_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    first_seen_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_predicted_date: Mapped[date] = mapped_column(Date, nullable=False)
    last_seen_date: Mapped[date] = mapped_column(Date, nullable=False)
    paused_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    ended_at: Mapped[date | None] = mapped_column(Date, nullable=True)

    # The user reactivated it: the next payment is not expected before this day.
    resumed_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Charged again after the user cancelled it. Only the user takes it out of
    # suggested, however many payments arrive.
    needs_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Its payments, past and future, belong to this other series.
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("recurring_charges.id", ondelete="CASCADE"), nullable=True
    )

    is_user_modified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Fields that the user wrote. Detection keeps updating all the others.
    edited_fields: Mapped[list[str] | None] = mapped_column(_JSON_TYPE, nullable=True)
    match_merchant_pattern: Mapped[str | None] = mapped_column(
        String(160), nullable=True
    )
    match_amount_min: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    match_amount_max: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )

    is_installment: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    installment_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    installment_paid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    installment_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    contract_end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    signals: Mapped[list[str] | None] = mapped_column(_JSON_TYPE, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("direction IN ('DBIT', 'CRDT')", name="direction"),
        CheckConstraint("source IN ('auto', 'manual')", name="source"),
        CheckConstraint(
            "status IN ('suggested', 'active', 'overdue', 'paused', "
            "'ended', 'rejected', 'suspended')",
            name="status",
        ),
        Index(
            "uq_recurring_charges_user_series_key",
            "user_id",
            "series_key",
            unique=True,
            postgresql_where=_ACTIVE_SERIES_KEY,
            sqlite_where=_ACTIVE_SERIES_KEY,
        ),
        Index(
            "ix_recurring_charges_user_status_next",
            "user_id",
            "status",
            "next_predicted_date",
        ),
    )


class RecurringOccurrence(Base):
    """Link between a RecurringCharge series and a real Transaction occurrence."""

    __tablename__ = "recurring_occurrences"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    charge_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("recurring_charges.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
    )
    # auto | manual
    match_method: Mapped[str] = mapped_column(
        String(15), nullable=False, default="auto", server_default="auto"
    )
    expected_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expected_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("match_method IN ('auto', 'manual')", name="match_method"),
        UniqueConstraint(
            "transaction_id",
            name="uq_recurring_occurrences_transaction",
        ),
        Index(
            "ix_recurring_occurrences_charge_transaction",
            "charge_id",
            "transaction_id",
        ),
    )


class RecurringExclusion(Base):
    """What the user took apart, so that no later detection puts it together again.

    With ``charge_id``, the movement was unlinked from that series. Without it, the
    movement was the hint of a possible series that the user ignored.
    """

    __tablename__ = "recurring_exclusions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    charge_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("recurring_charges.id", ondelete="CASCADE"), nullable=True
    )
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "charge_id",
            "transaction_id",
            name="uq_recurring_exclusions_charge_transaction",
        ),
        Index(
            "uq_recurring_exclusions_hint",
            "transaction_id",
            unique=True,
            postgresql_where=_IGNORED_HINT,
            sqlite_where=_IGNORED_HINT,
        ),
    )
