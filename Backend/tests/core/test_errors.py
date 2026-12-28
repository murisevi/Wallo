"""T3.2 — What fails is logged and answered without private data."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.exceptions import RequestValidationError
from httpx import AsyncClient
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request
from starlette.types import Message, Receive, Scope, Send

from app.auth.models import User
from app.auth.service import create_user_session
from app.config import settings
from app.core.errors import (
    INVALID_VALUE,
    MAX_REPORTED_ERRORS,
    SafeErrorMiddleware,
    handle_validation_error,
)
from app.core.logging_utils import PrivateAccessLog, error_origin, route_template
from tests.conftest import TestSessionLocal

MARKER = "PRIVATE_MARKER_6620"


@pytest.fixture
async def headers() -> dict[str, str]:
    async with TestSessionLocal() as db:
        user = User(
            email="errors@example.com",
            name="Errors",
            hashed_password="unused",  # noqa: S106 - nobody logs in
        )
        db.add(user)
        await db.flush()
        token, _ = await create_user_session(db, user.id)
        await db.commit()
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(
    ("error", "event", "detail"),
    [
        (RuntimeError(MARKER), "unhandled_error", "Error interno del servidor."),
        (
            IntegrityError("INSERT", {"name": MARKER}, Exception(MARKER)),
            "db_error",
            "No se pudo completar la operación en la base de datos.",
        ),
    ],
)
async def test_failures_do_not_reach_the_server(
    client: AsyncClient,
    headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    event: str,
    detail: str,
) -> None:
    """Uvicorn would log them with their traceback, and ``client`` would raise them."""
    monkeypatch.setattr("app.goals.router.get_goal", AsyncMock(side_effect=error))
    goal_id = uuid.uuid4()
    origin = settings.cors_origins.split(",")[0].strip()

    with caplog.at_level(logging.DEBUG):
        response = await client.get(
            f"/api/v1/goals/{goal_id}", headers={**headers, "Origin": origin}
        )

    assert response.status_code == 500
    assert response.json() == {"detail": detail}
    # Otherwise the browser would hide the answer from the frontend.
    assert response.headers["access-control-allow-origin"] == origin
    assert MARKER not in caplog.text

    (record,) = [r for r in caplog.records if r.name == "app.core.errors"]
    assert record.exc_info is None
    message = record.getMessage()
    assert message.startswith(f"{event} op=GET ")
    assert f"code={type(error).__name__} at=app.goals.router:" in message
    assert "/goals/{goal_id}" in message
    assert str(goal_id) not in message


async def test_failure_once_the_response_has_started(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fails_halfway(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError(MARKER)

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {"type": "http", "method": "GET", "path": f"/{MARKER}"}
    await SafeErrorMiddleware(fails_halfway)(scope, AsyncMock(), send)

    assert [message["type"] for message in sent] == ["http.response.start"]
    assert "unhandled_error op=GET route=<unmatched> code=RuntimeError" in caplog.text
    assert MARKER not in caplog.text


async def test_validation_explains_the_error_without_the_value(
    client: AsyncClient, headers: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    async def message(method: str, path: str, body: Any = None) -> str:
        response = await client.request(
            method, f"/api/v1{path}", json=body, headers=headers
        )
        assert response.status_code == 422
        assert MARKER not in response.text
        (error,) = response.json()["detail"]
        assert set(error) == {"loc", "msg", "type"}
        return str(error["msg"])

    goal = {"name": "Viaje", "target_amount": "10"}
    with caplog.at_level(logging.DEBUG):
        # The messages of these two quote part of what was sent.
        login = {"email": f"{MARKER}@@example.com", "password": "x"}
        assert await message("POST", "/auth/login", login) == INVALID_VALUE
        assert await message("GET", f"/goals/{MARKER}") == INVALID_VALUE

        too_long = {**goal, "name": MARKER * 10}
        assert "100" in await message("POST", "/goals/", too_long)
        cents = {**goal, "target_amount": "10.001"}
        assert "dos decimales" in await message("POST", "/goals/", cents)

    assert MARKER not in "".join(
        r.getMessage() for r in caplog.records if r.name.startswith("app.")
    )


async def test_validation_answers_have_a_limited_size() -> None:
    errors = [
        {"type": "int_parsing", "loc": ("body", i), "msg": "Not a number", "input": "x"}
        for i in range(MAX_REPORTED_ERRORS * 50)
    ]
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})

    response = await handle_validation_error(request, RequestValidationError(errors))

    assert len(json.loads(bytes(response.body))["detail"]) == MAX_REPORTED_ERRORS


def test_access_log_has_neither_queries_nor_identifiers() -> None:
    path = f"/api/v1/goals/{uuid.uuid4()}?search={MARKER}"
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", path, "1.1", 200),
        None,
    )

    assert logging.getLogger("uvicorn.access").filter(record)

    expected = '127.0.0.1:5000 - "GET /api/v1/goals/<id> HTTP/1.1" 200'
    assert record.getMessage() == expected


def test_access_log_filter_ignores_other_messages() -> None:
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, "Ready", None, None
    )
    assert PrivateAccessLog().filter(record)
    assert record.getMessage() == "Ready"


def test_descriptions_without_route_or_own_code() -> None:
    assert route_template({"path": f"/{MARKER}"}) == "<unmatched>"
    assert error_origin(ValueError(MARKER)) == "<external>"
