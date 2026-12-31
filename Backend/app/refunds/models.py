import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

_TZ = DateTime(timezone=True)


class Refund(Base):
    """Money that comes back from a charge: it is not an income.

    The movements themselves are never changed, so deleting a row undoes it.
    """

    __tablename__ = "refunds"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # The money that comes in.
    refund_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), unique=True
    )
    # What it gives back, once at most. Empty if it is not known.
    charge_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), unique=True
    )
    # returned (a bill sent back: neither of them counts) | refund (it is taken off the
    # expenses) | rejected (the user said that it is not a refund)
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(_TZ, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        _TZ, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("status IN ('returned', 'refund', 'rejected')", name="status"),
        CheckConstraint(
            "status <> 'returned' OR charge_id IS NOT NULL", name="returned_has_charge"
        ),
        # So that deleting the charge never deletes what the user decided.
        CheckConstraint(
            "status <> 'rejected' OR charge_id IS NULL", name="rejected_has_no_charge"
        ),
    )
