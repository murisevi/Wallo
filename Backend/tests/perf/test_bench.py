import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient, ReadTimeout, Response

from scripts.perf import bench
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
    assert client.get.await_count == 3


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
    ],
)
async def test_reads_real_routes_without_bank_credentials(
    client: AsyncClient, monkeypatch, tmp_path: Path, name, status, answer
):
    registration = await client.post(
        "/api/v1/auth/register",
        json={"email": bench.EMAILS[0], "password": bench.PASSWORD, "name": "Perf"},
    )
    assert registration.status_code == 201
    out = tmp_path / "report.json"
    monkeypatch.setattr(
        sys, "argv", ["bench", "--out", str(out), "--repeat", "1", "--only", name]
    )
    monkeypatch.setattr(bench, "check_database", Mock())
    monkeypatch.setattr(bench, "engine", engine_test)
    monkeypatch.setattr(bench, "AsyncSessionLocal", TestSessionLocal)
    monkeypatch.setattr(bench.app, "state", SimpleNamespace())
    await bench.main()
    result = json.loads(out.read_text(encoding="utf-8"))["endpoints"][name]
    assert result["status"] == status
    assert result["answer"] == answer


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
        assert set(report["login"]) == {"login_ms", "longest_block_ms"}
        assert "private-value" not in content
    assert client.post.await_count == (0 if fail == "get" else 5)
    bench.engine.dispose.assert_awaited_once()
    output = capsys.readouterr()
    if fail:
        expected = "login: 1/5" if fail == "login" else "/auth/profile: 1/2"
        assert expected in output.err
    assert "private-value" not in output.out + output.err
