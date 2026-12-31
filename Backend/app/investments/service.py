"""Connects, updates and disconnects the user's broker."""

import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.crypto import (
    EncryptionNotConfiguredError,
    SecretDecryptionError,
    decrypt_secret,
    encrypt_secret,
)
from app.investments.demo import DemoFlexClient
from app.investments.exceptions import (
    FlexCredentialsError,
    FlexNoDataError,
    FlexTemporaryError,
)
from app.investments.flex_client import FlexClient
from app.investments.models import BrokerConnection
from app.investments.schemas import (
    InvestmentConnectionCreate,
    InvestmentConnectionResponse,
    InvestmentConnectionUpdate,
)
from app.investments.sync import (
    RequestedStatement,
    claim_expired,
    claim_sync,
    latest_window,
    needs_sync,
)

BROKER = "ibkr"

FlexSource = FlexClient | DemoFlexClient


def _now() -> datetime:
    return datetime.now(timezone.utc)


def build_flex_client() -> FlexSource:
    return DemoFlexClient() if _is_demo() else FlexClient()


def _is_demo() -> bool:
    return settings.ibkr_flex_environment == "sandbox"


def _to_response(conn: BrokerConnection) -> InvestmentConnectionResponse:
    return InvestmentConnectionResponse(
        id=conn.id,
        broker=conn.broker,
        query_id=conn.query_id,
        status=conn.status,
        sync_status=conn.sync_status,
        last_synced_at=conn.last_synced_at,
        last_report_date=conn.last_report_date,
        history_from=conn.history_from,
        history_complete=conn.history_complete,
        last_error_code=conn.last_error_code,
        last_error_message=conn.last_error_message,
        token_expires_at=conn.token_expires_at,
        empty_sections=conn.empty_sections,
        needs_sync=needs_sync(conn, _now()),
        is_demo=_is_demo(),
    )


async def _find(db: AsyncSession, user_id: uuid.UUID) -> BrokerConnection | None:
    conn: BrokerConnection | None = await db.scalar(
        select(BrokerConnection).where(
            BrokerConnection.user_id == user_id, BrokerConnection.broker == BROKER
        )
    )
    return conn


async def _find_or_404(db: AsyncSession, user_id: uuid.UUID) -> BrokerConnection:
    conn = await _find(db, user_id)
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No tienes ninguna cuenta de inversión conectada.",
        )
    return conn


def _already_connected() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Ya tienes conectada una cuenta de Interactive Brokers.",
    )


def _encrypt(token: str) -> str:
    try:
        return encrypt_secret(token)
    except EncryptionNotConfiguredError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Las inversiones no están disponibles en este servidor.",
        ) from None


async def _check_credentials(
    client: FlexSource, token: str, query_id: str
) -> RequestedStatement | None:
    """Reject what IBKR rejects. If IBKR is down, the sync will find out later.

    The only way to check them is to ask for a statement. It is the one the first sync
    needs, so it is returned for that.
    """
    start, end = latest_window(_now().date())
    try:
        reference = await client.request_statement(
            token, query_id, start, end, attempts=1
        )
    except FlexCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.user_message
        ) from None
    except (FlexTemporaryError, FlexNoDataError):
        return None
    return RequestedStatement(start, end, reference)


async def _lock_sync_state(
    db: AsyncSession, connection_id: uuid.UUID
) -> BrokerConnection | None:
    """Recheck under the lock: a manual retry may have renewed the claim."""
    conn = await db.get(
        BrokerConnection, connection_id, populate_existing=True, with_for_update=True
    )
    if conn and conn.status == "error" and claim_expired(conn, _now()):
        # A manual retry was interrupted. Stop polling but keep the rejection:
        # only the user may ask IBKR to try these credentials again.
        conn.sync_status = "idle"
        conn.sync_claim_id = None
        await db.flush()
    return conn


async def get_connection(
    db: AsyncSession, user_id: uuid.UUID
) -> InvestmentConnectionResponse | None:
    conn = await _find(db, user_id)
    if conn and conn.status == "error" and claim_expired(conn, _now()):
        conn = await _lock_sync_state(db, conn.id)
    return _to_response(conn) if conn else None


