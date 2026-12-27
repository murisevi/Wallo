"""Measure the API in process: latency, SQL statements and rows of each request.

Uses the database filled by ``seed.py`` and never contacts banks or IBKR:

    python -m scripts.perf.bench --out result.json [--redis] [--only reports]

Only successful runs write a report. Compare the saved answers with
``python -m scripts.perf.compare before.json after.json [--only reports]``.
"""

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, TypeVar

import redis.asyncio as aioredis
from httpx import ASGITransport, AsyncClient, HTTPError, Response
from sqlalchemy import event, select

from app.auth.models import User
from app.auth.schemas import TokenResponse
from app.auth.service import create_access_token
from app.config import settings
from app.database import AsyncSessionLocal, engine
from app.main import app
from scripts.perf.contracts import EMPTY_BUDGET_PATH, expected_response
from scripts.perf.seed import EMAILS, PASSWORD, check_database

TODAY = date.today()
QUARTER = f"period=quarter&date={TODAY.replace(day=1).isoformat()}"
MONTH = f"month={TODAY.month}&year={TODAY.year}"

ENDPOINTS = {
    "me": "/auth/me",
    "profile": "/auth/profile",
    "dashboard": "/dashboard/",
    "accounts": "/banking/accounts",
    "categories": "/categories/",
    "transactions": "/transactions/?page=1&page_size=20",
    "transactions_deep": "/transactions/?page=400&page_size=20",
    "transactions_search": "/transactions/?page=1&page_size=20&search=mercadona",
    "budgets": f"/budgets/?{MONTH}",
    "budgets_copy_source": f"/budgets/copy-source?{MONTH}",
    "budgets_copy_empty": EMPTY_BUDGET_PATH,
    "goals": "/goals/",
    "recurring": "/recurring-charges/",
    "reports_balance": f"/reports/balance-evolution?{QUARTER}",
    "reports_spending": f"/reports/spending-by-category?{QUARTER}",
    "reports_income": f"/reports/income-by-category?{QUARTER}",
    "reports_flow": f"/reports/income-vs-expenses?{QUARTER}",
    "reports_sankey": f"/reports/cashflow-sankey?{QUARTER}",
    "reports_cashflow": f"/reports/cashflow?{QUARTER}",
    "reports_overview": f"/reports/overview?{QUARTER}",
    "reports_year": "/reports/spending-by-category?period=year",
    "investments_connection": "/investments/connection",
    "investments_overview": "/investments/overview?period=1y",
    "investments_overview_all": "/investments/overview?period=all",
    "investments_performance": "/investments/performance?period=1y",
    "investments_performance_all": "/investments/performance?period=all",
    "investments_positions": "/investments/positions",
    "investments_allocation": "/investments/allocation",
    "investments_portfolio": "/investments/portfolio",
    "investments_income": "/investments/income",
    "investments_costs": "/investments/costs",
    "investments_cashflows": "/investments/cashflows",
    "investments_activity": "/investments/activity?page=1&page_size=20",
    "investments_insights": "/investments/insights",
}


@dataclass
class SqlLog:
    statements: int = 0
    rows: int = 0
    seconds: float = 0.0
    started: dict[int, float] = field(default_factory=dict)

    def reset(self) -> None:
        self.statements = self.rows = 0
        self.seconds = 0.0


SQL = SqlLog()


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def _before(_conn: Any, cursor: Any, *_: Any) -> None:
    SQL.started[id(cursor)] = time.perf_counter()


@event.listens_for(engine.sync_engine, "after_cursor_execute")
def _after(_conn: Any, cursor: Any, sql: str, *_: Any) -> None:
    SQL.statements += 1
    SQL.seconds += time.perf_counter() - SQL.started.pop(id(cursor))
    if sql.lstrip()[:6].upper() == "SELECT":
        SQL.rows += max(cursor.rowcount, 0)


