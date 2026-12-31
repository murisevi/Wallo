"""Enable Banking API client.

All Enable Banking HTTP calls go through this client — never raw httpx elsewhere.
See: https://enablebanking.com/docs/api/reference/
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx
import jwt as pyjwt

from app.banking.exceptions import (
    EnableBankingAPIError,
    EnableBankingAuthError,
    EnableBankingRateLimitError,
    EnableBankingSessionError,
    EnableBankingTransportError,
)
from app.config import settings
from app.core.logging_utils import opaque_ref, safe_error_code, sanitize_path

logger = logging.getLogger(__name__)

BASE_URL = "https://api.enablebanking.com"
MAX_RETRIES = 3
INITIAL_BACKOFF_S = 1.0
# T3.9: Bound provider-requested Retry-After wait to avoid hanging workers.
MAX_RETRY_AFTER_S = 60
DEFAULT_RETRY_AFTER_S = 5

# Longest consent that every bank accepts. Most of them allow 180 days.
DEFAULT_CONSENT = timedelta(days=90)
# The bank counts from its own clock, which may be behind ours.
CLOCK_MARGIN = timedelta(minutes=5)

# https://enablebanking.com/docs/api/reference/#errorcode
_SESSION_ENDED = {
    "EXPIRED_SESSION",
    "CLOSED_SESSION",
    "REVOKED_SESSION",
    "SESSION_DOES_NOT_EXIST",
}
_BANK_LIMIT_REACHED = "ASPSP_RATE_LIMIT_EXCEEDED"


# ---------------------------------------------------------------------------
# Response type aliases
# ---------------------------------------------------------------------------
ASPSP = dict[str, Any]
Balance = dict[str, Any]
Transaction = dict[str, Any]


def _build_psu_headers(
    psu_ip: str | None,
    psu_user_agent: str | None,
) -> dict[str, str]:
    """Build PSU headers for Enable Banking requests triggered by an active user.

    When both headers are present the 4/day background-fetch rate limit is
    bypassed entirely.  Only include real values — never send empty strings.
    """
    headers: dict[str, str] = {}
    if psu_ip:
        headers["Psu-Ip-Address"] = psu_ip
    if psu_user_agent:
        headers["Psu-User-Agent"] = psu_user_agent
    return headers


def _attempts_for(psu_headers: dict[str, str]) -> int:
    """Without the user, every retry would use up one of the 4 daily requests."""
    return MAX_RETRIES if psu_headers else 1


def _parse_amount(raw: dict[str, str]) -> dict[str, Decimal | str]:
    """Convert Enable Banking amount {amount: str, currency: str} → Decimal."""
    return {
        "amount": Decimal(raw["amount"]),
        "currency": raw["currency"],
    }


def _parse_bank_code(raw: Any) -> str | None:
    """Convert {code, sub_code, description} → "code-sub_code". Many banks send none."""
    if isinstance(raw, dict):
        raw = "-".join(
            part
            for part in (raw.get("code"), raw.get("sub_code"))
            if isinstance(part, str) and part
        )
    return raw[:50] if isinstance(raw, str) and raw else None


def _error_code(resp: httpx.Response) -> str | None:
    """Enable Banking recommends deciding on this code, not on the HTTP status."""
    try:
        body = resp.json()
    except ValueError:
        return None
    code = body.get("error") if isinstance(body, dict) else None
    return code if isinstance(code, str) else None


def _parse_retry_after(raw: str | None) -> int:
    """Parse Retry-After safely and bound it within [1, MAX_RETRY_AFTER_S]."""
    if raw is None:
        return DEFAULT_RETRY_AFTER_S
    try:
        value = int(raw.strip())
    except ValueError:
        return DEFAULT_RETRY_AFTER_S
    if value < 1:
        return 1
    return min(value, MAX_RETRY_AFTER_S)


class EnableBankingClient:
    """Async HTTP client for the Enable Banking PSD2 API.

    Usage::

        async with EnableBankingClient() as eb:
            banks = await eb.list_aspsps("ES")
    """

    # ── Lifecycle ─────────────────────────────────────────────────────────

    def __init__(self) -> None:
        self._app_id: str = settings.enable_banking_app_id
        key_path = Path(settings.enable_banking_private_key_path)
        if not key_path.is_absolute():
            key_path = Path(__file__).resolve().parents[2] / key_path
        try:
            self._private_key: str = key_path.read_text()
        except FileNotFoundError as exc:
            raise EnableBankingAuthError(
                "Private key not found. "
                "Download it from the Enable Banking control panel."
            ) from exc

        self._http = httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=httpx.Timeout(30.0, connect=10.0),
        )

    async def __aenter__(self) -> EnableBankingClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    # ── JWT ───────────────────────────────────────────────────────────────

    def _generate_jwt(self) -> str:
        """Create a short-lived RS256 JWT for Enable Banking."""
        now = datetime.now(timezone.utc)
        payload = {
            "iss": "enablebanking.com",
            "aud": "api.enablebanking.com",
            "iat": now,
            "exp": now.timestamp() + 3600,  # 1 hour
        }
        try:
            token: str = pyjwt.encode(
                payload,
                self._private_key,
                algorithm="RS256",
                headers={"kid": self._app_id},
            )
        except Exception as exc:
            raise EnableBankingAuthError(
                f"Failed to sign JWT: {type(exc).__name__}"
            ) from None
        return token

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._generate_jwt()}"}

    # ── Low-level request with retry ──────────────────────────────────────

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        max_attempts: int = MAX_RETRIES,
    ) -> Any:
        """Send a request with JWT auth, retries and error handling.

        Pass ``extra_headers`` to include PSU headers (Psu-Ip-Address,
        Psu-User-Agent) — required to bypass the 4/day background fetch
        rate limit when the request is triggered by an active user.
        """
        last_exc: Exception | None = None
        backoff = INITIAL_BACKOFF_S

        for attempt in range(1, max_attempts + 1):
            safe_path = sanitize_path(path)
            logger.debug(
                "Enable Banking %s %s (attempt %d/%d)",
                method,
                safe_path,
                attempt,
                max_attempts,
            )
            headers = self._auth_headers()
            if extra_headers:
                headers.update(extra_headers)
            try:
                resp = await self._http.request(
                    method,
                    path,
                    headers=headers,
                    params=params,
                    json=json,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "bank_transport_error op=%s path=%s code=%s",
                    method,
                    safe_path,
                    type(exc).__name__,
                )
                raise EnableBankingTransportError(type(exc).__name__) from None

            # ── Success ──────────────────────────────────────────────
            if resp.is_success:
                try:
                    data = resp.json() if resp.content else {}
                except ValueError:
                    raise EnableBankingTransportError("INVALID_BODY") from None
                logger.debug(
                    "Enable Banking %s %s -> %d",
                    method,
                    safe_path,
                    resp.status_code,
                )
                return data

            error_code = _error_code(resp)
            controlled_code = safe_error_code(error_code)

            # ── The bank accepts no more requests for hours ──────────
            if error_code == _BANK_LIMIT_REACHED:
                logger.warning("bank_daily_limit op=%s path=%s", method, safe_path)
                raise EnableBankingRateLimitError

            # ── The consent has ended ────────────────────────────────
            if error_code in _SESSION_ENDED:
                logger.warning(
                    "bank_session_ended op=%s path=%s code=%s",
                    method,
                    safe_path,
                    controlled_code,
                )
                raise EnableBankingSessionError(controlled_code)

            # ── Rate limit ───────────────────────────────────────────
            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("retry-after"))
                logger.warning(
                    "bank_rate_limited op=%s path=%s retry_after=%ds",
                    method,
                    safe_path,
                    retry_after,
                )
                if attempt < max_attempts:
                    await asyncio.sleep(retry_after)
                    last_exc = EnableBankingRateLimitError(retry_after)
                    continue
                raise EnableBankingRateLimitError(retry_after)

            # ── Auth failure ─────────────────────────────────────────
            if resp.status_code in (401, 403):
                logger.error(
                    "bank_auth_error op=%s path=%s status=%d code=%s",
                    method,
                    safe_path,
                    resp.status_code,
                    controlled_code,
                )
                raise EnableBankingAuthError(
                    f"Provider auth failed ({resp.status_code}, {controlled_code})"
                )

            # ── ASPSP / server error -> exponential backoff ──────────
            if resp.status_code >= 500:
                logger.warning(
                    "bank_server_error op=%s path=%s status=%d attempt=%d code=%s",
                    method,
                    safe_path,
                    resp.status_code,
                    attempt,
                    controlled_code,
                )
                if attempt < max_attempts:
                    await asyncio.sleep(backoff)
                    backoff *= 2
                    last_exc = EnableBankingAPIError(resp.status_code, controlled_code)
                    continue
                raise EnableBankingAPIError(resp.status_code, controlled_code)

            # ── Other client error -> non-retryable ──────────────────
            logger.error(
                "bank_client_error op=%s path=%s status=%d code=%s",
                method,
                safe_path,
                resp.status_code,
                controlled_code,
            )
            raise EnableBankingAPIError(resp.status_code, controlled_code)

        # Should not reach here, but just in case:
        raise last_exc or EnableBankingAPIError(  # pragma: no cover
            0, "Max retries exceeded"
        )

    # ── Public API methods ────────────────────────────────────────────────

    async def list_aspsps(
        self,
        country: str | None = None,
        *,
        psu_type: str | None = "personal",
        service: str | None = "AIS",
    ) -> list[ASPSP]:
        """GET /aspsps — list available banks, optionally filtered by country.

        Args:
            country: ISO 3166-1 alpha-2 code (e.g. "ES", "DK"), or None for all
                supported countries.
            psu_type: Filter by PSU type ("personal" or "business"), or None.
            service: Filter by service ("AIS" or "PIS"), or None.

        Returns:
            List of ASPSP dicts with name, country, logo, auth_methods, etc.
        """
        params: dict[str, str] = {}
        if country:
            params["country"] = country.upper()
        if psu_type:
            params["psu_type"] = psu_type
        if service:
            params["service"] = service
        data = await self._request("GET", "/aspsps", params=params or None)
        aspsps: list[ASPSP] = data.get("aspsps", [])
        return aspsps

    async def start_authorization(
        self,
        bank_name: str,
        bank_country: str,
        redirect_url: str,
        valid_for: timedelta = DEFAULT_CONSENT,
        state: str | None = None,
    ) -> dict[str, str]:
        """POST /auth — start PSD2 authorization with a bank.

        ``valid_for`` cannot exceed the bank's ``maximum_consent_validity``.

        Returns:
            {"url": "https://...", "authorization_id": "uuid"}
        """
        valid_until = datetime.now(timezone.utc) + valid_for - CLOCK_MARGIN

        body: dict[str, Any] = {
            "aspsp": {"name": bank_name, "country": bank_country},
            "redirect_url": redirect_url,
            "psu_type": "personal",
            "access": {
                "valid_until": valid_until.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "balances": True,
                "transactions": True,
            },
        }
        if state is not None:
            body["state"] = state

        data = await self._request("POST", "/auth", json=body)
        return {
            "url": data["url"],
            "authorization_id": data["authorization_id"],
        }

    async def create_session(self, code: str) -> dict[str, Any]:
        """POST /sessions — exchange auth code for session + accounts.

        Sent only once, also after a 429 or a 5xx: the code is single-use, and the
        provider may have opened the session even if it answered with an error.

        Returns:
            {
                "session_id": "uuid",
                "accounts": [{"uid", "identification_hash", "iban", ...}],
                "aspsp": {"name", "country"},
                "access": {"valid_until": "..."},
            }
        """
        data = await self._request(
            "POST", "/sessions", json={"code": code}, max_attempts=1
        )
        session_id = data.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            raise EnableBankingTransportError("MISSING_SESSION")

        accounts = []
        for acc in data.get("accounts") or []:
            if not acc.get("uid"):
                continue  # Without it, nothing can be asked about the account
            account_id_obj = acc.get("account_id") or {}
            accounts.append(
                {
                    "uid": acc["uid"],
                    "identification_hash": acc.get("identification_hash"),
                    "iban": account_id_obj.get("iban"),
                    "name": acc.get("name"),
                    "currency": acc.get("currency"),
                    "cash_account_type": acc.get("cash_account_type"),
                    "product": acc.get("product"),
                }
            )

        return {
            "session_id": session_id,
            "accounts": accounts,
            "aspsp": data.get("aspsp"),
            "access": data.get("access"),
        }

    async def delete_session(self, session_id: str) -> None:
        """DELETE /sessions/{session_id} — close an active Enable Banking session.

        Sent only once: the queue of closures decides when to try again.
        """
        await self._request("DELETE", f"/sessions/{session_id}", max_attempts=1)
        logger.info("bank_session_closed ref=%s", opaque_ref(session_id))

    async def get_account_balances(
        self,
        account_uid: str,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> list[dict[str, Decimal | str | None]]:
        """GET /accounts/{uid}/balances — fetch balances for one account.

        Pass ``psu_ip`` and ``psu_user_agent`` when the request is triggered
        by an active user to bypass the 4/day background fetch rate limit.

        Returns:
            List of balance dicts with amount (Decimal), currency, balance_type.
        """
        psu_headers = _build_psu_headers(psu_ip, psu_user_agent)
        data = await self._request(
            "GET",
            f"/accounts/{account_uid}/balances",
            extra_headers=psu_headers or None,
            max_attempts=_attempts_for(psu_headers),
        )

        balances = []
        for bal in data.get("balances", []):
            amount_obj = bal.get("balance_amount") or {}
            balances.append(
                {
                    "balance_type": bal.get("balance_type"),
                    "amount": (
                        Decimal(amount_obj["amount"])
                        if "amount" in amount_obj
                        else None
                    ),
                    "currency": amount_obj.get("currency"),
                    "reference_date": bal.get("reference_date"),
                    "last_change_date_time": bal.get("last_change_date_time"),
                }
            )
        return balances

    async def get_account_transactions(
        self,
        account_uid: str,
        date_from: date | None = None,
        continuation_key: str | None = None,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> dict[str, Any]:
        """GET /accounts/{uid}/transactions — fetch one page of transactions.

        Pass ``psu_ip`` and ``psu_user_agent`` when the request is triggered
        by an active user to bypass the 4/day background fetch rate limit.

        Returns:
            {
                "transactions": [parsed transaction dicts],
                "continuation_key": str | None,
            }
        """
        params: dict[str, str] = {}
        if date_from is not None:
            params["date_from"] = date_from.isoformat()
        if continuation_key is not None:
            params["continuation_key"] = continuation_key

        psu_headers = _build_psu_headers(psu_ip, psu_user_agent)
        data = await self._request(
            "GET",
            f"/accounts/{account_uid}/transactions",
            params=params,
            extra_headers=psu_headers or None,
            max_attempts=_attempts_for(psu_headers),
        )

        if not isinstance(data, dict) or not isinstance(data.get("transactions"), list):
            raise EnableBankingTransportError("INVALID_TRANSACTIONS_PAGE")

        def nested(row: dict[str, Any], key: str) -> dict[str, Any]:
            value = row.get(key)
            return value if isinstance(value, dict) else {}

        transactions = []
        for txn in data["transactions"]:
            if not isinstance(txn, dict):
                # Count the incomplete item without losing the rest of the page.
                txn = {}
            amount_obj = nested(txn, "transaction_amount")
            amount = amount_obj.get("amount")
            try:
                parsed_amount = Decimal(str(amount)) if amount is not None else None
            except InvalidOperation:
                parsed_amount = None
            parsed: dict[str, Any] = {
                "transaction_id": txn.get("transaction_id"),
                "entry_reference": txn.get("entry_reference"),
                "booking_date": txn.get("booking_date"),
                "transaction_date": txn.get("transaction_date"),
                "value_date": txn.get("value_date"),
                "credit_debit_indicator": txn.get("credit_debit_indicator"),
                "status": txn.get("status"),
                "amount": parsed_amount,
                "currency": amount_obj.get("currency"),
                "debtor_name": nested(txn, "debtor").get("name"),
                "creditor_name": nested(txn, "creditor").get("name"),
                "debtor_iban": nested(txn, "debtor_account").get("iban"),
                "creditor_iban": nested(txn, "creditor_account").get("iban"),
                "remittance_information": txn.get("remittance_information"),
                "merchant_category_code": txn.get("merchant_category_code"),
                "bank_transaction_code": _parse_bank_code(
                    txn.get("bank_transaction_code")
                ),
            }
            transactions.append(parsed)

        return {
            "transactions": transactions,
            "continuation_key": data.get("continuation_key"),
        }

    async def get_all_transactions(
        self,
        account_uid: str,
        date_from: date | None = None,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch ALL transactions for an account, handling pagination.

        Some banks return empty transaction lists with a non-null
        continuation_key — we keep fetching until the key is None.

        Pass ``psu_ip`` and ``psu_user_agent`` when the request is triggered
        by an active user to bypass the 4/day background fetch rate limit.
        """
        all_transactions: list[dict[str, Any]] = []
        seen: set[str] = set()
        continuation_key: str | None = None

        while True:
            page = await self.get_account_transactions(
                account_uid,
                date_from=date_from,
                continuation_key=continuation_key,
                psu_ip=psu_ip,
                psu_user_agent=psu_user_agent,
            )
            all_transactions.extend(page["transactions"])
            continuation_key = page["continuation_key"]

            if continuation_key is None:
                break
            if not isinstance(continuation_key, str) or continuation_key in seen:
                raise EnableBankingTransportError("INVALID_CONTINUATION")
            seen.add(continuation_key)

            logger.debug(
                "Fetching next transaction page ref=%s count=%d",
                opaque_ref(account_uid),
                len(all_transactions),
            )

        logger.info(
            "Fetched transactions ref=%s total=%d",
            opaque_ref(account_uid),
            len(all_transactions),
        )
        return all_transactions