async def connect(
    db: AsyncSession,
    client: FlexSource,
    user_id: uuid.UUID,
    data: InvestmentConnectionCreate,
) -> tuple[InvestmentConnectionResponse, uuid.UUID, RequestedStatement | None]:
    """Save the connection with its first sync claimed. Commits.

    Also returns the statement already requested, for that sync.
    """
    if await _find(db, user_id) is not None:
        raise _already_connected()
    token_encrypted = _encrypt(data.token)
    requested = await _check_credentials(client, data.token, data.query_id)

    claim_id = uuid.uuid4()
    conn = BrokerConnection(
        id=uuid.uuid4(),
        user_id=user_id,
        broker=BROKER,
        token_encrypted=token_encrypted,
        query_id=data.query_id,
        token_expires_at=data.token_expires_at,
        sync_status="running",
        sync_claim_id=claim_id,
        sync_started_at=_now(),
    )
    db.add(conn)
    try:
        await db.commit()
    except IntegrityError:
        # Another request connected the account while IBKR was answering this one.
        await db.rollback()
        raise _already_connected() from None
    return _to_response(conn), claim_id, requested


async def update_connection(
    db: AsyncSession,
    client: FlexSource,
    user_id: uuid.UUID,
    data: InvestmentConnectionUpdate,
) -> InvestmentConnectionResponse:
    conn = await _find_or_404(db, user_id)
    if data.token or data.query_id:
        original = (conn.token_encrypted, conn.query_id)
        token = data.token or _stored_token(conn)
        query_id = data.query_id or conn.query_id
        token_encrypted = _encrypt(token)
        # Do not keep a transaction open while IBKR checks the credentials.
        await db.commit()
        await _check_credentials(client, token, query_id)
        current = await db.get(
            BrokerConnection, conn.id, populate_existing=True, with_for_update=True
        )
        if current is None or (current.token_encrypted, current.query_id) != original:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="La conexión ha cambiado. Recarga la página y reinténtalo.",
            )
        conn = current
        # Revoke any in-flight worker under the same lock as its window writes.
        conn.sync_claim_id = None
        conn.sync_status = "idle"
        conn.sync_started_at = None
        conn.token_encrypted = token_encrypted
        if query_id != conn.query_id:
            # Another query may bring what the stored history lacks.
            conn.query_id = query_id
            conn.history_from = None
            conn.history_complete = False
        conn.status = "active"
        conn.last_error_code = conn.last_error_message = None
    # A new token does not keep the expiry of the previous one.
    if data.token or data.token_expires_at:
        conn.token_expires_at = data.token_expires_at
    await db.flush()
    return _to_response(conn)


def _stored_token(conn: BrokerConnection) -> str:
    try:
        return decrypt_secret(conn.token_encrypted)
    except (SecretDecryptionError, EncryptionNotConfiguredError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No podemos leer el token que guardaste. Vuelve a introducirlo.",
        ) from None


async def start_sync(
    db: AsyncSession, user_id: uuid.UUID
) -> tuple[InvestmentConnectionResponse, uuid.UUID]:
    """Claim the connection for a sync. Commits."""
    conn = await _find_or_404(db, user_id)
    claim_id = await claim_sync(db, conn.id, _now())
    if claim_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya se están actualizando tus inversiones.",
        )
    await db.refresh(conn)
    await db.commit()
    return _to_response(conn), claim_id


async def start_automatic_sync(
    db: AsyncSession, user_id: uuid.UUID
) -> tuple[InvestmentConnectionResponse | None, uuid.UUID | None]:
    """Claim the connection for a sync, only if it is time to. Commits if it does.

    Without a broker, or with nothing to do, it is not an error: there is no claim.
    """
    conn = await _find(db, user_id)
    if conn is None:
        return None, None
    now = _now()
    if not needs_sync(conn, now) and not claim_expired(conn, now):
        return _to_response(conn), None
    # Another sync may have ended since then, and asking again after IBKR has rejected
    # the credentials makes it block the user. So decide and claim under one lock.
    locked = await _lock_sync_state(db, conn.id)
    if locked is None:
        return None, None
    now = _now()
    claim_id = await claim_sync(db, conn.id, now) if needs_sync(locked, now) else None
    if claim_id is None:
        return _to_response(locked), None
    await db.refresh(conn)
    await db.commit()
    return _to_response(conn), claim_id


async def disconnect(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Delete the token and, in cascade, every investment row of the user."""
    await db.delete(await _find_or_404(db, user_id))
    await db.flush()