def _percentile(values: Sequence[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(int(len(ordered) * fraction), len(ordered) - 1)]


class BenchmarkError(Exception):
    """A safe diagnostic that never includes response bodies or credentials."""


async def _token(email: str) -> str:
    async with AsyncSessionLocal() as db:
        user_id = await db.scalar(select(User.id).where(User.email == email))
    if user_id is None:
        raise BenchmarkError("Seed user missing. Run scripts.perf.seed first.")
    return create_access_token({"sub": str(user_id)})


def _answer(response: Response, path: str) -> Any:
    if response.status_code not in (200, 404):
        raise BenchmarkError(f"HTTP {response.status_code}")
    try:
        answer = response.json()
    except ValueError:
        raise BenchmarkError("invalid JSON") from None
    if not expected_response(path, response.status_code, answer):
        raise BenchmarkError(f"unexpected HTTP {response.status_code} response")
    return answer


T = TypeVar("T")


async def _samples(
    label: str, count: int, measure: Callable[[], Awaitable[T]]
) -> list[T]:
    samples = []
    failures: Counter[str] = Counter()
    for _ in range(count):
        try:
            samples.append(await measure())
        except BenchmarkError as exc:
            failures[str(exc)] += 1
        except HTTPError:
            failures["request error"] += 1
    if failures:
        reasons = ", ".join(f"{reason} x{n}" for reason, n in failures.items())
        raise BenchmarkError(f"{label}: {failures.total()}/{count} failed ({reasons})")
    return samples


async def _measure(client: AsyncClient, path: str, repeat: int) -> dict[str, Any]:
    result: dict[str, Any] = {"path": path}

    async def sample() -> float:
        SQL.reset()
        start = time.perf_counter()
        response = await client.get(path)
        elapsed = (time.perf_counter() - start) * 1000
        result.update(
            status=response.status_code,
            bytes=len(response.content),
            answer=_answer(response, path),
        )
        return elapsed

    label = path.partition("?")[0]
    await _samples(f"{label} warm-up", 1, sample)
    times = await _samples(label, repeat, sample)
    return {
        **result,
        "p50_ms": round(statistics.median(times), 2),
        "p95_ms": round(_percentile(times, 0.95), 2),
        "sql": SQL.statements,
        "rows": SQL.rows,
        "sql_ms": round(SQL.seconds * 1000, 2),
    }


async def _login_stall(client: AsyncClient) -> dict[str, float]:
    """Longest time the event loop stayed blocked while someone logged in."""
    worst = 0.0
    done = False

    async def watch() -> None:
        nonlocal worst
        while not done:
            start = time.perf_counter()
            await asyncio.sleep(0.001)
            worst = max(worst, time.perf_counter() - start)

    watcher = asyncio.create_task(watch())
    try:
        await asyncio.sleep(0.02)
        start = time.perf_counter()
        response = await client.post(
            "/auth/login", json={"email": EMAILS[0], "password": PASSWORD}
        )
        elapsed = time.perf_counter() - start
    finally:
        done = True
        await watcher

    try:
        login = TokenResponse.model_validate(_answer(response, "/auth/login"))
    except ValueError:
        raise BenchmarkError("invalid login response") from None
    if (
        not login.access_token.strip()
        or login.token_type.lower() != "bearer"
        or login.user.email != EMAILS[0]
    ):
        raise BenchmarkError("invalid login response")
    return {
        "login_ms": round(elapsed * 1000, 1),
        "longest_block_ms": round(worst * 1000, 1),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--repeat", type=int, default=25)
    parser.add_argument("--only", default="", help="Substring of endpoint names")
    parser.add_argument("--redis", action="store_true")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    selected = {name: path for name, path in ENDPOINTS.items() if args.only in name}
    if not selected:
        parser.error("--only matched no endpoints")
    check_database()

    app.state.redis = (
        aioredis.from_url(settings.redis_url, decode_responses=True)
        if args.redis
        else None
    )
    # /banking/accounts reads the database but its service requires a client.
    # A sentinel satisfies the dependency and fails on any attempt to call a bank.
    app.state.eb_client = object()
    results: dict[str, Any] = {}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://perf/api/v1",
            headers={"Authorization": f"Bearer {await _token(EMAILS[0])}"},
        ) as client:
            for name, path in selected.items():
                results[name] = await _measure(client, path, args.repeat)
            stalls = await _samples("login", 5, lambda: _login_stall(client))
    except BenchmarkError as exc:
        parser.exit(1, f"Benchmark failed: {exc}\n")
    finally:
        app.state.eb_client = None
        if app.state.redis is not None:
            await app.state.redis.aclose()
        await engine.dispose()

    print(
        f"{'endpoint':30}{'http':>5}{'p50':>9}{'p95':>9}{'sql':>5}{'rows':>7}{'KiB':>8}"
    )
    for name, r in results.items():
        print(
            f"{name:30}{r['status']:>5}{r['p50_ms']:>9}{r['p95_ms']:>9}"
            f"{r['sql']:>5}{r['rows']:>7}{r['bytes'] / 1024:>8.1f}"
        )
    login = {
        key: statistics.median(s[key] for s in stalls)
        for key in ("login_ms", "longest_block_ms")
    }
    print("login", login)
    with open(args.out, "w", encoding="utf-8") as file:  # noqa: ASYNC230
        json.dump({"endpoints": results, "login": login}, file)


if __name__ == "__main__":
    asyncio.run(main())
