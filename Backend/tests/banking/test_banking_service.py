"""Integration tests for the banking router + service.

The Enable Banking client is replaced with a mock so no real HTTP calls or
.pem keys are needed.  The full FastAPI stack (DB, auth, router) is exercised.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import MagicMock, create_autospec

import pytest
from httpx import AsyncClient

from app.banking.client import EnableBankingClient
from app.banking.router import get_eb_client, get_eb_client_or_none
from app.main import app

# ---------------------------------------------------------------------------
# Sandbox-like mock data
# ---------------------------------------------------------------------------

MOCK_ASPSPS = [
    {"name": "Mock Bank", "country": "ES", "logo": None, "auth_methods": []},
    {"name": "BBVA", "country": "ES", "logo": None, "auth_methods": []},
]

MOCK_AUTH_RESPONSE = {
    "url": "https://connect.enablebanking.com/mock?session=abc",
    "authorization_id": "auth-id-111",
}

MOCK_SESSION_RESPONSE = {
    "session_id": "session-999",
    "accounts": [
        {
            "uid": "acc-uid-001",
            "iban": "ES9121000418450200051332",
            "name": "Cuenta Corriente",
            "currency": "EUR",
            "cash_account_type": "CACC",
        }
    ],
    "aspsp": {"name": "Mock Bank", "country": "ES"},
    "access": {"valid_until": "2099-07-01T00:00:00.000Z"},
}

MOCK_BALANCES = [
    {
        "balance_type": "CLBD",
        "amount": Decimal("900.00"),
        "currency": "EUR",
        "reference_date": None,
    },
    {
        "balance_type": "ITAV",
        "amount": Decimal("1000.00"),
        "currency": "EUR",
        "reference_date": None,
    },
]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def make_mock_eb_client() -> MagicMock:
    """Return a mock client with the real signatures and sandbox-like data.

    The service swallows sync errors, so a method missing here would go unnoticed.
    """
    mock = create_autospec(EnableBankingClient, instance=True)
    mock.list_aspsps.return_value = MOCK_ASPSPS
    mock.start_authorization.return_value = MOCK_AUTH_RESPONSE
    mock.create_session.return_value = MOCK_SESSION_RESPONSE
    mock.get_account_balances.return_value = MOCK_BALANCES
    mock.get_all_transactions.return_value = []
    return mock


@pytest.fixture(autouse=True)
def override_eb_client():
    """Replace the real EnableBankingClient with a mock for every test.

    Both get_eb_client (required, raises 503 when None) and
    get_eb_client_or_none (optional, used by list_institutions) are overridden
    so that all banking endpoints receive the same mock.
    """
    mock_client = make_mock_eb_client()
    app.dependency_overrides[get_eb_client] = lambda: mock_client
    app.dependency_overrides[get_eb_client_or_none] = lambda: mock_client
    yield mock_client
    app.dependency_overrides.pop(get_eb_client, None)
    app.dependency_overrides.pop(get_eb_client_or_none, None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

USER_PAYLOAD = {
    "email": "banking_user@example.com",
    "name": "Banking User",
    "password": "BankPass1!",
}


async def register_and_login(client: AsyncClient) -> str:
    """Register a user and return a Bearer token."""
    await client.post("/api/v1/auth/register", json=USER_PAYLOAD)
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": USER_PAYLOAD["email"], "password": USER_PAYLOAD["password"]},
    )
    return resp.json()["access_token"]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Tests — GET /banking/institutions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_institutions_requires_auth(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/banking/institutions")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_list_institutions_default_country(
    client: AsyncClient,
    override_eb_client: MagicMock,
) -> None:
    token = await register_and_login(client)
    resp = await client.get("/api/v1/banking/institutions", headers=auth(token))
    assert resp.status_code == 200
    data = resp.json()
    # Banks from the API first, then the supplementary Spanish bank it lacks
    assert [bank["name"] for bank in data] == ["Mock Bank", "BBVA", "Banco Santander"]
    # Verify the client was called with uppercase country code
    override_eb_client.list_aspsps.assert_called_once_with("ES")


@pytest.mark.asyncio
async def test_list_institutions_custom_country(
    client: AsyncClient,
    override_eb_client: MagicMock,
) -> None:
    token = await register_and_login(client)
    override_eb_client.list_aspsps.return_value = [
        {"name": "Danske Bank", "country": "DK", "logo": None}
    ]
    resp = await client.get(
        "/api/v1/banking/institutions?country=dk", headers=auth(token)
    )
    assert resp.status_code == 200
    # The supplementary bank is Spanish, so it must not appear here
    assert [(b["name"], b["country"]) for b in resp.json()] == [("Danske Bank", "DK")]
    override_eb_client.list_aspsps.assert_called_once_with("DK")


@pytest.mark.asyncio
async def test_list_institutions_all_countries(
    client: AsyncClient,
    override_eb_client: MagicMock,
) -> None:
    token = await register_and_login(client)
    override_eb_client.list_aspsps.return_value = [
        {
            "name": "Banco Santander",
            "country": "PT",
            "logo": None,
            "auth_methods": [{"name": "redirect"}],
        },
        {
            "name": "Danske Bank",
            "country": "DK",
            "logo": "https://logo.dk",
            "maximum_consent_validity": 15552000,
        },
    ]
    resp = await client.get(
        "/api/v1/banking/institutions?country=all", headers=auth(token)
    )
    assert resp.status_code == 200
    data = resp.json()
    # Banco Santander (PT) must not suppress the Spanish sandbox supplement
    assert [(b["name"], b["country"]) for b in data] == [
        ("Banco Santander", "PT"),
        ("Danske Bank", "DK"),
        ("Banco Santander", "ES"),
    ]
    # Heavy auth_methods payloads are stripped when caching/returning ALL
    assert data[0]["auth_methods"] == []
    override_eb_client.list_aspsps.assert_called_once_with(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_country", ["ESP", "1", "D1", ""])
async def test_list_institutions_rejects_invalid_country(
    client: AsyncClient,
    bad_country: str,
) -> None:
    token = await register_and_login(client)
    resp = await client.get(
        f"/api/v1/banking/institutions?country={bad_country}", headers=auth(token)
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_list_institutions_does_not_repeat_supplementary_bank(
    client: AsyncClient,
    override_eb_client: MagicMock,
) -> None:
    token = await register_and_login(client)
    override_eb_client.list_aspsps.return_value = [
        {"name": "BANCO SANTANDER", "country": "ES"}
    ]
    resp = await client.get(
        "/api/v1/banking/institutions?country=es", headers=auth(token)
    )
    assert [bank["name"] for bank in resp.json()] == ["BANCO SANTANDER"]


@pytest.mark.asyncio
async def test_list_institutions_sandbox_fallback(client: AsyncClient) -> None:
    """When Enable Banking credentials are missing, return sandbox fallback banks.

    This covers the real-world scenario where ENABLE_BANKING_PRIVATE_KEY_PATH
    points to a non-existent file and the client never initialises.
    """
    token = await register_and_login(client)
    headers = auth(token)
    # Temporarily override the optional dependency to simulate a missing client
    app.dependency_overrides[get_eb_client_or_none] = lambda: None
    try:
        resp = await client.get("/api/v1/banking/institutions", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) >= 2  # at least BBVA + Mock ASPSP
        names = [b["name"] for b in data]
        assert "BBVA" in names
        assert "Mock ASPSP" in names
        assert "Danske Bank" not in names  # DK bank excluded from ES query
        # All entries must have at minimum name and country
        for bank in data:
            assert "name" in bank
            assert "country" in bank

        resp_dk = await client.get(
            "/api/v1/banking/institutions?country=DK", headers=headers
        )
        assert resp_dk.status_code == 200
        dk_names = [b["name"] for b in resp_dk.json()]
        assert "Danske Bank" in dk_names
        assert "Mock ASPSP" in dk_names
        assert "BBVA" not in dk_names

        resp_all = await client.get(
            "/api/v1/banking/institutions?country=ALL", headers=headers
        )
        assert resp_all.status_code == 200
        all_names = [b["name"] for b in resp_all.json()]
        assert {"BBVA", "Danske Bank", "Mock ASPSP"} <= set(all_names)
    finally:
        # Restore the mock client set by the autouse fixture
        mock_client = make_mock_eb_client()
        app.dependency_overrides[get_eb_client_or_none] = lambda: mock_client


# ---------------------------------------------------------------------------
# Tests — POST /banking/connect
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connect_bank_initiates_authorization(
    client: AsyncClient, override_eb_client
) -> None:
    token = await register_and_login(client)
    resp = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Mock Bank", "bank_country": "ES"},
        headers=auth(token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["url"] == MOCK_AUTH_RESPONSE["url"]
    assert data["authorization_id"] == MOCK_AUTH_RESPONSE["authorization_id"]
    override_eb_client.start_authorization.assert_called_once()


@pytest.mark.asyncio
async def test_connect_bank_requires_auth(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Mock Bank", "bank_country": "ES"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_connect_bank_rejects_invalid_country(client: AsyncClient) -> None:
    token = await register_and_login(client)
    resp = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Danske Bank", "bank_country": "Denmark"},
        headers=auth(token),
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Tests — POST /banking/callback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_callback_completes_connection(
    client: AsyncClient, override_eb_client
) -> None:
    token = await register_and_login(client)
    headers = auth(token)

    # First initiate a connection so a pending record + state exist
    init = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Mock Bank", "bank_country": "ES"},
        headers=headers,
    )
    state = init.json()["state"]

    # Then complete with the OAuth code and state
    resp = await client.post(
        "/api/v1/banking/callback",
        json={"code": "oauth-code-xyz", "state": state},
        headers={
            **headers,
            "X-Forwarded-For": "203.0.113.7",
            "User-Agent": "test-browser",
        },
    )
    assert resp.status_code == 200
    accounts = resp.json()
    assert isinstance(accounts, list)
    assert len(accounts) == 1

    acc = accounts[0]
    assert acc["iban"] == "ES9121000418450200051332"
    assert acc["currency"] == "EUR"
    # ITAV (1000) should win over CLBD (900)
    assert acc["balance_amount"] == "1000.00"
    assert acc["balance_type"] == "ITAV"

    override_eb_client.create_session.assert_called_once_with("oauth-code-xyz")
    # The user has just come back from the bank: this does not spend the daily limit
    override_eb_client.get_account_balances.assert_called_once_with(
        "acc-uid-001", psu_ip="203.0.113.7", psu_user_agent="test-browser"
    )
    override_eb_client.get_all_transactions.assert_awaited_once()
    assert override_eb_client.get_all_transactions.call_args.args == ("acc-uid-001",)


@pytest.mark.asyncio
async def test_callback_requires_auth(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/banking/callback", json={"code": "x"})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_callback_zero_accounts_leaves_no_active_connection(
    client: AsyncClient, override_eb_client: MagicMock
) -> None:
    override_eb_client.create_session.return_value = {
        "session_id": "session-empty",
        "accounts": [],
        "aspsp": {"name": "Danske Bank", "country": "DK"},
        "access": {},
    }
    token = await register_and_login(client)
    headers = auth(token)

    init = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Danske Bank", "bank_country": "DK"},
        headers=headers,
    )
    resp = await client.post(
        "/api/v1/banking/callback",
        json={"code": "code-empty", "state": init.json()["state"]},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json() == []

    conns = await client.get("/api/v1/banking/connections", headers=headers)
    assert conns.status_code == 200
    assert conns.json() == []


# ---------------------------------------------------------------------------
# Tests — GET /banking/accounts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_accounts_empty_initially(client: AsyncClient) -> None:
    token = await register_and_login(client)
    resp = await client.get("/api/v1/banking/accounts", headers=auth(token))
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_accounts_after_connection(
    client: AsyncClient, override_eb_client
) -> None:
    token = await register_and_login(client)
    headers = auth(token)

    init = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Mock Bank", "bank_country": "ES"},
        headers=headers,
    )
    await client.post(
        "/api/v1/banking/callback",
        json={"code": "code-abc", "state": init.json()["state"]},
        headers=headers,
    )

    resp = await client.get("/api/v1/banking/accounts", headers=headers)
    assert resp.status_code == 200
    accounts = resp.json()
    assert len(accounts) == 1
    assert accounts[0]["iban"] == "ES9121000418450200051332"
    assert accounts[0]["bank_name"] == "Mock Bank"
    assert accounts[0]["converted_balance"] == accounts[0]["balance_amount"]


# ---------------------------------------------------------------------------
# Tests — POST /banking/sync
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_balances_no_accounts(client: AsyncClient) -> None:
    token = await register_and_login(client)
    resp = await client.post("/api/v1/banking/sync", headers=auth(token))
    assert resp.status_code == 204


@pytest.mark.asyncio
async def test_sync_balances_updates_accounts(
    client: AsyncClient, override_eb_client
) -> None:
    token = await register_and_login(client)
    headers = auth(token)

    # Connect bank
    init = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Mock Bank", "bank_country": "ES"},
        headers=headers,
    )
    await client.post(
        "/api/v1/banking/callback",
        json={"code": "code-sync", "state": init.json()["state"]},
        headers=headers,
    )

    # Update the mock to return a new balance
    override_eb_client.get_account_balances.reset_mock()
    override_eb_client.get_all_transactions.reset_mock()
    override_eb_client.get_account_balances.return_value = [
        {
            "balance_type": "ITAV",
            "amount": Decimal("2500.00"),
            "currency": "EUR",
            "reference_date": None,
        }
    ]

    resp = await client.post(
        "/api/v1/banking/sync",
        headers={
            **headers,
            "X-Forwarded-For": "203.0.113.7, 10.0.0.1",
            "User-Agent": "test-browser",
        },
    )
    assert resp.status_code == 204

    # A user-triggered sync forwards the PSU headers in both fetches; without
    # them Enable Banking applies its limit of 4 fetches per day
    for fetch in (
        override_eb_client.get_account_balances,
        override_eb_client.get_all_transactions,
    ):
        fetch.assert_awaited_once()
        assert fetch.await_args.args == ("acc-uid-001",)
        assert fetch.await_args.kwargs["psu_ip"] == "203.0.113.7"
        assert fetch.await_args.kwargs["psu_user_agent"] == "test-browser"

    # Verify updated balance is reflected
    resp = await client.get("/api/v1/banking/accounts", headers=headers)
    assert resp.json()[0]["balance_amount"] == "2500.00"


# ---------------------------------------------------------------------------
# Tests — DELETE /banking/connections/{id}
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disconnect_bank(client: AsyncClient, override_eb_client) -> None:
    token = await register_and_login(client)
    headers = auth(token)

    init = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Mock Bank", "bank_country": "ES"},
        headers=headers,
    )
    connect_resp = await client.post(
        "/api/v1/banking/callback",
        json={"code": "code-del", "state": init.json()["state"]},
        headers=headers,
    )
    assert connect_resp.status_code == 200

    # Accounts exist
    resp = await client.get("/api/v1/banking/accounts", headers=headers)
    assert len(resp.json()) == 1

    # An unknown id is rejected and leaves the connection alone
    resp = await client.delete(
        f"/api/v1/banking/connections/{uuid.uuid4()}",
        headers=headers,
    )
    assert resp.status_code == 404

    # Same flow as the settings page: list the connections, delete by id
    resp = await client.get("/api/v1/banking/connections", headers=headers)
    (connection,) = resp.json()
    assert connection["status"] == "active"
    assert connection["accounts_count"] == 1
    resp = await client.delete(
        f"/api/v1/banking/connections/{connection['id']}",
        headers=headers,
    )
    assert resp.status_code == 204

    for path in ("connections", "accounts"):
        resp = await client.get(f"/api/v1/banking/{path}", headers=headers)
        assert resp.json() == []


@pytest.mark.asyncio
async def test_disconnect_bank_requires_auth(client: AsyncClient) -> None:
    resp = await client.delete(f"/api/v1/banking/connections/{uuid.uuid4()}")
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Tests — balance priority
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_balance_priority_xpcd_over_clbd(
    client: AsyncClient, override_eb_client
) -> None:
    """XPCD should win when ITAV is absent."""
    override_eb_client.get_account_balances.return_value = [
        {"balance_type": "CLBD", "amount": Decimal("400.00"), "currency": "EUR"},
        {"balance_type": "XPCD", "amount": Decimal("420.00"), "currency": "EUR"},
    ]
    token = await register_and_login(client)
    headers = auth(token)
    init = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Mock Bank", "bank_country": "ES"},
        headers=headers,
    )
    resp = await client.post(
        "/api/v1/banking/callback",
        json={"code": "code-xpcd", "state": init.json()["state"]},
        headers=headers,
    )
    assert resp.json()[0]["balance_type"] == "XPCD"


@pytest.mark.asyncio
async def test_balance_fetch_failure_does_not_abort_connection(
    client: AsyncClient, override_eb_client
) -> None:
    """If balance fetch fails, the account is still created (balance = null)."""
    from app.banking.exceptions import EnableBankingAPIError

    override_eb_client.get_account_balances.side_effect = EnableBankingAPIError(
        503, "Service Unavailable"
    )
    token = await register_and_login(client)
    headers = auth(token)
    init = await client.post(
        "/api/v1/banking/connect",
        json={"bank_name": "Mock Bank", "bank_country": "ES"},
        headers=headers,
    )
    resp = await client.post(
        "/api/v1/banking/callback",
        json={"code": "code-fail", "state": init.json()["state"]},
        headers=headers,
    )
    assert resp.status_code == 200
    accounts = resp.json()
    assert len(accounts) == 1
    assert accounts[0]["balance_amount"] is None
