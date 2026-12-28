import asyncio
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient, ReadTimeout, Response
from starlette.routing import NoMatchFound

from app.auth import service as auth_service
from app.auth.models import User
from app.banking.models import BankConnection
from app.config import settings
from scripts.perf import bench, bench_sync, seed
from scripts.perf.contracts import (
    MIN_SAMPLES,
    OLD_SEARCH_PATH,
    SEARCH_BODY,
    SEARCH_PATH,
)
from tests.conftest import TestSessionLocal, engine_test


def _login() -> dict:
    return {
        "access_token": "private-value",
        "user": {
            "id": "00000000-0000-0000-0000-000000000001",
            "name": "Synthetic",
            "email": bench.EMAILS[0],
            "currency": "EUR",
            "created_at": "2025-01-01T00:00:00Z",
        },
    }


def _saved(report: Path) -> dict | None:
    """The report written, if any. Not async, so reading the file here is fine."""
    return json.loads(report.read_text(encoding="utf-8")) if report.exists() else None


@pytest.fixture
async def real_app(monkeypatch, tmp_path: Path) -> Path:
    """Run bench.main() on the app itself. Returns the path for the report."""
    # As in production. The user is stored like scripts.perf.seed does, not registered.
    monkeypatch.setattr(settings, "allow_registration", False)
    monkeypatch.setattr(settings, "enforce_password_policy", True)
    async with TestSessionLocal() as db:
        password = auth_service.hash_password(bench.PASSWORD)
        db.add(User(email=bench.EMAILS[0], name="Perf", hashed_password=password))
        await db.commit()
    monkeypatch.setattr(bench, "check_database", Mock())
    monkeypatch.setattr(bench, "engine", engine_test)
    monkeypatch.setattr(bench, "AsyncSessionLocal", TestSessionLocal)
    monkeypatch.setattr(bench.app, "state", SimpleNamespace())
    return tmp_path / "report.json"


async def test_excludes_warmup_and_keeps_route(monkeypatch):
    client = AsyncMock(spec=AsyncClient)
    client.get.return_value = Response(200, content=b"null")
    ticks = iter([0, 100, 100, 100.001, 101, 101.003])
    monkeypatch.setattr(bench, "time", SimpleNamespace(perf_counter=ticks.__next__))

    result = await bench._measure(client, "/items?page=1", 2)

    assert result["path"] == "/items?page=1"
    assert result["status"] == 200
    assert result["answer"] is None
    assert result["p50_ms"] == 2
    assert result["p95_ms"] == 3
    assert result["samples_ms"] == (1, 3)
    assert (result["method"], result["body"]) == ("GET", None)
    assert client.get.await_count == 3


async def test_private_search_goes_in_the_body():
    client = AsyncMock(spec=AsyncClient)
    client.post.return_value = Response(200, json=[])
    result = await bench._measure(client, ("POST", SEARCH_PATH, SEARCH_BODY), 2)
    assert (result["method"], result["path"]) == ("POST", SEARCH_PATH)
    assert result["body"] == SEARCH_BODY
    client.post.assert_awaited_with(SEARCH_PATH, json=SEARCH_BODY)
    client.get.assert_not_called()


async def test_reports_sql_and_rows_of_the_worst_sample():
    client = AsyncMock(spec=AsyncClient)
    counts = iter([(9, 90), (1, 5), (4, 70), (2, 8)])  # The first one is the warm-up.

    async def get(_path):
        bench.SQL.statements, bench.SQL.rows = next(counts)
        return Response(200, json=[])

    client.get.side_effect = get
    result = await bench._measure(client, "/items", 3)
    assert (result["sql"], result["rows"]) == (4, 70)


@pytest.mark.parametrize(
    ("sql", "rows"),
    [("SELECT 1", 7), ("\n with x AS (SELECT 1) SELECT 1", 7), ("UPDATE x", 0)],
)
def test_counts_rows_read_by_every_kind_of_query(monkeypatch, sql, rows):
    monkeypatch.setattr(bench, "SQL", bench.SqlLog())
    cursor = SimpleNamespace(rowcount=7)
    bench._before(None, cursor)
    bench._after(None, cursor, sql)
    assert (bench.SQL.statements, bench.SQL.rows) == (1, rows)


def test_search_follows_the_version_of_the_app(monkeypatch):
    assert bench.ENDPOINTS["transactions_search"] == ("POST", SEARCH_PATH, SEARCH_BODY)
    missing = Mock(side_effect=NoMatchFound("search_transactions", {}))
    monkeypatch.setattr(bench, "app", SimpleNamespace(url_path_for=missing))
    assert bench._search_request() == OLD_SEARCH_PATH


