"""Tests for FlexClient against a mocked transport, with fake time."""

import asyncio
import logging
import traceback
from collections.abc import AsyncGenerator, Callable
from datetime import date
from itertools import pairwise

import httpx
import pytest

from app.investments.exceptions import (
    FlexCredentialsError,
    FlexNoDataError,
    FlexTemporaryError,
)
from app.investments.flex_client import MIN_REQUEST_INTERVAL_S, FlexClient

# In parts, so that the secret scanner does not take them for real ones.
TOKEN = "SECRET" + "123456"
OTHER_TOKEN = "OTHER" + "9876543"
D1 = date(2026, 1, 1)
D2 = date(2026, 12, 31)

REPORT = b'<FlexQueryResponse queryName="Wallo" type="AF"></FlexQueryResponse>'
ACCEPTED = b"""<FlexStatementResponse timestamp="26 December, 2026 04:00 PM EST">
<Status>Success</Status>
<ReferenceCode>5566778899</ReferenceCode>
<url>https://elsewhere.example.com/GetStatement</url>
</FlexStatementResponse>"""


def _failure(code: int, status: str = "Fail") -> bytes:
    return (
        '<FlexStatementResponse timestamp="26 December, 2026 04:00 PM EST">'
        f"<Status>{status}</Status><ErrorCode>{code}</ErrorCode>"
        "<ErrorMessage>Details from IBKR.</ErrorMessage></FlexStatementResponse>"
    ).encode()


