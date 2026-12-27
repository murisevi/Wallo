import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

_TZ = DateTime(timezone=True)  # TIMESTAMP WITH TIME ZONE throughout


class BankConnection(Base):
    __tablename__ = "bank_connections"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    bank_name: Mapped[str] = mapped_column(String(200), nullable=False)
    bank_country: Mapped[str] = mapped_column(String(2), nullable=False)
    bank_logo: Mapped[str | None] = mapped_column(String(500), nullable=True)
    authorization_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    session_id: Mapped[str | None] = mapped_column(
        String(100), unique=True, nullable=True
    )
    session_valid_until: Mapped[datetime | None] = mapped_column(_TZ, nullable=True)
    # pending | active | expired (the consent ended) | disconnected (by the user, or
    # because a newer connection has its accounts)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    created_at: Mapped[datetime] = mapped_column(_TZ, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        _TZ, server_default=func.now(), onupdate=func.now()
    )


class BankAccount(Base):
    __tablename__ = "bank_accounts"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bank_connections.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Changes every time the user renews the consent.
    external_uid: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    # Does not change, but accounts in several currencies with one IBAN share it.
    identification_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    iban: Mapped[str | None] = mapped_column(String(34), nullable=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    account_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    currency: Mapped[str] = mapped_column(
        String(3), default="EUR", server_default="EUR", nullable=False
    )
    balance_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    balance_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    balance_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(_TZ, nullable=True)
    # When all the transactions that the bank offers were last downloaded and stored.
    history_synced_at: Mapped[datetime | None] = mapped_column(_TZ, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TZ, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        _TZ, server_default=func.now(), onupdate=func.now()
    )


class BankSyncAttempt(Base):
    """One download of a connection's accounts, whether or not it worked.

    The banks limit how many a day can happen without the user, so they are counted.
    """

    __tablename__ = "bank_sync_attempts"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bank_connections.id", ondelete="CASCADE"), nullable=False
    )
    # Whether the user asked for it. Those do not count towards the limit.
    is_attended: Mapped[bool] = mapped_column(Boolean, nullable=False)
    started_at: Mapped[datetime] = mapped_column(_TZ, nullable=False)
    # Empty while it runs, and for good if the server stopped meanwhile.
    finished_at: Mapped[datetime | None] = mapped_column(_TZ, nullable=True)
    # A SyncError, or empty if everything was downloaded and stored.
    error: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TZ, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        _TZ, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index(
            "ix_bank_sync_attempts_connection_started", "connection_id", "started_at"
        ),
    )
