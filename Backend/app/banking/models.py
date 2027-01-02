import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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
    A renewed consent also has those of the previous one: see ``_carry_attempts``.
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
    # Empty while it runs, and for good if it says nothing about this connection: the
    # server stopped meanwhile, its answer was discarded, or it was of another consent.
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


class BankOAuthState(Base):
    """T3.4: Single-use expiring OAuth state bound to user, session, bank & op."""

    __tablename__ = "bank_oauth_states"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    state_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_jti: Mapped[str] = mapped_column(String(64), nullable=False)
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bank_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    bank_name: Mapped[str] = mapped_column(String(200), nullable=False)
    bank_country: Mapped[str] = mapped_column(String(2), nullable=False)
    redirect_url: Mapped[str] = mapped_column(String(500), nullable=False)
    # connect | renew
    operation: Mapped[str] = mapped_column(
        String(20), nullable=False, default="connect", server_default="connect"
    )
    # The connection that a renewal replaces. Empty for a new connection.
    source_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bank_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # pending | consumed (being exchanged, or done) | expired | failed | cancelled (the
    # user disconnected the bank before coming back from it)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    expires_at: Mapped[datetime] = mapped_column(_TZ, nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(_TZ, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TZ, server_default=func.now())

    __table_args__ = (Index("ix_bank_oauth_states_user_status", "user_id", "status"),)


class BankSessionClosure(Base):
    """T3.5: Durable bounded retry queue for closing external provider sessions."""

    __tablename__ = "bank_session_closures"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bank_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Minimal external reference kept only while pending; cleared once closed/expired.
    # Unique, so that a session is never queued twice.
    session_id_ref: Mapped[str | None] = mapped_column(
        String(100), unique=True, nullable=True
    )
    # pending | closed | failed | expired
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    # Goes up when an attempt is reserved, before the request. It also tells whether
    # the reservation still belongs to whoever finishes it.
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    # While an attempt runs, when its reservation ends if the server stops meanwhile.
    next_retry_at: Mapped[datetime | None] = mapped_column(_TZ, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(_TZ, nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TZ, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        _TZ, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("ix_bank_session_closures_status_retry", "status", "next_retry_at"),
    )