@pytest.mark.parametrize("status", [204, 307, 401, 404, 500])
async def test_warmup_failure_stops_before_sampling(status):
    client = AsyncMock(spec=AsyncClient)
    client.get.return_value = Response(status, json={"detail": "private-value"})
    with pytest.raises(
        bench.BenchmarkError, match=f"warm-up: 1/1 failed .*{status}"
    ) as e:
        await bench._measure(client, "/items?search=private-value", 2)
    assert "private-value" not in str(e.value)
    assert client.get.await_count == 1


async def test_counts_all_bad_samples_even_when_last_succeeds():
    client = AsyncMock(spec=AsyncClient)
    good = Response(200, json=[])
    client.get.side_effect = [
        good,
        Response(500, text="private-value"),
        Response(200, text="private-value"),
        good,
        ReadTimeout("private-value"),
        Response(500),
        good,
    ]
    with pytest.raises(bench.BenchmarkError, match="4/6 failed") as e:
        await bench._measure(client, "/items", 6)
    message = str(e.value)
    assert "HTTP 500 x2" in message
    assert "invalid JSON x1" in message
    assert "request error x1" in message
    assert "private-value" not in message


@pytest.mark.parametrize(
    "response",
    [
        Response(401, json=_login()),
        Response(200, text="private-value"),
        Response(200, json={"access_token": "private-value"}),
        Response(200, json={**_login(), "access_token": " "}),
        Response(200, json={**_login(), "token_type": "basic"}),
        Response(
            200, json={**_login(), "user": {**_login()["user"], "email": "other"}}
        ),
    ],
)
async def test_login_rejects_bad_response_without_leaking_it(response):
    client = AsyncMock(spec=AsyncClient)
    client.post.return_value = response
    with pytest.raises(bench.BenchmarkError) as e:
        await bench._login_stall(client)
    assert "private-value" not in str(e.value)


async def test_login_stops_watcher_on_request_error():
    client = AsyncMock(spec=AsyncClient)
    client.post.side_effect = ReadTimeout("private-value")
    previous = asyncio.all_tasks()
    with pytest.raises(ReadTimeout):
        await bench._login_stall(client)
    assert not asyncio.all_tasks() - previous


@pytest.mark.parametrize(
    "args", [["--repeat", "0"], ["--repeat", "-1"], ["--only", "xyz"]]
)
async def test_invalid_args_stop_before_database(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["bench", "--out", "unused", *args])
    guard = Mock(side_effect=AssertionError)
    monkeypatch.setattr(bench, "check_database", guard)
    with pytest.raises(SystemExit) as e:
        await bench.main()
    assert e.value.code == 2
    guard.assert_not_called()


@pytest.mark.parametrize(
    ("name", "status", "answer"),
    [
        ("accounts", 200, []),
        ("budgets_copy_empty", 404, {"detail": "No previous budgets found"}),
        (
            "transactions_search",
            200,
            {
                "transactions": [],
                "total": 0,
                "page": 1,
                "page_size": 20,
                "total_pages": 1,
            },
        ),
    ],
)
async def test_reads_real_routes_without_bank_credentials(
    real_app: Path, monkeypatch, name, status, answer
):
    monkeypatch.setattr(
        sys, "argv", ["bench", "--out", str(real_app), "--repeat", "1", "--only", name]
    )
    await bench.main()
    report = _saved(real_app)
    assert report is not None
    result = report["endpoints"][name]
    assert result["status"] == status
    assert result["answer"] == answer


async def test_sign_in_limits_stay_on(real_app: Path, monkeypatch, capsys):
    monkeypatch.setattr(settings, "auth_rate_limit_enabled", True)
    monkeypatch.setattr(settings, "auth_rate_limit_max_attempts", 2)
    monkeypatch.setattr(
        sys,
        "argv",
        ["bench", "--out", str(real_app), "--repeat", "1", "--only", "profile"],
    )
    with pytest.raises(SystemExit) as e:
        await bench.main()
    assert e.value.code == 1
    assert "login: 3/5 failed (HTTP 429 x3)" in capsys.readouterr().err
    assert settings.auth_rate_limit_enabled is True
    assert _saved(real_app) is None


@pytest.mark.parametrize("real", ["user", "bank"])
async def test_refuses_a_copy_of_real_data(real_app: Path, monkeypatch, real):
    async with TestSessionLocal() as db:
        user = User(
            email=f"{'private-value' if real == 'user' else 'bench-1'}@example.com",
            name="Other",
            hashed_password="x",  # noqa: S106
        )
        db.add(user)
        await db.flush()
        if real == "bank":
            db.add(
                BankConnection(
                    user_id=user.id,
                    bank_name="Bank",
                    bank_country="ES",
                    session_id="private-value",
                )
            )
        await db.commit()
    monkeypatch.setattr(
        sys,
        "argv",
        ["bench", "--out", str(real_app), "--repeat", "1", "--only", "profile"],
    )
    with pytest.raises(SystemExit, match="did not create") as e:
        await bench.main()
    assert "private-value" not in str(e.value)
    assert _saved(real_app) is None


