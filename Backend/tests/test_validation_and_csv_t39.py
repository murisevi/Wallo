"""T3.8 & T3.9 — Validation, CSV formula safety, bank headers & IBAN minimization."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
from httpx import AsyncClient
from starlette.requests import Request

from app.banking.client import (
    DEFAULT_RETRY_AFTER_S,
    MAX_RETRY_AFTER_S,
    EnableBankingClient,
    _parse_retry_after,
)
from app.banking.models import BankAccount, BankConnection
from app.banking.router import get_eb_client, get_psu_headers
from app.banking.sync import Trigger, sync_user
from app.config import settings
from app.core.csv_utils import sanitize_csv_cell
from app.dependencies import get_redis
from app.main import app
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal

TEST_PASS = "Validacion-Segura-2026!"  # noqa: S105


async def _register(
    client: AsyncClient, email: str
) -> tuple[uuid.UUID, dict[str, str]]:
    r = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "name": "Test Owner", "password": TEST_PASS},
    )
    assert r.status_code == 201
    token = r.json()["access_token"]
    uid = uuid.UUID(r.json()["id"])
    return uid, {"Authorization": f"Bearer {token}"}


# ── T3.9 CSV formula neutralization ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected_prefix"),
    [
        ("=SUM(A1:A10)", "'=SUM(A1:A10)"),
        ("+cmd|' /C calc'!A0", "'+cmd|' /C calc'!A0"),
        ("-2+3+cmd|' /C calc'!A0", "'-2+3+cmd|' /C calc'!A0"),
        ("@SUM(1+1)*cmd|' /C calc'!A0", "'@SUM(1+1)*cmd|' /C calc'!A0"),
        ("\t=1+1", "'\t=1+1"),
        ('   =HYPERLINK("http://evil")', '\'   =HYPERLINK("http://evil")'),
        ("\ufeff=1+1", "'\ufeff=1+1"),
        ("normal\n=1+1", "normal =1+1"),
        ("normal\r\n+1+1", "normal +1+1"),
        ('Café, "especial"', 'Café, "especial"'),
        ("—", "—"),
    ],
)
def test_sanitize_csv_cell_protects_all_formula_vectors(
    raw: str, expected_prefix: str
) -> None:
    assert sanitize_csv_cell(raw) == expected_prefix


async def test_reports_export_csv_protects_text_and_keeps_negative_amounts_numeric(
    client: AsyncClient,
) -> None:
    uid, headers = await _register(client, "t39-csv@example.com")
    async with TestSessionLocal() as db:
        conn = BankConnection(
            user_id=uid,
            bank_name="=Banco Evil",
            bank_country="ES",
            status="active",
        )
        db.add(conn)
        await db.flush()
        acc = BankAccount(
            connection_id=conn.id,
            user_id=uid,
            external_uid="csv-acc-1",
            iban="ES9121000418450200051332",
            currency="EUR",
            balance_amount=Decimal("500.00"),
        )
        db.add(acc)
        await db.flush()
        db.add_all(
            [
                Transaction(
                    account_id=acc.id,
                    user_id=uid,
                    amount=Decimal("-45.50"),
                    currency="EUR",
                    date=date(2026, 3, 10),
                    credit_debit_indicator="DBIT",
                    description="=CMD|' /C calc'!A0\n+evil",
                    status="BOOK",
                ),
                Transaction(
                    account_id=acc.id,
                    user_id=uid,
                    amount=Decimal("120.00"),
                    currency="EUR",
                    date=date(2026, 3, 11),
                    credit_debit_indicator="CRDT",
                    description="  \t+1+1 ingreso",
                    status="BOOK",
                ),
                Transaction(
                    account_id=acc.id,
                    user_id=uid,
                    amount=Decimal("-12.34"),
                    currency="EUR",
                    date=date(2026, 3, 12),
                    credit_debit_indicator="DBIT",
                    description="Café; pan y bollos — España",
                    status="BOOK",
                ),
            ]
        )
        await db.commit()

    resp = await client.get(
        "/api/v1/reports/export-csv?period=month&date=2026-03-15", headers=headers
    )
    assert resp.status_code == 200
    assert "no-store" in resp.headers.get("cache-control", "")
    assert (
        resp.headers.get("content-disposition")
        == 'attachment; filename="wallo_movimientos_2026-03.csv"'
    )
    # UTF-8 BOM for Spanish Excel accents
    assert resp.content.startswith(b"\xef\xbb\xbf")
    text = resp.text
    assert text.startswith("\ufeff")

    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=";"))
    assert len(rows) == 4  # header + 3 rows
    assert rows[0][2] == "Categoría"
    # Text columns neutralized
    assert rows[1][1].startswith("'=CMD")
    assert "\n" not in rows[1][1]
    assert rows[2][1].startswith("'  \t+1+1")
    # Text containing semicolon and accents preserved as a single cell
    assert rows[3][1] == "Café; pan y bollos — España"
    # Numeric negative & positive amounts formatted with comma decimal, no apostrophe!
    assert rows[1][4] == "-45,50"
    assert Decimal(rows[1][4].replace(",", ".")) == Decimal("-45.50")
    assert rows[1][6] == "-45,50"
    assert rows[2][4] == "120,00"
    assert rows[3][4] == "-12,34"
    # Full IBAN available on authorized CSV export
    assert rows[1][3] == "ES9121000418450200051332"


# ── T3.9 Input validation (H-21) without 500 or echoed markers ───────────────


async def test_invalid_inputs_return_422_without_500_or_echo(
    client: AsyncClient,
) -> None:
    _, headers = await _register(client, "t39-val@example.com")
    marker = "NO_ECHO_MARKER_8842"

    # Transactions: bad category_id, inverted date range, excessive page, GET search
    cases = [
        ("GET", f"/api/v1/transactions/?category_id={marker}", None),
        (
            "GET",
            "/api/v1/transactions/?date_from=2026-05-10&date_to=2026-05-01",
            None,
        ),
        ("GET", "/api/v1/transactions/?page=100001", None),
        ("GET", "/api/v1/transactions/?page_size=500", None),
        ("POST", "/api/v1/transactions/search", {"search": "x" * 201}),
        (
            "POST",
            "/api/v1/transactions/search",
            {"category_id": marker},
        ),
        # Budgets: out-of-range year, overflowing Decimal
        ("GET", "/api/v1/budgets/?month=1&year=9999", None),
        (
            "POST",
            "/api/v1/budgets/",
            {
                "category_id": str(uuid.uuid4()),
                "amount_limit": "99999999999999999999",
                "month": 1,
                "year": 2026,
            },
        ),
        # Goals: invalid status filter, overflowing amount
        ("GET", f"/api/v1/goals/?status={marker}", None),
        (
            "POST",
            "/api/v1/goals/",
            {"name": "Meta", "target_amount": "99999999999999999999"},
        ),
        # Reports: extreme date that previously caused OverflowError 500
        ("GET", "/api/v1/reports/overview?period=year&date=9999-12-31", None),
        # Recurring charges: huge installment_total
        (
            "PATCH",
            f"/api/v1/recurring-charges/{uuid.uuid4()}/installment",
            {"installment_total": 999999},
        ),
        # Banking institutions: invalid country
        ("GET", f"/api/v1/banking/institutions?country={marker}", None),
    ]

    for method, path, payload in cases:
        if method == "GET":
            r = await client.get(path, headers=headers)
        elif method == "POST":
            r = await client.post(path, json=payload, headers=headers)
        else:
            r = await client.patch(path, json=payload, headers=headers)
        assert r.status_code == 422, f"{method} {path} returned {r.status_code}"
        assert marker not in r.text

    # Special filters 'uncategorized' and 'transfers' work on GET and POST search
    for special in ("uncategorized", "transfers"):
        r_special = await client.get(
            f"/api/v1/transactions/?category_id={special}", headers=headers
        )
        assert r_special.status_code == 200
        r_special_post = await client.post(
            "/api/v1/transactions/search",
            json={"category_id": special},
            headers=headers,
        )
        assert r_special_post.status_code == 200


# ── T3.9 Retry-After cap, trusted proxy origin, and PSU-free auto sync ───────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, DEFAULT_RETRY_AFTER_S),
        ("not-a-number", DEFAULT_RETRY_AFTER_S),
        ("0", 1),
        ("-10", 1),
        ("12", 12),
        ("999999", MAX_RETRY_AFTER_S),
    ],
)
def test_retry_after_is_bounded(raw: str | None, expected: int) -> None:
    assert _parse_retry_after(raw) == expected


def test_psu_headers_ignore_forwarded_for_from_untrusted_peer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "trusted_proxy_ips", "127.0.0.1,::1")

    def make_req(client_host: str, xff: str) -> Request:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/banking/sync",
            "headers": [
                (b"x-forwarded-for", xff.encode()),
                (b"user-agent", b"WalloTest/1.0"),
            ],
            "client": (client_host, 12345),
        }
        return Request(scope)

    untrusted = get_psu_headers(make_req("198.51.100.99", "203.0.113.5"))
    assert untrusted["psu_ip"] == "198.51.100.99"

    trusted = get_psu_headers(make_req("127.0.0.1", "203.0.113.5, 10.0.0.1"))
    assert trusted["psu_ip"] == "203.0.113.5"


async def test_automatic_and_daily_sync_never_send_psu_headers() -> None:
    """Automatic/background syncs must strip PSU headers even if passed."""
    eb = create_autospec(EnableBankingClient, instance=True)
    eb.get_account_balances.return_value = [
        {"balance_type": "ITAV", "amount": Decimal("100.00"), "currency": "EUR"}
    ]
    eb.get_all_transactions.return_value = []

    async with TestSessionLocal() as db:
        from app.auth.models import User

        u = User(
            email="t39-nopsu@example.com",
            name="NoPSU",
            hashed_password="x",  # noqa: S106
        )
        db.add(u)
        await db.flush()
        conn = BankConnection(
            user_id=u.id,
            bank_name="Banco Auto",
            bank_country="ES",
            status="active",
        )
        db.add(conn)
        await db.flush()
        db.add(
            BankAccount(
                connection_id=conn.id,
                user_id=u.id,
                external_uid="nopsu-acc",
                currency="EUR",
            )
        )
        await db.commit()
        uid = u.id

    async with TestSessionLocal() as db:
        await sync_user(
            db,
            eb,
            uid,
            Trigger.DAILY,
            psu_ip="203.0.113.9",
            psu_user_agent="SpoofedUA",
        )

    assert eb.get_account_balances.await_count == 1
    assert eb.get_account_balances.await_args.kwargs["psu_ip"] is None
    assert eb.get_account_balances.await_args.kwargs["psu_user_agent"] is None
    assert eb.get_all_transactions.await_args.kwargs["psu_ip"] is None
    assert eb.get_all_transactions.await_args.kwargs["psu_user_agent"] is None


# ── T3.8 Dashboard & Redis cache IBAN minimization ───────────────────────────


async def test_t38_dashboard_and_cache_minimize_iban_while_accounts_keeps_full(
    client: AsyncClient,
) -> None:
    full_iban = "ES9121000418450200051332"
    uid, headers = await _register(client, "t38-iban@example.com")
    async with TestSessionLocal() as db:
        conn = BankConnection(
            user_id=uid,
            bank_name="Banco IBAN",
            bank_country="ES",
            status="active",
        )
        db.add(conn)
        await db.flush()
        acc = BankAccount(
            connection_id=conn.id,
            user_id=uid,
            external_uid="iban-acc-1",
            iban=full_iban,
            name="Cuenta Principal",
            currency="EUR",
            balance_amount=Decimal("250.00"),
        )
        db.add(acc)
        await db.flush()
        db.add(
            Transaction(
                account_id=acc.id,
                user_id=uid,
                amount=Decimal("-10.00"),
                currency="EUR",
                date=date(2026, 3, 12),
                credit_debit_indicator="DBIT",
                description="Cafe",
                status="BOOK",
            )
        )
        await db.commit()

    cache_store: dict[str, str] = {}

    class _FakeRedis:
        async def get(self, key: str) -> str | None:
            return cache_store.get(key)

        async def setex(self, key: str, ttl: int, val: str) -> None:
            del ttl
            cache_store[key] = val

        async def delete(self, *keys: str) -> int:
            return sum(cache_store.pop(k, None) is not None for k in keys)

    mock_eb = MagicMock()
    mock_eb.list_aspsps = AsyncMock(return_value=[])
    app.dependency_overrides[get_redis] = lambda: _FakeRedis()
    app.dependency_overrides[get_eb_client] = lambda: mock_eb
    try:
        dash = await client.get("/api/v1/dashboard/", headers=headers)
        assert dash.status_code == 200
        assert full_iban not in dash.text
        assert dash.json()["accounts"][0]["iban"] == "**** 1332"
        assert dash.json()["recent_transactions"][0]["account_iban"] == "**** 1332"

        # Verify full IBAN is NOT written to Redis dashboard cache either!
        cached_payload = cache_store.get(f"dashboard:{uid}", "")
        assert cached_payload
        assert full_iban not in cached_payload
        assert "**** 1332" in cached_payload

        # Authorized detail endpoint (/banking/accounts) still returns full IBAN
        accounts = await client.get("/api/v1/banking/accounts", headers=headers)
        assert accounts.status_code == 200
        assert accounts.json()[0]["iban"] == full_iban
    finally:
        app.dependency_overrides.pop(get_redis, None)
        app.dependency_overrides.pop(get_eb_client, None)
