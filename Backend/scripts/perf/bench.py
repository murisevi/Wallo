"""Measure the API in process: latency, SQL statements and rows of each request.

Uses the database filled by ``seed.py`` and never contacts banks or IBKR:

    python -m scripts.perf.bench --out result.json [--redis] [--only reports]

``result.json`` also keeps every answer, so two versions of the code can be compared
with ``python -m scripts.perf.compare before.json after.json``.
"""

import argparse
import asyncio
import json
import statistics
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import redis.asyncio as aioredis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select

from app.auth.models import User
from app.auth.service import create_access_token
from app.config import settings
from app.database import AsyncSessionLocal, engine
from app.main import app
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
    "budgets_copy_empty": "/budgets/copy-source?month=1&year=2001",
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


async def _token(email: str) -> str:
    async with AsyncSessionLocal() as db:
        user_id = await db.scalar(select(User.id).where(User.email == email))
    return create_access_token({"sub": str(user_id)})


async def _measure(client: AsyncClient, path: str, repeat: int) -> dict[str, Any]:
    response = await client.get(path)  # Warm-up: compiled SQL and imports.
    times = []
    for _ in range(repeat):
        SQL.reset()
        start = time.perf_counter()
        response = await client.get(path)
        times.append((time.perf_counter() - start) * 1000)
    return {
        "status": response.status_code,
        "p50_ms": round(statistics.median(times), 2),
        "p95_ms": round(_percentile(times, 0.95), 2),
        "sql": SQL.statements,
        "rows": SQL.rows,
        "sql_ms": round(SQL.seconds * 1000, 2),
        "bytes": len(response.content),
        "answer": response.json() if response.content else None,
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
    await asyncio.sleep(0.02)
    start = time.perf_counter()
    await client.post("/auth/login", json={"email": EMAILS[0], "password": PASSWORD})
    elapsed = time.perf_counter() - start
    done = True
    await watcher
    return {
        "login_ms": round(elapsed * 1000, 1),
        "longest_block_ms": round(worst * 1000, 1),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--repeat", type=int, default=25)
    parser.add_argument("--only", default="")
    parser.add_argument("--redis", action="store_true")
    args = parser.parse_args()
    check_database()

    app.state.redis = (
        aioredis.from_url(settings.redis_url, decode_responses=True)
        if args.redis
        else None
    )
    app.state.eb_client = None
    results: dict[str, Any] = {}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://perf/api/v1",
        headers={"Authorization": f"Bearer {await _token(EMAILS[0])}"},
    ) as client:
        for name, path in ENDPOINTS.items():
            if args.only in name:
                results[name] = await _measure(client, path, args.repeat)
        stalls = [await _login_stall(client) for _ in range(5)]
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
