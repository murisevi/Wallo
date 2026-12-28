"""Tests for EnableBankingClient using mocked HTTP responses."""

from collections.abc import AsyncGenerator, Generator
from decimal import Decimal
from functools import partial
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.banking.client import EnableBankingClient
from app.banking.exceptions import (
    EnableBankingAPIError,
    EnableBankingAuthError,
    EnableBankingError,
    EnableBankingRateLimitError,
    EnableBankingSessionError,
    EnableBankingTransportError,
)


@pytest.fixture(scope="module")
def mock_key(tmp_path_factory):
    """Create a throwaway RSA key so PyJWT can sign (read-only, so shared)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key_file = tmp_path_factory.mktemp("keys") / "test.pem"
    key_file.write_bytes(pem)
    return str(key_file)


def _refuse_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Unexpected HTTP request: {request.method} {request.url}")


@pytest.fixture
async def client(mock_key) -> AsyncGenerator[EnableBankingClient, None]:
    """Create an EnableBankingClient with mocked config and no network access.

    The explicit transport also avoids loading the TLS certificates for every
    test, which is by far the slowest part of building the client.
    """
    offline_http = partial(
        httpx.AsyncClient, transport=httpx.MockTransport(_refuse_network)
    )
    with (
        patch("app.banking.client.settings") as mock_settings,
        patch("app.banking.client.httpx.AsyncClient", new=offline_http),
    ):
        mock_settings.enable_banking_app_id = "test-app-id"
        mock_settings.enable_banking_private_key_path = mock_key
        c = EnableBankingClient()
    async with c:
        yield c


@pytest.fixture
def timeline(client) -> Generator[MagicMock, None, None]:
    """Record HTTP requests and retry waits, in order, without really waiting."""
    recorder = MagicMock()
    recorder.request = AsyncMock()
    recorder.sleep = AsyncMock()
    client._http.request = recorder.request
    with patch("app.banking.client.asyncio.sleep", new=recorder.sleep):
        yield recorder


def _steps(timeline: MagicMock) -> list[object]:
    """Return "request" for each request and the seconds of each wait, in order."""
    return [
        entry.args[0] if entry[0] == "sleep" else "request"
        for entry in timeline.mock_calls
        if entry[0] in ("request", "sleep")
    ]


def _mock_response(
    status_code: int = 200,
    json_data: dict | None = None,
    text: str = "",
    headers: dict | None = None,
):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.is_success = 200 <= status_code < 300
    resp.json.return_value = json_data or {}
    resp.text = text
    resp.headers = headers or {}
    return resp


# ── list_aspsps ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_aspsps(client):
    fake_aspsps = [
        {"name": "Mock ASPSP", "country": "ES", "logo": "https://logo.png"},
    ]
    client._http.request = AsyncMock(
        return_value=_mock_response(200, {"aspsps": fake_aspsps})
    )

    result = await client.list_aspsps("ES")

    assert len(result) == 1
    assert result[0]["name"] == "Mock ASPSP"
    client._http.request.assert_called_once()
    call_args = client._http.request.call_args
    assert call_args[0] == ("GET", "/aspsps")
    assert call_args[1]["params"] == {
        "country": "ES",
        "psu_type": "personal",
        "service": "AIS",
    }


@pytest.mark.asyncio
async def test_list_aspsps_all_countries(client):
    fake_aspsps = [
        {"name": "BBVA", "country": "ES", "logo": None},
        {"name": "Danske Bank", "country": "DK", "logo": None},
    ]
    client._http.request = AsyncMock(
        return_value=_mock_response(200, {"aspsps": fake_aspsps})
    )

    result = await client.list_aspsps(None)

    assert len(result) == 2
    call_args = client._http.request.call_args
    assert call_args[0] == ("GET", "/aspsps")
    assert call_args[1]["params"] == {"psu_type": "personal", "service": "AIS"}


@pytest.mark.asyncio
async def test_list_aspsps_uppercases_country(client):
    client._http.request = AsyncMock(
        return_value=_mock_response(
            200, {"aspsps": [{"name": "Danske Bank", "country": "DK"}]}
        )
    )

    result = await client.list_aspsps("dk")

    assert result[0]["country"] == "DK"
    call_args = client._http.request.call_args
    assert call_args[1]["params"] == {
        "country": "DK",
        "psu_type": "personal",
        "service": "AIS",
    }


# ── start_authorization ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_start_authorization(client):
    client._http.request = AsyncMock(
        return_value=_mock_response(
            200,
            {
                "url": "https://bank.example.com/auth",
                "authorization_id": "auth-uuid-123",
            },
        )
    )

    result = await client.start_authorization(
        "BBVA", "ES", "http://localhost:3000/callback"
    )

    assert result["url"] == "https://bank.example.com/auth"
    assert result["authorization_id"] == "auth-uuid-123"
    call_args = client._http.request.call_args
    body = call_args[1]["json"]
    assert body["aspsp"] == {"name": "BBVA", "country": "ES"}
    assert body["psu_type"] == "personal"
    assert body["access"]["balances"] is True
    assert body["access"]["transactions"] is True


# ── create_session ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_session(client):
    client._http.request = AsyncMock(
        return_value=_mock_response(
            200,
            {
                "session_id": "sess-uuid",
                "accounts": [
                    {
                        "uid": "acc-uid-1",
                        "account_id": {"iban": "ES1234567890"},
                        "name": "Cuenta corriente",
                        "currency": "EUR",
                        "cash_account_type": "CACC",
                        "product": None,
                    }
                ],
                "aspsp": {"name": "Mock", "country": "ES"},
                "access": {"valid_until": "2026-07-01T00:00:00.000Z"},
            },
        )
    )

    result = await client.create_session("auth-code-xyz")

    assert result["session_id"] == "sess-uuid"
    assert len(result["accounts"]) == 1
    acc = result["accounts"][0]
    assert acc["uid"] == "acc-uid-1"
    assert acc["iban"] == "ES1234567890"
    assert acc["currency"] == "EUR"


# ── get_account_balances ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_account_balances(client):
    client._http.request = AsyncMock(
        return_value=_mock_response(
            200,
            {
                "balances": [
                    {
                        "balance_type": "ITAV",
                        "balance_amount": {"amount": "1234.56", "currency": "EUR"},
                        "reference_date": "2026-04-04",
                    },
                ]
            },
        )
    )

    result = await client.get_account_balances("acc-uid-1")

    assert len(result) == 1
    assert result[0]["balance_type"] == "ITAV"
    assert result[0]["amount"] == Decimal("1234.56")
    assert result[0]["currency"] == "EUR"


# ── get_account_transactions ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_account_transactions(client):
    client._http.request = AsyncMock(
        return_value=_mock_response(
            200,
            {
                "transactions": [
                    {
                        "transaction_id": "txn-1",
                        "booking_date": "2026-04-01",
                        "credit_debit_indicator": "DBIT",
                        "status": "BOOK",
                        "transaction_amount": {"amount": "-15.50", "currency": "EUR"},
                        "creditor": {"name": "Supermercado"},
                        "remittance_information": ["Compra alimentacion"],
                    },
                    {"transaction_amount": {"amount": None}},
                    {"transaction_amount": {}},
                ],
                "continuation_key": None,
            },
        )
    )

    result = await client.get_account_transactions("acc-uid-1")

    assert result["continuation_key"] is None
    assert [row["amount"] for row in result["transactions"]] == [
        Decimal("-15.50"),
        None,
        None,
    ]
    txn = result["transactions"][0]
    assert txn["amount"] == Decimal("-15.50")
    assert txn["creditor_name"] == "Supermercado"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        ({"code": "CARD_PAYMENT", "sub_code": None}, "CARD_PAYMENT"),
        ({"code": "PMNT", "sub_code": "ICDT-STDO"}, "PMNT-ICDT-STDO"),
        ({"code": None, "sub_code": None}, None),
        ({"code": "C" * 60}, "C" * 50),
        (None, None),
    ],
)
async def test_the_bank_code_of_a_transaction_is_stored_as_text(client, sent, stored):
    """Revolut sends an object, and its transactions could not be stored."""
    transaction = {"transaction_amount": {"amount": "3.00", "currency": "EUR"}}
    if sent is not None:
        transaction["bank_transaction_code"] = sent
    client._http.request = AsyncMock(
        return_value=_mock_response(200, {"transactions": [transaction]})
    )

    (row,) = (await client.get_account_transactions("a"))["transactions"]

    assert row["bank_transaction_code"] == stored


# ── get_all_transactions (pagination) ────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_all_transactions_pagination(client):
    """Verify the client follows continuation_key across multiple pages."""
    txn1 = {
        "transaction_id": "t1",
        "transaction_amount": {"amount": "10.00", "currency": "EUR"},
    }
    txn2 = {
        "transaction_id": "t2",
        "transaction_amount": {"amount": "20.00", "currency": "EUR"},
    }
    page1 = _mock_response(
        200,
        {
            "transactions": [txn1],
            "continuation_key": "page2-key",
        },
    )
    page2 = _mock_response(
        200,
        {
            "transactions": [],  # empty page with key — must keep going
            "continuation_key": "page3-key",
        },
    )
    page3 = _mock_response(
        200,
        {
            "transactions": [txn2],
            "continuation_key": None,  # done
        },
    )
    client._http.request = AsyncMock(side_effect=[page1, page2, page3])

    result = await client.get_all_transactions("acc-uid-1")

    assert len(result) == 2
    assert result[0]["transaction_id"] == "t1"
    assert result[1]["transaction_id"] == "t2"
    assert client._http.request.call_count == 3


# ── Error handling ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_auth_error_raises(client):
    client._http.request = AsyncMock(
        return_value=_mock_response(401, text="Unauthorized")
    )
    with pytest.raises(EnableBankingAuthError):
        await client.list_aspsps("ES")


@pytest.mark.asyncio
async def test_rate_limit_retries_then_raises(client, timeline):
    # 7 differs from both the default (5) and the 5xx backoff (1, 2)
    timeline.request.return_value = _mock_response(
        429,
        text="Too many requests",
        headers={"retry-after": "7"},
    )

    with pytest.raises(EnableBankingRateLimitError) as exc_info:
        await client.list_aspsps("ES")

    assert exc_info.value.retry_after == 7
    # MAX_RETRIES requests, waiting Retry-After between them but not at the end
    assert _steps(timeline) == ["request", 7, "request", 7, "request"]


@pytest.mark.asyncio
async def test_server_error_retries_then_raises(client, timeline):
    timeline.request.return_value = _mock_response(500, text="Internal Server Error")

    with pytest.raises(EnableBankingAPIError) as exc_info:
        await client.list_aspsps("ES")

    assert exc_info.value.status_code == 500
    # Exponential backoff between attempts, none after the last one
    assert _steps(timeline) == ["request", 1.0, "request", 2.0, "request"]


@pytest.mark.asyncio
async def test_server_error_recovers_on_retry(client, timeline):
    timeline.request.side_effect = [
        _mock_response(503, text="Service Unavailable"),
        _mock_response(200, {"aspsps": [{"name": "BBVA", "country": "ES"}]}),
    ]

    assert await client.list_aspsps("ES") == [{"name": "BBVA", "country": "ES"}]
    assert _steps(timeline) == ["request", 1.0, "request"]


@pytest.mark.asyncio
async def test_client_error_no_retry(client):
    resp_404 = _mock_response(404, text="Not found")
    client._http.request = AsyncMock(return_value=resp_404)

    with pytest.raises(EnableBankingAPIError) as exc_info:
        await client.list_aspsps("ES")

    assert exc_info.value.status_code == 404
    assert client._http.request.call_count == 1  # no retry


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 422])
async def test_ended_session_is_told_apart_by_its_code(client, status_code):
    client._http.request = AsyncMock(
        return_value=_mock_response(status_code, {"error": "EXPIRED_SESSION"})
    )
    with pytest.raises(EnableBankingSessionError):
        await client.get_account_balances("uid", psu_ip="203.0.113.7")


@pytest.mark.asyncio
async def test_daily_limit_of_the_bank_is_not_retried(client, timeline):
    timeline.request.return_value = _mock_response(
        429, {"error": "ASPSP_RATE_LIMIT_EXCEEDED"}
    )
    with pytest.raises(EnableBankingRateLimitError):
        await client.get_account_balances("uid", psu_ip="203.0.113.7")
    assert _steps(timeline) == ["request"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [429, 500])
async def test_without_the_user_there_are_no_retries(client, timeline, status_code):
    """Each one would count towards the 4 daily requests that the bank allows."""
    timeline.request.return_value = _mock_response(status_code, text="Error")
    for fetch in (client.get_account_balances, client.get_account_transactions):
        timeline.reset_mock()
        with pytest.raises(EnableBankingError):
            await fetch("uid")
        assert _steps(timeline) == ["request"]


@pytest.mark.parametrize(
    "answer",
    [
        _mock_response(429, headers={"retry-after": "1"}),
        _mock_response(500),
        _mock_response(503),
        httpx.ReadTimeout("PRIVATE"),
        httpx.ConnectError("PRIVATE"),
    ],
)
async def test_a_code_is_exchanged_and_a_session_closed_only_once(
    client, timeline, answer
):
    """The provider may have done it, even if its answer is an error or never comes."""
    timeline.request.side_effect = [answer]
    with pytest.raises(EnableBankingError):
        await client.create_session("code")
    assert _steps(timeline) == ["request"]
    assert timeline.request.call_args.args == ("POST", "/sessions")

    timeline.reset_mock()
    timeline.request.side_effect = [answer]
    with pytest.raises(EnableBankingError):
        await client.delete_session("session")
    assert _steps(timeline) == ["request"]


async def test_a_transport_error_does_not_carry_the_request(client, timeline, caplog):
    session_id = "PRIVATE-SESSION-ID-0001"
    request = httpx.Request("DELETE", f"https://bank.example/sessions/{session_id}")
    timeline.request.side_effect = httpx.ReadTimeout(session_id, request=request)

    with caplog.at_level("DEBUG"), pytest.raises(EnableBankingTransportError) as error:
        await client.delete_session(session_id)

    assert str(error.value) == "ReadTimeout"
    assert error.value.__suppress_context__
    assert session_id not in caplog.text


@pytest.mark.parametrize("body", [{}, {"session_id": None}, {"session_id": ""}])
async def test_an_answer_without_a_session_is_not_a_session(client, timeline, body):
    timeline.request.return_value = _mock_response(200, {"accounts": [], **body})
    with pytest.raises(EnableBankingTransportError):
        await client.create_session("code")


async def test_accounts_that_cannot_be_asked_for_are_left_out(client, timeline):
    timeline.request.return_value = _mock_response(
        200,
        {
            "session_id": "s",
            "accounts": [{"uid": None, "name": "Closed"}, {"uid": "a"}],
            "aspsp": {"name": "BBVA", "country": "ES"},
        },
    )
    session = await client.create_session("code")
    assert [account["uid"] for account in session["accounts"]] == ["a"]


async def test_an_unreadable_answer_is_a_controlled_error(client, timeline):
    answer = _mock_response(200)
    answer.json.side_effect = ValueError("PRIVATE")
    timeline.request.return_value = answer
    with pytest.raises(EnableBankingTransportError) as error:
        await client.list_aspsps("ES")
    assert "PRIVATE" not in str(error.value)


# ── JWT generation ───────────────────────────────────────────────────────────


async def test_jwt_generation(client):
    """Verify the JWT can be generated and has correct headers."""
    import jwt as pyjwt

    token = client._generate_jwt()
    header = pyjwt.get_unverified_header(token)

    assert header["alg"] == "RS256"
    assert header["kid"] == "test-app-id"
    assert header["typ"] == "JWT"
