"""T2.2 — Simulated Enable Banking client for completely isolated demo mode.

Never performs network I/O. Provides deterministic synthetic banks, accounts,
balances, transactions, and session closure for local lab/demo testing.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

DEMO_INSTITUTIONS: list[dict[str, Any]] = [
    {
        "name": "Banco Demo Europa",
        "country": "ES",
        "logo": None,
        "auth_methods": [],
        "maximum_consent_validity": 15_552_000,
    },
    {
        "name": "Nordic Demo Bank",
        "country": "DK",
        "logo": None,
        "auth_methods": [],
        "maximum_consent_validity": 15_552_000,
    },
    {
        "name": "Mock ASPSP",
        "country": "XX",
        "logo": None,
        "auth_methods": [],
        "maximum_consent_validity": 7_776_000,
    },
]


# The accounts of each bank, so that they are the same every time it is connected.
# The first two are those of scripts/seed_demo.py.
_ACCOUNT_GROUPS = {
    "Banco Demo 1": 1,
    "Banco Demo 2": 2,
    "Banco Demo Europa": 3,
    "Nordic Demo Bank": 4,
    "Mock ASPSP": 5,
}


class DemoEnableBankingClient:
    """Drop-in offline double of EnableBankingClient for isolated demo mode."""

    def __init__(self) -> None:
        self.closed_sessions: list[str] = []
        # The bank that each code was given for, until it is exchanged.
        self._authorized: dict[str, tuple[str, str]] = {}

    async def close(self) -> None:
        return None

    async def list_aspsps(
        self,
        country: str | None = None,
        *,
        psu_type: str | None = "personal",
        service: str | None = "AIS",
    ) -> list[dict[str, Any]]:
        del psu_type, service
        if not country:
            return list(DEMO_INSTITUTIONS)
        target = country.upper()
        return [
            b for b in DEMO_INSTITUTIONS if str(b["country"]).upper() in (target, "XX")
        ]

    async def start_authorization(
        self,
        bank_name: str,
        bank_country: str,
        redirect_url: str,
        valid_for: timedelta = timedelta(days=90),
        state: str | None = None,
    ) -> dict[str, str]:
        del valid_for
        auth_id = f"demo-auth-{uuid.uuid4().hex[:12]}"
        code = f"demo-code-{uuid.uuid4().hex[:12]}"
        self._authorized[code] = (bank_name, bank_country)
        sep = "&" if "?" in redirect_url else "?"
        state_q = f"&state={state}" if state else ""
        return {
            "url": f"{redirect_url}{sep}code={code}{state_q}",
            "authorization_id": auth_id,
        }

    async def create_session(self, code: str) -> dict[str, Any]:
        # Like the real provider: a session is from the bank that was authorized, its
        # accounts are always the same, and their uids change every time.
        first = DEMO_INSTITUTIONS[0]
        name, country = self._authorized.pop(code, (first["name"], first["country"]))
        digest = int(hashlib.sha256(name.encode()).hexdigest(), 16)
        group = _ACCOUNT_GROUPS.get(name, 100 + digest % 800)
        suffix = uuid.uuid4().hex[:12]
        valid_until = (datetime.now(timezone.utc) + timedelta(days=90)).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z"
        )
        return {
            "session_id": f"demo-sess-{uuid.uuid4().hex[:12]}",
            "accounts": [
                {
                    "uid": f"demo-acc-eur-{suffix}",
                    "identification_hash": f"demo-hash-eur-{group}",
                    "iban": f"ES{group * 100 + 1:022d}",
                    "name": "Cuenta Corriente Demo",
                    "currency": "EUR",
                    "cash_account_type": "CACC",
                    "product": "Demo",
                },
                {
                    "uid": f"demo-acc-dkk-{suffix}",
                    "identification_hash": f"demo-hash-dkk-{group}",
                    "iban": f"DK{group * 100 + 2:016d}",
                    "name": "Cuenta Coronas Demo",
                    "currency": "DKK",
                    "cash_account_type": "CACC",
                    "product": "Demo",
                },
            ],
            "aspsp": {"name": name, "country": country},
            "access": {"valid_until": valid_until},
        }

    async def delete_session(self, session_id: str) -> None:
        self.closed_sessions.append(session_id)

    async def get_account_balances(
        self,
        account_uid: str,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> list[dict[str, Decimal | str | None]]:
        del psu_ip, psu_user_agent
        if "dkk" in account_uid.lower():
            return [
                {
                    "balance_type": "ITAV",
                    "amount": Decimal("18500.00"),
                    "currency": "DKK",
                    "reference_date": date.today().isoformat(),
                    "last_change_date_time": None,
                }
            ]
        return [
            {
                "balance_type": "ITAV",
                "amount": Decimal("4250.80"),
                "currency": "EUR",
                "reference_date": date.today().isoformat(),
                "last_change_date_time": None,
            }
        ]

    async def get_all_transactions(
        self,
        account_uid: str,
        date_from: date | None = None,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> list[dict[str, Any]]:
        del psu_ip, psu_user_agent
        today = date.today()
        currency = "DKK" if "dkk" in account_uid.lower() else "EUR"
        rows = [
            {
                "transaction_id": f"demo-tx-1-{account_uid}",
                # Not from the uid, or renewing the consent would repeat it.
                "entry_reference": f"DEMO-REF-1-{currency}",
                "booking_date": (today - timedelta(days=2)).isoformat(),
                "transaction_date": (today - timedelta(days=2)).isoformat(),
                "value_date": (today - timedelta(days=2)).isoformat(),
                "credit_debit_indicator": "DBIT",
                "status": "BOOK",
                "amount": Decimal("42.50"),
                "currency": currency,
                "debtor_name": None,
                "creditor_name": "SUPERMERCADO DEMO",
                "debtor_iban": None,
                "creditor_iban": None,
                "remittance_information": ["COMPRA SUPERMERCADO DEMO"],
                "merchant_category_code": "5411",
                "bank_transaction_code": "PMNT",
            },
            {
                "transaction_id": f"demo-tx-2-{account_uid}",
                "entry_reference": f"DEMO-REF-2-{currency}",
                "booking_date": (today - timedelta(days=5)).isoformat(),
                "transaction_date": (today - timedelta(days=5)).isoformat(),
                "value_date": (today - timedelta(days=5)).isoformat(),
                "credit_debit_indicator": "CRDT",
                "status": "BOOK",
                "amount": Decimal("2100.00"),
                "currency": currency,
                "debtor_name": "EMPRESA SINTETICA SA",
                "creditor_name": None,
                "debtor_iban": None,
                "creditor_iban": None,
                "remittance_information": ["NOMINA DEMO MENSUAL"],
                "merchant_category_code": None,
                "bank_transaction_code": "PMNT",
            },
        ]
        if date_from is not None:
            since = date_from.isoformat()
            return [r for r in rows if str(r["booking_date"]) >= since]
        return rows
