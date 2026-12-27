"""Tables of the investments domain.

Money totals of an account use NUMERIC(12, 2), as in the rest of Wallo. Amounts per
operation, quantities, prices and rates need more: IBKR reports commissions such as
-0.00680792, and fractions of a share exist.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

_TZ = DateTime(timezone=True)
_TOTAL = Numeric(12, 2)
_AMOUNT = Numeric(18, 6)
_PRECISE = Numeric(20, 8)


class _RowMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
        sort_order=-10,
    )
    created_at: Mapped[datetime] = mapped_column(
        _TZ, server_default=func.now(), sort_order=90
    )
    updated_at: Mapped[datetime] = mapped_column(
        _TZ, server_default=func.now(), onupdate=func.now(), sort_order=91
    )


class _AccountDataMixin(_RowMixin):
    """Rows of one account. Each table indexes account_id with its own key."""

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("investment_accounts.id", ondelete="CASCADE"), sort_order=-9
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, sort_order=-8
    )


class BrokerConnection(_RowMixin, Base):
    __tablename__ = "broker_connections"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    broker: Mapped[str] = mapped_column(String(20), default="ibkr")
    token_encrypted: Mapped[str] = mapped_column(Text)
    query_id: Mapped[str] = mapped_column(String(20))
    token_expires_at: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(
        String(20), default="active", server_default="active"
    )
    sync_status: Mapped[str] = mapped_column(
        String(20), default="idle", server_default="idle"
    )
    # Stable across heartbeats. Only this worker can publish or release the sync.
    sync_claim_id: Mapped[uuid.UUID | None] = mapped_column()
    # Renewed after every stored window, so it also tells when the sync got stuck.
    sync_started_at: Mapped[datetime | None] = mapped_column(_TZ)
    last_synced_at: Mapped[datetime | None] = mapped_column(_TZ)
    last_report_date: Mapped[date | None] = mapped_column(Date)
    history_from: Mapped[date | None] = mapped_column(Date)
    history_complete: Mapped[bool] = mapped_column(
        default=False, server_default=false()
    )
    last_error_code: Mapped[int | None] = mapped_column(Integer)
    last_error_message: Mapped[str | None] = mapped_column(String(300))
    empty_sections: Mapped[list[str]] = mapped_column(
        JSON, default=list, server_default="[]"
    )

    __table_args__ = (
        UniqueConstraint("user_id", "broker"),
        CheckConstraint("status IN ('active', 'error')", name="status"),
        CheckConstraint("sync_status IN ('idle', 'running')", name="sync_status"),
    )


class InvestmentAccount(_RowMixin, Base):
    __tablename__ = "investment_accounts"

    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("broker_connections.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    external_account_id: Mapped[str] = mapped_column(String(50))
    alias: Mapped[str | None] = mapped_column(String(200))
    account_type: Mapped[str | None] = mapped_column(String(100))
    base_currency: Mapped[str] = mapped_column(String(3))
    date_opened: Mapped[date | None] = mapped_column(Date)
    # Percentage as IBKR sends it: 1.9 means 1.9 %.
    reported_twr: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    reported_twr_from: Mapped[date | None] = mapped_column(Date)
    reported_twr_to: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (UniqueConstraint("connection_id", "external_account_id"),)


class InvestmentNavSnapshot(_AccountDataMixin, Base):
    """Value of an account at the end of a day, in its base currency."""

    __tablename__ = "investment_nav_snapshots"

    report_date: Mapped[date] = mapped_column(Date)
    total: Mapped[Decimal] = mapped_column(_TOTAL)
    cash: Mapped[Decimal] = mapped_column(_TOTAL)
    stocks: Mapped[Decimal] = mapped_column(_TOTAL)
    funds: Mapped[Decimal] = mapped_column(_TOTAL)
    bonds: Mapped[Decimal] = mapped_column(_TOTAL)
    options: Mapped[Decimal] = mapped_column(_TOTAL)
    crypto: Mapped[Decimal] = mapped_column(_TOTAL)
    accruals: Mapped[Decimal] = mapped_column(_TOTAL)
    other: Mapped[Decimal] = mapped_column(_TOTAL)

    __table_args__ = (UniqueConstraint("account_id", "report_date"),)


class InvestmentPosition(_AccountDataMixin, Base):
    __tablename__ = "investment_positions"

    report_date: Mapped[date] = mapped_column(Date)
    conid: Mapped[str] = mapped_column(String(20))
    symbol: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text)
    asset_class: Mapped[str] = mapped_column(String(20))
    sub_category: Mapped[str | None] = mapped_column(String(50))
    isin: Mapped[str | None] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(3))
    issuer_country: Mapped[str | None] = mapped_column(String(10))
    listing_exchange: Mapped[str | None] = mapped_column(String(50))
    quantity: Mapped[Decimal] = mapped_column(_PRECISE)
    multiplier: Mapped[Decimal] = mapped_column(_PRECISE)
    mark_price: Mapped[Decimal] = mapped_column(_PRECISE)
    position_value: Mapped[Decimal] = mapped_column(_AMOUNT)
    cost_basis: Mapped[Decimal] = mapped_column(_AMOUNT)
    unrealized_pnl: Mapped[Decimal] = mapped_column(_AMOUNT)
    fx_rate_to_base: Mapped[Decimal] = mapped_column(_PRECISE)

    __table_args__ = (UniqueConstraint("account_id", "report_date", "conid"),)


class InvestmentTrade(_AccountDataMixin, Base):
    __tablename__ = "investment_trades"

    external_id: Mapped[str | None] = mapped_column(String(50))
    report_date: Mapped[date] = mapped_column(Date)
    # Without time zone: IBKR sends local time and does not say which one.
    traded_at: Mapped[datetime | None] = mapped_column(DateTime)
    conid: Mapped[str] = mapped_column(String(20))
    symbol: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text)
    asset_class: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[Decimal] = mapped_column(_PRECISE)
    price: Mapped[Decimal] = mapped_column(_PRECISE)
    currency: Mapped[str] = mapped_column(String(3))
    proceeds: Mapped[Decimal] = mapped_column(_AMOUNT)
    commission: Mapped[Decimal] = mapped_column(_AMOUNT)
    commission_currency: Mapped[str] = mapped_column(String(3))
    taxes: Mapped[Decimal] = mapped_column(_AMOUNT)
    realized_pnl: Mapped[Decimal] = mapped_column(_AMOUNT)
    fx_rate_to_base: Mapped[Decimal] = mapped_column(_PRECISE)

    __table_args__ = (
        Index(
            "ix_investment_trades_account_id_report_date", "account_id", "report_date"
        ),
    )


class InvestmentCashMovement(_AccountDataMixin, Base):
    __tablename__ = "investment_cash_movements"

    external_id: Mapped[str | None] = mapped_column(String(50))
    report_date: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(30))
    amount: Mapped[Decimal] = mapped_column(_AMOUNT)
    currency: Mapped[str] = mapped_column(String(3))
    fx_rate_to_base: Mapped[Decimal] = mapped_column(_PRECISE)
    conid: Mapped[str | None] = mapped_column(String(20))
    symbol: Mapped[str | None] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    issuer_country: Mapped[str | None] = mapped_column(String(10))

    __table_args__ = (
        Index(
            "ix_investment_cash_movements_account_id_report_date",
            "account_id",
            "report_date",
        ),
    )


class InvestmentDividendAccrual(_AccountDataMixin, Base):
    """Dividend announced and not paid yet."""

    __tablename__ = "investment_dividend_accruals"

    conid: Mapped[str] = mapped_column(String(20))
    symbol: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text)
    ex_date: Mapped[date | None] = mapped_column(Date)
    pay_date: Mapped[date | None] = mapped_column(Date)
    quantity: Mapped[Decimal] = mapped_column(_PRECISE)
    gross_amount: Mapped[Decimal] = mapped_column(_AMOUNT)
    tax: Mapped[Decimal] = mapped_column(_AMOUNT)
    net_amount: Mapped[Decimal] = mapped_column(_AMOUNT)
    currency: Mapped[str] = mapped_column(String(3))
    fx_rate_to_base: Mapped[Decimal] = mapped_column(_PRECISE)

    __table_args__ = (Index(None, "account_id"),)


class InvestmentFxRate(_AccountDataMixin, Base):
    """Units of the account's base currency per unit of ``currency``."""

    __tablename__ = "investment_fx_rates"

    rate_date: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    base_currency: Mapped[str] = mapped_column(String(3))
    rate: Mapped[Decimal] = mapped_column(_PRECISE)

    __table_args__ = (UniqueConstraint("account_id", "currency", "rate_date"),)


class BenchmarkPrice(_RowMixin, Base):
    """Adjusted close of a benchmark. Public data, shared by every user."""

    __tablename__ = "benchmark_prices"

    symbol: Mapped[str] = mapped_column(String(20))
    price_date: Mapped[date] = mapped_column(Date)
    close: Mapped[Decimal] = mapped_column(_PRECISE)
    currency: Mapped[str] = mapped_column(String(3))

    __table_args__ = (UniqueConstraint("symbol", "price_date"),)
