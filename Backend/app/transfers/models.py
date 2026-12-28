import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

_TZ = DateTime(timezone=True)
_NOT_REJECTED = text("status <> 'rejected'")


class Transfer(Base):
    """Money moved between accounts of the user: neither an expense nor an income.

    The movements themselves are never changed, so deleting a row undoes it.
    """

    __tablename__ = "transfers"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # One of the halves may be missing: the other account may not be in Wallo.
    outflow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE")
    )
    inflow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE")
    )
    # active | rejected (the user said that it is not a transfer)
    status: Mapped[str] = mapped_column(
        String(20), default="active", server_default="active"
    )
    # Why it is a transfer: a Reason of matching.py, or "manual" if the user said so.
    reason: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(_TZ, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        _TZ, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "outflow_id IS NOT NULL OR inflow_id IS NOT NULL", name="has_a_half"
        ),
        CheckConstraint("status IN ('active', 'rejected')", name="status"),
        # A movement cannot be in two transfers. They also find the one it is in.
        Index(
            "uq_transfers_outflow_id",
            "outflow_id",
            unique=True,
            postgresql_where=_NOT_REJECTED,
            sqlite_where=_NOT_REJECTED,
        ),
        Index(
            "uq_transfers_inflow_id",
            "inflow_id",
            unique=True,
            postgresql_where=_NOT_REJECTED,
            sqlite_where=_NOT_REJECTED,
        ),
    )


class SavingsBalance(Base):
    """The balance of a savings product, when the user has corrected it.

    It belongs to the account and not to the connection, which changes when the user
    renews the consent of the bank.
    """

    __tablename__ = "savings_balances"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bank_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    # A Product of matching.py
    product: Mapped[str] = mapped_column(String(30), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # At the start of the day: what moves from then on is added to it.
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    as_of: Mapped[date] = mapped_column(Date)
