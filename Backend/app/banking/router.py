"""Banking API router — bank connections, accounts, and balance sync."""

from __future__ import annotations

import logging
import uuid
from functools import partial
from typing import Annotated, Any, TypedDict

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from app.banking.client import EnableBankingClient
from app.banking.exceptions import (
    EnableBankingAPIError,
    EnableBankingAuthError,
    EnableBankingError,
)
from app.banking.schemas import (
    ASPSPResponse,
    AutomaticSyncResponse,
    BankAccountResponse,
    BankConnectionResponse,
    BankSessionClosureResponse,
    CallbackRequest,
    ConnectBankRequest,
    ConnectBankResponse,
    ConnectedAccountResponse,
    DisconnectBankRequest,
    DisconnectBankResponse,
)
from app.banking.service import BankingService
from app.banking.sync import Trigger, is_syncing, sync_user
from app.config import settings
from app.core.cache import cached_response, commit_and_invalidate_dashboard
from app.core.logging_utils import opaque_ref
from app.dependencies import CurrentSessionJti, CurrentUser, DbSession, RedisClient

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/banking", tags=["banking"])

INSTITUTIONS_TTL = 3600  # Seconds

# ── Sandbox fallback institutions ─────────────────────────────────────────────
# Returned when Enable Banking credentials are not configured.

_SANDBOX_RAW: list[dict[str, Any]] = [
    {"name": "Mock ASPSP", "country": "XX", "logo": None, "auth_methods": []},
    {"name": "BBVA", "country": "ES", "logo": None, "auth_methods": []},
    {"name": "Banco Santander", "country": "ES", "logo": None, "auth_methods": []},
    {"name": "CaixaBank", "country": "ES", "logo": None, "auth_methods": []},
    {"name": "Danske Bank", "country": "DK", "logo": None, "auth_methods": []},
]

SANDBOX_INSTITUTIONS: list[ASPSPResponse] = [ASPSPResponse(**b) for b in _SANDBOX_RAW]

# ── Supplementary institutions (production banks not active in this sandbox) ──
# Enable Banking supports these in production. We surface them here so the UI
# shows a realistic bank list. The exact names must match Enable Banking's
# catalogue (used verbatim in POST /auth → aspsp.name).

_SUPPLEMENTARY_RAW: list[dict[str, Any]] = [
    {
        "name": "Banco Santander",
        "country": "ES",
        "logo": "https://enablebanking.com/brands/ES/Banco%20Santander/",
        "auth_methods": [],
    },
]

_SUPPLEMENTARY: list[ASPSPResponse] = [ASPSPResponse(**b) for b in _SUPPLEMENTARY_RAW]


# ── Dependencies ──────────────────────────────────────────────────────────────


def get_eb_client_or_none(request: Request) -> EnableBankingClient | None:
    """Return the Enable Banking client or None if not configured.

    Used only by endpoints that can degrade gracefully (e.g. listing
    institutions with a sandbox fallback).
    """
    return getattr(request.app.state, "eb_client", None)


EBClientOrNone = Annotated[EnableBankingClient | None, Depends(get_eb_client_or_none)]


def get_eb_client(request: Request) -> EnableBankingClient:
    """Return the Enable Banking client or raise 503 if not configured.

    Used by endpoints that need real Enable Banking access (connect, callback,
    sync, etc.).
    """
    client: EnableBankingClient | None = getattr(request.app.state, "eb_client", None)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="El servicio bancario no está disponible en este servidor.",
        )
    return client


EBClient = Annotated[EnableBankingClient, Depends(get_eb_client)]


def get_banking_service(db: DbSession, eb_client: EBClientOrNone) -> BankingService:
    """For what Wallo stores: it has to work also without the provider."""
    return BankingService(db=db, eb_client=eb_client)


BankingSvc = Annotated[BankingService, Depends(get_banking_service)]


def get_connected_banking_service(db: DbSession, eb_client: EBClient) -> BankingService:
    """For what cannot be done without asking the provider."""
    return BankingService(db=db, eb_client=eb_client)


ConnectedBankingSvc = Annotated[BankingService, Depends(get_connected_banking_service)]


def _provider_failure(
    exc: EnableBankingError, operation: str, user_id: uuid.UUID, detail: str
) -> HTTPException:
    """Answer for a failure of the provider, without repeating what it said."""
    if isinstance(exc, EnableBankingAPIError):
        code = f"HTTP_{exc.status_code}"
    else:
        code = type(exc).__name__
    logger.error(
        "banking_%s_failed user=%s code=%s", operation, opaque_ref(user_id), code
    )
    if isinstance(exc, EnableBankingAuthError):
        detail = "No se pudo autenticar con el proveedor bancario."
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=detail)