async def test_accepts_users_left_by_bench_sync(real_app: Path):
    async with TestSessionLocal() as db:
        email = "bench-1@example.com"
        db.add(User(email=email, name="B", hashed_password="x"))  # noqa: S106
        await db.flush()
        await seed.check_synthetic(db)


async def test_older_app_gets_a_token_without_session(real_app: Path, monkeypatch):
    monkeypatch.delattr(auth_service, "create_user_session")
    create = Mock(return_value="old-token")
    monkeypatch.setattr(auth_service, "create_access_token", create)
    assert await bench._token(bench.EMAILS[0]) == "old-token"


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("postgresql+asyncpg://u:p@localhost/wallo_perf", True),
        ("postgresql+asyncpg://u:p@localhost/wallo_perf?ssl=disable", True),
        ("postgresql+asyncpg://u:p@localhost/wallo", False),
        ("postgresql+asyncpg://u:p@localhost/wallo?application_name=/x_perf", False),
        ("postgresql+asyncpg://u:p@localhost/wallo_perf?database=wallo", False),
        ("postgresql+asyncpg://u:p@localhost", False),
    ],
)
def test_only_a_perf_database_is_allowed(monkeypatch, url, allowed):
    monkeypatch.setattr(settings, "database_url", url)
    if allowed:
        seed.check_database()
    else:
        with pytest.raises(SystemExit):
            seed.check_database()


def test_sample_data_is_invented():
    assert all(email.endswith("@example.com") for email in seed.EMAILS)
    texts = "\n".join(bench_sync.MERCHANTS)
    assert set(re.findall(r"TARJ\. :\*(\d+)", texts)) == {"000000"}
    assert set(re.findall(r", (\w+) ES\b", texts)) == {"VILLAFICTICIA"}


async def test_takes_enough_samples_by_default(monkeypatch, tmp_path: Path):
    out = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["bench", "--out", str(out), "--only", "profile"])
    monkeypatch.setattr(bench, "check_database", Mock())
    monkeypatch.setattr(bench, "app", SimpleNamespace(state=SimpleNamespace()))
    monkeypatch.setattr(bench, "engine", AsyncMock())
    monkeypatch.setattr(bench, "_token", AsyncMock(return_value="private-value"))
    measure = AsyncMock(side_effect=bench.BenchmarkError("stop"))
    monkeypatch.setattr(bench, "_measure", measure)
    with pytest.raises(SystemExit):
        await bench.main()
    assert measure.await_args is not None
    assert measure.await_args.args[2] == MIN_SAMPLES


@pytest.mark.parametrize("fail", [None, "get", "login"])
async def test_cli_writes_only_complete_runs(monkeypatch, tmp_path: Path, capsys, fail):
    out = tmp_path / "report.json"
    monkeypatch.setattr(
        sys, "argv", ["bench", "--out", str(out), "--repeat", "2", "--only", "profile"]
    )
    monkeypatch.setattr(bench, "check_database", Mock())
    monkeypatch.setattr(bench, "app", SimpleNamespace(state=SimpleNamespace()))
    monkeypatch.setattr(bench, "engine", AsyncMock())
    monkeypatch.setattr(bench, "_token", AsyncMock(return_value="private-value"))
    client = AsyncMock(spec=AsyncClient)
    client.__aenter__.return_value = client
    monkeypatch.setattr(bench, "AsyncClient", Mock(return_value=client))
    ok = Response(200, json={"value": 1})
    login = Response(200, json=_login())
    error = Response(503, text="private-value")
    client.get.side_effect = [ok, error if fail == "get" else ok, ok]
    client.post.side_effect = [login, error if fail == "login" else login] + [login] * 3

    if fail:
        with pytest.raises(SystemExit) as e:
            await bench.main()
        assert e.value.code == 1
        assert not out.exists()
    else:
        await bench.main()
        content = out.read_text(encoding="utf-8")
        report = json.loads(content)
        assert list(report["endpoints"]) == ["profile"]
        assert report["endpoints"]["profile"]["answer"] == {"value": 1}
        assert len(report["endpoints"]["profile"]["samples_ms"]) == 2
        assert set(report["login"]) == {"login_ms", "longest_block_ms"}
        assert "private-value" not in content
    assert client.post.await_count == (0 if fail == "get" else 5)
    bench.engine.dispose.assert_awaited_once()
    output = capsys.readouterr()
    if fail:
        expected = "login: 1/5" if fail == "login" else "/auth/profile: 1/2"
        assert expected in output.err
    assert "private-value" not in output.out + output.err
