import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError

from app.core.errors import (
    SafeErrorMiddleware,
    handle_database_error,
    handle_validation_error,
)
from app.core.logging_utils import PrivateAccessLog
from app.database import engine

logger = logging.getLogger(__name__)

# At INFO/DEBUG, HTTP and DB driver loggers can emit URLs, tokens, or SQL params.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
# At DEBUG, the client of the model writes the names of the shops.
logging.getLogger("anthropic").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpcore2").setLevel(logging.WARNING)
logging.getLogger("aiosqlite").setLevel(logging.WARNING)
logging.getLogger("asyncpg").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
# Development keeps the access log, which would show searches and identifiers.
logging.getLogger("uvicorn.access").addFilter(PrivateAccessLog())

# Longest wait, in seconds, for Redis to accept a connection or answer a command.
REDIS_CONNECT_TIMEOUT = 1.0
REDIS_SOCKET_TIMEOUT = 1.0


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Startup — initialise the Enable Banking client once and share via app.state
    from app.banking.client import EnableBankingClient
    from app.banking.demo import DemoEnableBankingClient
    from app.banking.exceptions import EnableBankingAuthError
    from app.banking.sync import run_banking_maintenance, run_daily_syncs
    from app.categories.merchant_model import build_merchant_model
    from app.categories.merchant_profiles import run_merchant_profiles
    from app.categories.quality import run_quality_checks
    from app.categories.seed import seed_default_categories
    from app.config import settings
    from app.database import AsyncSessionLocal
    from app.exchange_rates.service import run_rate_updates
    from app.investments.benchmark import build_benchmark_provider
    from app.investments.service import build_flex_client

    settings.validate_demo_isolation()
    settings.require_valid_session_secret()

    if settings.enable_banking_environment.lower() == "demo":
        app.state.eb_client = DemoEnableBankingClient()
        logger.info("Enable Banking demo client initialised (offline simulation)")
    else:
        settings.check_enable_banking()
        try:
            app.state.eb_client = EnableBankingClient()
            logger.info("Enable Banking client initialised successfully")
        except EnableBankingAuthError as exc:
            logger.error(
                "Enable Banking client failed to initialise: %s",
                type(exc).__name__,
            )
            app.state.eb_client = None

    app.state.flex_client = build_flex_client()
    app.state.benchmark_provider = build_benchmark_provider()
    merchant_model = build_merchant_model()

    # Seed system categories (idempotent — no-op if already present)
    async with AsyncSessionLocal() as db:
        mapping = await seed_default_categories(db)
        logger.info("Default categories ready (%d categories)", len(mapping))

    # Redis — optional cache layer (app continues without it if unavailable)
    redis_client = None
    try:
        import redis.asyncio as aioredis  # type: ignore[import-untyped]

        redis_client = aioredis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=REDIS_CONNECT_TIMEOUT,
            socket_timeout=REDIS_SOCKET_TIMEOUT,
        )
        await redis_client.ping()
        app.state.redis = redis_client
        logger.info("Redis cache connected")
    except Exception as exc:
        if redis_client is not None:
            with suppress(Exception):
                await redis_client.aclose()
        # Type only: the message can include the Redis URL or credentials.
        logger.warning("Redis unavailable — cache disabled: %s", type(exc).__name__)
        app.state.redis = None

    background = [
        asyncio.create_task(run_rate_updates(AsyncSessionLocal)),
        # Also without a client: abandoned references must expire even if the bank
        # cannot be reached.
        asyncio.create_task(
            run_banking_maintenance(AsyncSessionLocal, app.state.eb_client)
        ),
        asyncio.create_task(
            run_merchant_profiles(AsyncSessionLocal, merchant_model, app.state.redis)
        ),
        asyncio.create_task(run_quality_checks(AsyncSessionLocal)),
    ]
    if app.state.eb_client is not None and settings.banking_auto_sync:
        background.append(
            asyncio.create_task(
                run_daily_syncs(AsyncSessionLocal, app.state.eb_client, app.state.redis)
            )
        )

    yield

    # Shutdown
    for task in background:
        task.cancel()
    await asyncio.gather(*background, return_exceptions=True)
    if getattr(app.state, "eb_client", None) is not None:
        await app.state.eb_client.close()
    await app.state.flex_client.close()
    if merchant_model is not None:
        await merchant_model.close()
    if app.state.benchmark_provider is not None:
        await app.state.benchmark_provider.close()
    if getattr(app.state, "redis", None) is not None:
        await app.state.redis.aclose()
    await engine.dispose()


app = FastAPI(
    title="Wallo API",
    description="Personal Finance Management — PSD2 Open Banking",
    version="0.1.0",
    lifespan=lifespan,
)

app.exception_handler(RequestValidationError)(handle_validation_error)
app.exception_handler(SQLAlchemyError)(handle_database_error)

from app.config import settings as _settings  # noqa: E402

# Added before CORS, so inside it: the browser can also read the answer to an error.
app.add_middleware(SafeErrorMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in _settings.cors_origins.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from app.auth.router import router as auth_router  # noqa: E402
from app.banking.router import router as banking_router  # noqa: E402
from app.budgets.router import router as budgets_router  # noqa: E402
from app.categories.router import router as categories_router  # noqa: E402
from app.dashboard.router import router as dashboard_router  # noqa: E402
from app.goals.router import router as goals_router  # noqa: E402
from app.investments.router import router as investments_router  # noqa: E402
from app.recurring_charges.router import (  # noqa: E402
    router as recurring_charges_router,
)
from app.refunds.router import router as refunds_router  # noqa: E402
from app.reports.router import router as reports_router  # noqa: E402
from app.transactions.router import router as transactions_router  # noqa: E402
from app.transfers.router import router as transfers_router  # noqa: E402

app.include_router(auth_router, prefix="/api/v1")
app.include_router(banking_router, prefix="/api/v1")
app.include_router(transactions_router, prefix="/api/v1")
app.include_router(transfers_router, prefix="/api/v1")
app.include_router(refunds_router, prefix="/api/v1")
app.include_router(dashboard_router, prefix="/api/v1")
app.include_router(budgets_router, prefix="/api/v1")
app.include_router(categories_router, prefix="/api/v1")
app.include_router(reports_router, prefix="/api/v1")
app.include_router(recurring_charges_router, prefix="/api/v1")
app.include_router(goals_router, prefix="/api/v1")
app.include_router(investments_router, prefix="/api/v1")


@app.get("/health", tags=["meta"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