class PsuHeaders(TypedDict):
    psu_ip: str | None
    psu_user_agent: str | None


def get_psu_headers(request: Request) -> PsuHeaders:
    """What tells the bank that the user is asking for the data right now.

    With them, the limit of 4 downloads a day does not apply. Use them only for what
    the user asks for explicitly, which includes reloading the page, or when they have
    just signed in. Never when it is only known that the app was opened. Trust
    X-Forwarded-For ONLY when the direct peer matches ``TRUSTED_PROXY_IPS`` (T2.7,
    T3.9).
    """
    client_host = request.client.host if request.client else None
    forwarded_for = ""
    if settings.is_trusted_proxy(client_host):
        forwarded_for = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return {
        "psu_ip": forwarded_for or client_host or None,
        "psu_user_agent": request.headers.get("User-Agent") or None,
    }


Psu = Annotated[PsuHeaders, Depends(get_psu_headers)]


def _normalize_country_filter(country: str) -> str:
    """Return an uppercase ISO-2 country code or 'ALL', or raise 422."""
    normalized = country.strip().upper()
    if normalized == "ALL":
        return "ALL"
    if len(normalized) == 2 and normalized.isascii() and normalized.isalpha():
        return normalized
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=(
            "El código de país debe ser un código ISO de 2 letras (ej. ES, DK) o ALL."
        ),
    )


def _trim_aspsp(aspsp: object) -> dict[str, Any] | None:
    """Keep only the catalogue fields Wallo uses so 'ALL' stays compact."""
    if not isinstance(aspsp, dict):
        return None
    name = aspsp.get("name")
    country = aspsp.get("country")
    if not isinstance(name, str) or not isinstance(country, str):
        return None
    entry: dict[str, Any] = {
        "name": name,
        "country": country,
        "logo": aspsp.get("logo"),
    }
    if "maximum_consent_validity" in aspsp:
        entry["maximum_consent_validity"] = aspsp["maximum_consent_validity"]
    return entry


