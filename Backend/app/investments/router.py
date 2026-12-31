from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from fastapi.routing import APIRoute

from app.core.cache import commit_and_invalidate_dashboard
from app.dependencies import CurrentUser, DbSession, RedisClient, SessionFactoryDep
from app.investments import portfolio, service
from app.investments.benchmark import BenchmarkProvider
from app.investments.schemas import (
    ActivityPage,
    AllocationResponse,
    CashflowsResponse,
    CostsResponse,
    IncomeResponse,
    Insight,
    InvestmentConnectionCreate,
    InvestmentConnectionResponse,
    InvestmentConnectionUpdate,
    OverviewResponse,
    PerformanceResponse,
    Period,
    PortfolioResponse,
    PositionResponse,
)
from app.investments.sync import run_sync


class _PrivateInputRoute(APIRoute):
    """FastAPI's 422 answers repeat what was sent, and here that is the token."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def private_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise RequestValidationError(
                    [
                        {key: value for key, value in error.items() if key != "input"}
                        for error in exc.errors()
                    ]
                ) from None

        return private_handler


router = APIRouter(
    prefix="/investments", tags=["investments"], route_class=_PrivateInputRoute
)


def get_flex_client(request: Request) -> service.FlexSource:
    client: service.FlexSource | None = getattr(request.app.state, "flex_client", None)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Las inversiones no están disponibles en este servidor.",
        )
    return client


def get_benchmark_provider(request: Request) -> BenchmarkProvider | None:
    return getattr(request.app.state, "benchmark_provider", None)


FlexClientDep = Annotated[service.FlexSource, Depends(get_flex_client)]
BenchmarkDep = Annotated[BenchmarkProvider | None, Depends(get_benchmark_provider)]


@router.get("/connection", response_model=InvestmentConnectionResponse | None)
async def get_connection_endpoint(
    current_user: CurrentUser, db: DbSession
) -> InvestmentConnectionResponse | None:
    return await service.get_connection(db, current_user.id)


@router.post(
    "/connection",
    response_model=InvestmentConnectionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def connect_endpoint(
    data: InvestmentConnectionCreate,
    current_user: CurrentUser,
    db: DbSession,
    client: FlexClientDep,
    benchmark: BenchmarkDep,
    redis: RedisClient,
    session_factory: SessionFactoryDep,
    background_tasks: BackgroundTasks,
) -> InvestmentConnectionResponse:
    connection, claim_id, requested = await service.connect(
        db, client, current_user.id, data
    )
    background_tasks.add_task(
        run_sync,
        session_factory,
        client,
        connection.id,
        claim_id=claim_id,
        redis=redis,
        benchmark=benchmark,
        requested=requested,
    )
    return connection


@router.patch("/connection", response_model=InvestmentConnectionResponse)
async def update_connection_endpoint(
    data: InvestmentConnectionUpdate,
    current_user: CurrentUser,
    db: DbSession,
    client: FlexClientDep,
) -> InvestmentConnectionResponse:
    return await service.update_connection(db, client, current_user.id, data)


@router.delete("/connection", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_endpoint(
    current_user: CurrentUser, db: DbSession, redis: RedisClient
) -> None:
    await service.disconnect(db, current_user.id)
    await commit_and_invalidate_dashboard(db, redis, current_user.id)


@router.post(
    "/sync",
    response_model=InvestmentConnectionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def sync_endpoint(
    current_user: CurrentUser,
    db: DbSession,
    client: FlexClientDep,
    benchmark: BenchmarkDep,
    redis: RedisClient,
    session_factory: SessionFactoryDep,
    background_tasks: BackgroundTasks,
) -> InvestmentConnectionResponse:
    connection, claim_id = await service.start_sync(db, current_user.id)
    background_tasks.add_task(
        run_sync,
        session_factory,
        client,
        connection.id,
        claim_id=claim_id,
        redis=redis,
        benchmark=benchmark,
    )
    return connection


@router.post("/sync/automatic", response_model=InvestmentConnectionResponse | None)
async def sync_automatically_endpoint(
    current_user: CurrentUser,
    db: DbSession,
    client: FlexClientDep,
    benchmark: BenchmarkDep,
    redis: RedisClient,
    session_factory: SessionFactoryDep,
    background_tasks: BackgroundTasks,
) -> InvestmentConnectionResponse | None:
    """Start a sync if it is time to. For the app to call when it is opened."""
    connection, claim_id = await service.start_automatic_sync(db, current_user.id)
    if connection is not None and claim_id is not None:
        background_tasks.add_task(
            run_sync,
            session_factory,
            client,
            connection.id,
            claim_id=claim_id,
            redis=redis,
            benchmark=benchmark,
        )
    return connection


@router.get("/overview", response_model=OverviewResponse)
async def overview_endpoint(
    current_user: CurrentUser, db: DbSession, period: Period = "1y"
) -> OverviewResponse:
    return await portfolio.get_overview(db, current_user.id, period)


@router.get("/performance", response_model=PerformanceResponse)
async def performance_endpoint(
    current_user: CurrentUser, db: DbSession, period: Period = "1y"
) -> PerformanceResponse:
    return await portfolio.get_performance(db, current_user.id, period)


@router.get("/positions", response_model=list[PositionResponse])
async def positions_endpoint(
    current_user: CurrentUser, db: DbSession
) -> list[PositionResponse]:
    return await portfolio.get_positions(db, current_user.id)


@router.get("/allocation", response_model=AllocationResponse)
async def allocation_endpoint(
    current_user: CurrentUser, db: DbSession
) -> AllocationResponse:
    return await portfolio.get_allocation(db, current_user.id)


@router.get("/portfolio", response_model=PortfolioResponse)
async def portfolio_endpoint(
    current_user: CurrentUser, db: DbSession
) -> PortfolioResponse:
    return await portfolio.get_portfolio(db, current_user.id)


@router.get("/income", response_model=IncomeResponse)
async def income_endpoint(current_user: CurrentUser, db: DbSession) -> IncomeResponse:
    return await portfolio.get_income(db, current_user.id)


@router.get("/costs", response_model=CostsResponse)
async def costs_endpoint(current_user: CurrentUser, db: DbSession) -> CostsResponse:
    return await portfolio.get_costs(db, current_user.id)


@router.get("/cashflows", response_model=CashflowsResponse)
async def cashflows_endpoint(
    current_user: CurrentUser, db: DbSession
) -> CashflowsResponse:
    return await portfolio.get_cashflows(db, current_user.id)


@router.get("/activity", response_model=ActivityPage)
async def activity_endpoint(
    current_user: CurrentUser,
    db: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ActivityPage:
    return await portfolio.get_activity(db, current_user.id, page, page_size)


@router.get("/insights", response_model=list[Insight])
async def insights_endpoint(current_user: CurrentUser, db: DbSession) -> list[Insight]:
    return await portfolio.get_insights(db, current_user.id)
