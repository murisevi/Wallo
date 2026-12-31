import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

# ---------------------------------------------------------------------------
# Import ALL domain models here so Alembic autogenerate picks them up.
# Add each new models.py import as domains are created:
# ---------------------------------------------------------------------------
from app.auth.models import (  # noqa: F401
    AppBootstrapState,
    EmailChangeRequest,
    User,
    UserSession,
)
from app.banking.models import (  # noqa: F401
    BankAccount,
    BankConnection,
    BankOAuthState,
    BankSessionClosure,
    BankSyncAttempt,
)
from app.budgets.models import Budget  # noqa: F401
from app.categories.merchant_mapping import MerchantMapping  # noqa: F401
from app.categories.models import (  # noqa: F401
    Category,
    CategoryBackup,
    CategoryCorrection,
    CategoryRun,
    CategoryRunChange,
    LearnedCategory,
    Merchant,
)
from app.config import settings
from app.database import Base
from app.exchange_rates.models import ExchangeRate  # noqa: F401
from app.goals.models import GoalContribution, SavingsGoal  # noqa: F401
from app.investments.models import (  # noqa: F401
    BenchmarkPrice,
    BrokerConnection,
    InvestmentAccount,
    InvestmentCashMovement,
    InvestmentDividendAccrual,
    InvestmentFxRate,
    InvestmentNavSnapshot,
    InvestmentPosition,
    InvestmentTrade,
)
from app.recurring_charges.models import (  # noqa: F401
    RecurringCharge,
    RecurringExclusion,
    RecurringOccurrence,
)
from app.refunds.models import Refund  # noqa: F401
from app.transactions.models import Transaction  # noqa: F401
from app.transfers.models import SavingsBalance, Transfer  # noqa: F401

# ---------------------------------------------------------------------------

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (no live DB connection)."""
    url = settings.database_url
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection):  # type: ignore[no-untyped-def]
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Run migrations in 'online' mode using an async engine."""
    connectable = create_async_engine(settings.database_url, echo=False)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