class FakeTime:
    """Clock that only moves when somebody sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeIbkr:
    """Plays a script of answers; the last one repeats forever."""

    def __init__(self, time: FakeTime) -> None:
        self.time = time
        self.script: list[bytes | httpx.Response | Exception] = []
        self.requests: list[httpx.Request] = []
        self.sent_at: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.sent_at.append(self.time.now)
        answer = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, content=answer)

    @property
    def endpoints(self) -> list[str]:
        return [r.url.path.rsplit("/", 1)[1] for r in self.requests]


@pytest.fixture
def time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def ibkr(time: FakeTime) -> FakeIbkr:
    return FakeIbkr(time)


@pytest.fixture
async def client(time: FakeTime, ibkr: FakeIbkr) -> AsyncGenerator[FlexClient, None]:
    flex = FlexClient(
        transport=httpx.MockTransport(ibkr), sleep=time.sleep, clock=time.clock
    )
    yield flex
    await flex.close()


async def test_fetch_waits_while_statement_is_generated(
    client: FlexClient, ibkr: FakeIbkr
) -> None:
    ibkr.script = [ACCEPTED, _failure(1019, "Warn"), _failure(1019, "Warn"), REPORT]

    content = await client.fetch_statement(TOKEN, "42", D1, D2)

    assert content.startswith(b"<FlexQueryResponse")
    assert ibkr.endpoints == [
        "SendRequest",
        "GetStatement",
        "GetStatement",
        "GetStatement",
    ]
    send, get = ibkr.requests[0], ibkr.requests[1]
    assert dict(send.url.params) == {
        "t": TOKEN,
        "q": "42",
        "fd": "20260101",
        "td": "20261231",
        "v": "3",
    }
    assert dict(get.url.params) == {"t": TOKEN, "q": "5566778899", "v": "3"}
    assert send.headers["user-agent"] == "Wallo/1.0"
    # The <url> in the answer is ignored: the token only travels to IBKR.
    assert {r.url.host for r in ibkr.requests} == {"ndcdyn.interactivebrokers.com"}
    assert send.url.path == "/AccountManagement/FlexWebService/SendRequest"


async def test_requests_of_one_token_are_spaced(
    client: FlexClient, ibkr: FakeIbkr
) -> None:
    ibkr.script = [ACCEPTED, _failure(1019), _failure(1019), REPORT]

    await client.fetch_statement(TOKEN, "1", D1, D2)

    assert len(ibkr.sent_at) == 4
    assert all(later - sooner >= 6.5 for sooner, later in pairwise(ibkr.sent_at))


async def test_other_token_does_not_wait(
    client: FlexClient, ibkr: FakeIbkr, time: FakeTime
) -> None:
    ibkr.script = [ACCEPTED]
    started = time.now

    await client.request_statement(TOKEN, "1", D1, D2)
    await client.request_statement(OTHER_TOKEN, "1", D1, D2)

    assert ibkr.sent_at == [started, started]


async def test_rejected_token_leaves_only_an_expiring_digest(
    client: FlexClient, ibkr: FakeIbkr, time: FakeTime
) -> None:
    ibkr.script = [_failure(1015)]
    with pytest.raises(FlexCredentialsError):
        await client.request_statement(TOKEN, "1", D1, D2)

    [key] = client._limits
    assert isinstance(key, bytes) and key != TOKEN.encode()
    assert TOKEN not in repr(vars(client))
    client._prune_limits()
    assert key in client._limits
    time.now += MIN_REQUEST_INTERVAL_S
    client._prune_limits()
    assert not client._limits


async def test_full_limiter_waits_instead_of_evicting_a_recent_token(
    client: FlexClient, ibkr: FakeIbkr, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.investments.flex_client.MAX_RATE_LIMITS", 1)
    ibkr.script = [ACCEPTED]
    await client.request_statement(TOKEN, "1", D1, D2)
    await client.request_statement(OTHER_TOKEN, "1", D1, D2)
    assert len(client._limits) == 1
    assert ibkr.sent_at[1] - ibkr.sent_at[0] == MIN_REQUEST_INTERVAL_S


async def test_expiry_during_cancellation_keeps_queued_callers_serialised(
    time: FakeTime, ibkr: FakeIbkr
) -> None:
    sleeping = asyncio.Event()
    release = asyncio.Event()

    async def pause(seconds: float) -> None:
        sleeping.set()
        await release.wait()
        await time.sleep(seconds)

    client = FlexClient(
        transport=httpx.MockTransport(ibkr), sleep=pause, clock=time.clock
    )
    ibkr.script = [ACCEPTED]
    try:
        await client.request_statement(TOKEN, "1", D1, D2)
        waiting = asyncio.create_task(client.request_statement(TOKEN, "1", D1, D2))
        await asyncio.wait_for(sleeping.wait(), timeout=1)
        queued = asyncio.create_task(client.request_statement(TOKEN, "1", D1, D2))
        await asyncio.sleep(0)
        time.now += MIN_REQUEST_INTERVAL_S
        client._prune_limits()
        [limit] = client._limits.values()
        assert limit.users == 2
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        client._prune_limits()
        release.set()
        await asyncio.gather(queued, client.request_statement(TOKEN, "1", D1, D2))
        assert len(ibkr.sent_at) == 3
        assert all(b - a >= MIN_REQUEST_INTERVAL_S for a, b in pairwise(ibkr.sent_at))
        time.now += MIN_REQUEST_INTERVAL_S
        client._prune_limits()
        assert not client._limits
    finally:
        release.set()
        await client.close()


async def test_gives_up_after_180_seconds(
    client: FlexClient, ibkr: FakeIbkr, time: FakeTime
) -> None:
    ibkr.script = [ACCEPTED, _failure(1019)]
    started = time.now

    with pytest.raises(FlexTemporaryError):
        await client.fetch_statement(TOKEN, "1", D1, D2)

    assert 170 <= time.now - started <= 190


async def test_temporary_error_on_request_is_retried(
    client: FlexClient, ibkr: FakeIbkr
) -> None:
    ibkr.script = [_failure(1009), httpx.Response(503), ACCEPTED]

    assert await client.request_statement(TOKEN, "1", D1, D2) == "5566778899"


async def test_request_stops_at_the_given_attempts(
    client: FlexClient, ibkr: FakeIbkr
) -> None:
    ibkr.script = [_failure(1009)]

    with pytest.raises(FlexTemporaryError) as info:
        await client.request_statement(TOKEN, "1", D1, D2, attempts=1)

    assert info.value.code == 1009
    assert len(ibkr.requests) == 1


@pytest.mark.parametrize(
    ("code", "text"),
    [
        (1012, "ha caducado"),
        (1013, "direcciones IP"),
        (1014, "ID de consulta"),
        (1015, "no es válido"),
        (1025, "demasiados intentos fallidos"),
        (1011, "(código 1011)"),
    ],
)
async def test_credential_errors_are_not_retried(
    client: FlexClient, ibkr: FakeIbkr, code: int, text: str
) -> None:
    ibkr.script = [_failure(code)]

    with pytest.raises(FlexCredentialsError) as info:
        await client.fetch_statement(TOKEN, "1", D1, D2)

    assert info.value.code == code
    assert text in info.value.user_message
    assert len(ibkr.requests) == 1


async def test_credential_error_while_retrieving_is_not_retried(
    client: FlexClient, ibkr: FakeIbkr
) -> None:
    ibkr.script = [ACCEPTED, _failure(1025)]

    with pytest.raises(FlexCredentialsError):
        await client.fetch_statement(TOKEN, "1", D1, D2)

    assert len(ibkr.requests) == 2


async def test_1003_is_no_data(client: FlexClient, ibkr: FakeIbkr) -> None:
    ibkr.script = [_failure(1003)]

    with pytest.raises(FlexNoDataError):
        await client.fetch_statement(TOKEN, "1", D1, D2)

    assert len(ibkr.requests) == 1


@pytest.mark.parametrize(
    "answer",
    [
        b"<!DOCTYPE html><html><body>Mantenimiento</body></html>",
        b"<html><br>sin cerrar",
        b"",
        _failure(1999),
    ],
    ids=["html", "broken_html", "empty", "unknown_code"],
)
async def test_unexpected_answer_is_temporary(
    client: FlexClient, ibkr: FakeIbkr, answer: bytes
) -> None:
    ibkr.script = [answer]

    with pytest.raises(FlexTemporaryError):
        await client.fetch_statement(TOKEN, "1", D1, D2)


@pytest.mark.parametrize(
    "make_failure",
    [
        lambda: httpx.Response(500, text=f"error for {TOKEN}"),
        lambda: httpx.ConnectError(f"no route to ?t={TOKEN}"),
        lambda: httpx.ReadTimeout(f"timeout on ?t={TOKEN}"),
    ],
    ids=["http_500", "connect_error", "timeout"],
)
async def test_token_never_leaks(
    client: FlexClient,
    ibkr: FakeIbkr,
    caplog: pytest.LogCaptureFixture,
    make_failure: Callable[[], httpx.Response | Exception],
) -> None:
    caplog.set_level(logging.DEBUG)
    ibkr.script = [make_failure()]

    with pytest.raises(FlexTemporaryError) as info:
        await client.fetch_statement(TOKEN, "1", D1, D2)

    rendered = "".join(traceback.format_exception(info.value))
    assert TOKEN not in rendered
    assert TOKEN not in caplog.text


async def test_token_is_not_logged_on_success(
    client: FlexClient, ibkr: FakeIbkr, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ibkr.script = [ACCEPTED, REPORT]

    await client.fetch_statement(TOKEN, "1", D1, D2)

    assert TOKEN not in caplog.text
