"""HTTP client for the IBKR Flex Web Service. All calls to IBKR go through it.

IBKR only accepts the token in the URL, so nothing here may log or re-raise
anything that contains a URL.
"""

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from hashlib import blake2b
from io import BytesIO
from xml.etree import ElementTree

import httpx

from app.investments.exceptions import (
    FlexTemporaryError,
    error_for_code,
    temporary_error,
)

logger = logging.getLogger(__name__)

# At INFO, httpx logs the full URL, which includes the user's token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

BASE_URL = "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService"
API_VERSION = "3"
# IBKR allows 10 requests per minute and token.
MIN_REQUEST_INTERVAL_S = 6.5
# Backpressure for bursts of distinct tokens, including rejected credentials.
MAX_RATE_LIMITS = 1024
# Longest wait for IBKR to generate a statement.
MAX_WAIT_S = 180.0


@dataclass(slots=True)
class _RateLimit:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0
    ready_at: float = 0.0


class FlexClient:
    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"User-Agent": "Wallo/1.0"},
            timeout=httpx.Timeout(60.0, connect=10.0),
            transport=transport,
        )
        self._sleep = sleep
        self._clock = clock
        self._digest_key = secrets.token_bytes(32)
        self._limits: dict[bytes, _RateLimit] = {}
        self._cleanup: asyncio.TimerHandle | None = None

    async def close(self) -> None:
        if self._cleanup is not None:
            self._cleanup.cancel()
        await self._http.aclose()

    async def request_statement(
        self,
        token: str,
        query_id: str,
        from_date: date,
        to_date: date,
        *,
        attempts: int = 3,
    ) -> str:
        """Ask IBKR to generate a statement and return its reference code."""
        params = {
            "q": query_id,
            "fd": from_date.strftime("%Y%m%d"),
            "td": to_date.strftime("%Y%m%d"),
        }
        for remaining in reversed(range(attempts)):
            try:
                content = await self._get("/SendRequest", token, params)
                return _reference_code(content)
            except FlexTemporaryError as exc:
                logger.warning("IBKR SendRequest failed (code %s)", exc.code)
                if not remaining:
                    raise
        raise ValueError("attempts must be at least 1")

    async def retrieve_statement(self, token: str, reference_code: str) -> bytes:
        """Wait until the statement is ready and return its XML."""
        deadline = self._clock() + MAX_WAIT_S
        while True:
            try:
                content = await self._get("/GetStatement", token, {"q": reference_code})
                if _root_tag(content) == "FlexQueryResponse":
                    return content
                raise _answer_error(content)
            except FlexTemporaryError as exc:
                logger.info("IBKR statement not ready (code %s)", exc.code)
                if self._clock() + MIN_REQUEST_INTERVAL_S > deadline:
                    raise

    async def fetch_statement(
        self, token: str, query_id: str, from_date: date, to_date: date
    ) -> bytes:
        reference_code = await self.request_statement(
            token, query_id, from_date, to_date
        )
        return await self.retrieve_statement(token, reference_code)

    async def _get(self, path: str, token: str, params: dict[str, str]) -> bytes:
        await self._wait_for_turn(token)
        try:
            response = await self._http.get(
                path, params={"t": token, **params, "v": API_VERSION}
            )
        except httpx.HTTPError as exc:
            # "from None": the original message and request contain the token.
            logger.warning("IBKR request failed: %s", type(exc).__name__)
            raise temporary_error() from None
        # Not raise_for_status(): its message contains the URL.
        if response.status_code != httpx.codes.OK:
            logger.warning("IBKR answered HTTP %d", response.status_code)
            raise temporary_error()
        return response.content

    async def _wait_for_turn(self, token: str) -> None:
        key = blake2b(token.encode(), key=self._digest_key, digest_size=16).digest()
        while key not in self._limits and len(self._limits) >= MAX_RATE_LIMITS:
            self._prune_limits()
            if len(self._limits) >= MAX_RATE_LIMITS:
                await self._sleep(MIN_REQUEST_INTERVAL_S)

        # Count queued callers too: a lock can briefly be unlocked during handoff.
        limit = self._limits.setdefault(key, _RateLimit())
        limit.users += 1
        try:
            async with limit.lock:
                while (wait := limit.ready_at - self._clock()) > 0:
                    await self._sleep(wait)
                limit.ready_at = self._clock() + MIN_REQUEST_INTERVAL_S
        finally:
            limit.users -= 1
            if self._cleanup is None:
                self._schedule_cleanup()

    def _prune_limits(self) -> None:
        now = self._clock()
        self._limits = {
            key: limit
            for key, limit in self._limits.items()
            if limit.users or limit.ready_at > now
        }

    def _schedule_cleanup(self) -> None:
        self._cleanup = asyncio.get_running_loop().call_later(
            MIN_REQUEST_INTERVAL_S, self._expire_limits
        )

    def _expire_limits(self) -> None:
        self._cleanup = None
        self._prune_limits()
        if self._limits:
            self._schedule_cleanup()


def _root_tag(content: bytes) -> str | None:
    """Return the root tag without reading the whole document."""
    try:
        # Only source is IBKR, over TLS; ibflex uses the same reader.
        events = ElementTree.iterparse(  # noqa: S314
            BytesIO(content), events=("start",)
        )
        _, root = next(events)
    except (ElementTree.ParseError, StopIteration):
        return None
    tag: str = root.tag
    return tag


def _reference_code(content: bytes) -> str:
    """Return the reference code of an accepted request, or raise its error."""
    if _root_tag(content) == "FlexStatementResponse":
        reference_code = _child_text(content, "ReferenceCode")
        if reference_code:
            return reference_code
    raise _answer_error(content)


def _answer_error(content: bytes) -> Exception:
    """Errors arrive with HTTP 200, inside a FlexStatementResponse."""
    if _root_tag(content) == "FlexStatementResponse":
        code = _child_text(content, "ErrorCode")
        if code.isdecimal():
            return error_for_code(int(code))
    return temporary_error()


def _child_text(content: bytes, tag: str) -> str:
    try:
        # Only source is IBKR, over TLS; ibflex uses the same reader.
        root = ElementTree.fromstring(content)  # noqa: S314
    except ElementTree.ParseError:
        return ""
    return (root.findtext(tag) or "").strip()