async def _get_institutions(
    svc: BankingService, redis: Any | None, country: str | None
) -> list[dict[str, Any]]:
    scope = country.upper() if country else "ALL"

    async def fetch() -> list[dict[str, Any]]:
        raw = await svc.list_aspsps(country)
        trimmed = [entry for item in raw if (entry := _trim_aspsp(item)) is not None]
        if len(trimmed) < len(raw):
            logger.warning(
                "banking_institutions_malformed count=%d", len(raw) - len(trimmed)
            )
        return trimmed

    # The same public list for everyone, and it takes the provider a while.
    return await cached_response(
        redis,
        f"institutions:personal:AIS:{scope}",
        INSTITUTIONS_TTL,
        fetch,
        should_cache=bool,
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("/institutions", response_model=list[ASPSPResponse])
async def list_institutions(
    current_user: CurrentUser,
    svc: BankingSvc,
    eb_client: EBClientOrNone,
    redis: RedisClient,
    country: Annotated[
        str,
        Query(
            description=(
                "ISO 3166-1 alpha-2 country code (e.g. ES, DK) or ALL for all "
                "supported countries"
            )
        ),
    ] = "ES",
) -> list[ASPSPResponse]:
    """List banks available for connection in a country (default: ES) or ALL.

    Requires authentication (T3.9). Falls back to a hardcoded sandbox list when
    Enable Banking credentials are not configured.
    """
    user_id: uuid.UUID = current_user.id
    country_upper = _normalize_country_filter(country)
    country_arg = None if country_upper == "ALL" else country_upper

    # ── Sandbox fallback ──────────────────────────────────────────────────────
    if eb_client is None:
        logger.warning(
            "Enable Banking client not configured — returning sandbox fallback "
            "institutions (country=%s). To use real banks set "
            "ENABLE_BANKING_APP_ID and ENABLE_BANKING_PRIVATE_KEY_PATH in .env.",
            country_upper,
        )
        if country_upper == "ALL":
            return SANDBOX_INSTITUTIONS
        return [
            bank
            for bank in SANDBOX_INSTITUTIONS
            if bank.country.upper() in (country_upper, "XX")
        ]

    # ── Real API path ─────────────────────────────────────────────────────────
    try:
        aspsps = await _get_institutions(svc, redis, country_arg)
    except EnableBankingError as exc:
        raise _provider_failure(
            exc,
            "institutions",
            user_id,
            "No se pudo obtener el catálogo de entidades bancarias.",
        ) from None

    result: list[ASPSPResponse] = []
    for aspsp in aspsps:
        try:
            result.append(ASPSPResponse(**aspsp))
        except ValueError:
            logger.warning("banking_institutions_malformed count=1")

    # Merge supplementary sandbox banks that are not already in the API response
    if settings.enable_banking_environment.lower() == "sandbox":
        api_keys = {(r.name.lower(), r.country.upper()) for r in result}
        for extra in _SUPPLEMENTARY:
            extra_country = extra.country.upper()
            matches_country = country_upper == "ALL" or extra_country == country_upper
            if matches_country and (extra.name.lower(), extra_country) not in api_keys:
                result.append(extra)

    logger.info(
        "Returned %d institutions for country=%s (%d from API, %d supplementary)",
        len(result),
        country_upper,
        len(aspsps),
        len(result) - len(aspsps),
    )
    return result


@router.get("/connections", response_model=list[BankConnectionResponse])
async def list_connections(
    current_user: CurrentUser,
    svc: BankingSvc,
    include_disconnected: Annotated[
        bool,
        Query(description="Add the disconnected banks whose movements are kept"),
    ] = False,
) -> list[BankConnectionResponse]:
    """List the bank connections of the authenticated user.

    By default, those in use and those whose consent has expired.
    """
    # Asked before reading: if the sync ends in between, whoever waits for it asks
    # again. The other way round, they would take the old data for its result.
    syncing = is_syncing(current_user.id)
    connections = await svc.get_connections(
        current_user.id, include_disconnected=include_disconnected
    )
    for connection in connections:
        connection.is_syncing = syncing
    return connections


@router.post("/connect", response_model=ConnectBankResponse)
async def connect_bank(
    body: ConnectBankRequest,
    current_user: CurrentUser,
    session_jti: CurrentSessionJti,
    svc: ConnectedBankingSvc,
    redis: RedisClient,
) -> ConnectBankResponse:
    """Initiate PSD2 bank authorization bound to a single-use expiring state (T3.4).

    Returns a redirect URL and single-use state token — the frontend must store
    the state for verification and redirect the user to ``url``. A renewal needs
    ``source_connection_id``, an active or expired connection of the user.
    """
    # Read now: a rollback inside the service would expire the user.
    user_id: uuid.UUID = current_user.id
    await svc.check_connect_request(
        user_id,
        body.bank_name,
        body.bank_country,
        body.redirect_url,
        operation=body.operation,
        source_connection_id=body.source_connection_id,
    )
    try:
        institutions = await _get_institutions(svc, redis, body.bank_country.upper())
    except EnableBankingError as exc:
        # Only to know how long the consent can last: there is a safe default.
        logger.warning(
            "banking_institutions_consent_fallback code=%s", type(exc).__name__
        )
        institutions = []
    try:
        result = await svc.initiate_connection(
            user_id=user_id,
            bank_name=body.bank_name,
            bank_country=body.bank_country,
            redirect_url=body.redirect_url,
            institutions=institutions,
            session_jti=session_jti,
            operation=body.operation,
            source_connection_id=body.source_connection_id,
        )
    except EnableBankingError as exc:
        raise _provider_failure(
            exc,
            "connect",
            user_id,
            "No se pudo iniciar la autorización con el banco.",
        ) from None
    return ConnectBankResponse(**result)


@router.post("/callback", response_model=list[BankAccountResponse])
async def bank_callback(
    body: CallbackRequest,
    current_user: CurrentUser,
    session_jti: CurrentSessionJti,
    svc: ConnectedBankingSvc,
    db: DbSession,
    redis: RedisClient,
    psu: Psu,
) -> list[BankAccountResponse]:
    """Complete bank connection after OAuth redirect (T3.4).

    Atomically verifies and consumes the single-use ``state`` bound to this
    user and Wallo session before exchanging ``code`` for an Enable Banking
    session.
    """
    # Read now: a rollback inside the service would expire the user.
    user_id: uuid.UUID = current_user.id
    try:
        return await svc.complete_connection(
            user_id=user_id,
            code=body.code,
            state=body.state,
            session_jti=session_jti,
            on_committed=partial(commit_and_invalidate_dashboard, db, redis, user_id),
            **psu,
        )
    except EnableBankingError as exc:
        raise _provider_failure(
            exc,
            "callback",
            user_id,
            "No se pudo completar la autorización con el banco.",
        ) from None


@router.get("/accounts", response_model=list[ConnectedAccountResponse])
async def list_accounts(
    current_user: CurrentUser,
    svc: BankingSvc,
) -> list[ConnectedAccountResponse]:
    """List all connected bank accounts with their bank and latest balances."""
    return await svc.get_user_accounts(current_user.id, current_user.currency)


@router.post("/sync", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def sync_all(
    current_user: CurrentUser,
    eb_client: EBClient,
    db: DbSession,
    redis: RedisClient,
    psu: Psu,
) -> None:
    """Refresh balances and transactions for all connected accounts, now.

    Only for when the user asks for it: it forwards the PSU headers. What went wrong
    with each bank is in GET /connections.
    """
    await sync_user(db, eb_client, current_user.id, Trigger.USER, redis=redis, **psu)


@router.post("/sync/automatic", response_model=AutomaticSyncResponse)
async def sync_automatically(
    current_user: CurrentUser,
    eb_client: EBClient,
    db: DbSession,
    redis: RedisClient,
) -> AutomaticSyncResponse:
    """Refresh what is no longer recent, within the daily limit of the banks.

    For the app to call when it is opened. Answers once the new data is stored.
    """
    if not settings.banking_auto_sync:
        return AutomaticSyncResponse(updated=False)
    updated = await sync_user(
        db, eb_client, current_user.id, Trigger.VISIT, redis=redis
    )
    return AutomaticSyncResponse(updated=updated)


@router.post("/sync/login", response_model=AutomaticSyncResponse)
async def sync_on_login(
    current_user: CurrentUser,
    eb_client: EBClient,
    db: DbSession,
    redis: RedisClient,
    psu: Psu,
) -> AutomaticSyncResponse:
    """Refresh everything because the user has just signed in.

    It forwards the PSU headers, so it does not spend the daily limit of the banks. A
    short cooldown keeps several logins in a row from repeating it.
    """
    if not settings.banking_auto_sync:
        return AutomaticSyncResponse(updated=False)
    updated = await sync_user(
        db, eb_client, current_user.id, Trigger.LOGIN, redis=redis, **psu
    )
    return AutomaticSyncResponse(updated=updated)


@router.post("/sync/reload", response_model=AutomaticSyncResponse)
async def sync_on_reload(
    current_user: CurrentUser,
    eb_client: EBClient,
    db: DbSession,
    redis: RedisClient,
    psu: Psu,
) -> AutomaticSyncResponse:
    """Refresh what is more than some minutes old because the user reloaded the page.

    Only for when the app is sure of it: it forwards the PSU headers, so it does not
    spend the daily limit of the banks. In doubt, use ``/sync/automatic``.
    """
    if not settings.banking_auto_sync:
        return AutomaticSyncResponse(updated=False)
    updated = await sync_user(
        db, eb_client, current_user.id, Trigger.RELOAD, redis=redis, **psu
    )
    return AutomaticSyncResponse(updated=updated)


@router.get("/connections/closures", response_model=list[BankSessionClosureResponse])
async def list_session_closures(
    current_user: CurrentUser,
    svc: BankingSvc,
) -> list[BankSessionClosureResponse]:
    """List external provider session closure statuses (non-blocking, T3.5)."""
    return await svc.list_session_closures(current_user.id)


@router.post(
    "/connections/{connection_id}/disconnect",
    response_model=DisconnectBankResponse,
)
async def disconnect_bank_detailed(
    connection_id: uuid.UUID,
    body: DisconnectBankRequest,
    current_user: CurrentUser,
    svc: BankingSvc,
    db: DbSession,
    redis: RedisClient,
) -> DisconnectBankResponse:
    """Disconnect a bank locally, request external session closure, keep history.

    Separates local disconnection, external provider session closure, and
    preserved transaction history (T3.5). The disconnection is stored first, and works
    even if the provider does not. Destructive history deletion is refused with 409
    while T3.3 cascade dependencies remain deferred.
    """
    user_id: uuid.UUID = current_user.id
    return await svc.disconnect_bank(
        user_id=user_id,
        connection_id=connection_id,
        delete_history=body.delete_history,
        on_committed=partial(commit_and_invalidate_dashboard, db, redis, user_id),
    )


@router.delete(
    "/connections/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def disconnect_bank(
    connection_id: uuid.UUID,
    current_user: CurrentUser,
    svc: BankingSvc,
    db: DbSession,
    redis: RedisClient,
    delete_history: bool = Query(default=False),
) -> None:
    """Disconnect a bank locally and request external provider session closure.

    Historical transactions are preserved and excluded from active views, syncs,
    and recurring charge detection. Permanent history deletion (``delete_history``)
    is refused with 409 while T3.3 cascade dependencies remain deferred.
    """
    user_id: uuid.UUID = current_user.id
    await svc.disconnect_bank(
        user_id=user_id,
        connection_id=connection_id,
        delete_history=delete_history,
        on_committed=partial(commit_and_invalidate_dashboard, db, redis, user_id),
    )


@router.get("/connections/{connection_id}/export-csv")
async def export_connection_history_csv(
    connection_id: uuid.UUID,
    current_user: CurrentUser,
    svc: BankingSvc,
) -> StreamingResponse:
    """Download the preserved transaction history of a bank connection as CSV."""
    filename, buffer = await svc.export_connection_csv(current_user.id, connection_id)
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )
