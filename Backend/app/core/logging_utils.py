"""T3.2 — Safe minimal logging helpers (no raw bodies, URLs, query params, or PII)."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Mapping
from typing import Any

_ALLOWED_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
_PATH_ID_RE = re.compile(
    r"/(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[A-Za-z0-9_-]{16,})(?=/|$)"
)


def opaque_ref(value: object) -> str:
    """Return a short deterministic opaque identifier safe for logs."""
    raw = str(value).encode("utf-8", errors="replace")
    return f"ref:{hashlib.sha256(raw).hexdigest()[:12]}"


def sanitize_path(path: str) -> str:
    """Remove query parameters and replace opaque path IDs before logging."""
    clean = path.split("?", 1)[0].split("#", 1)[0]
    return _PATH_ID_RE.sub("/<id>", clean)


def route_template(scope: Mapping[str, Any]) -> str:
    """The route as declared, like ``/goals/{goal_id}``: never what the client sent."""
    path = getattr(scope.get("route"), "path", None)
    return path if isinstance(path, str) and path else "<unmatched>"


def error_origin(exc: BaseException) -> str:
    """Module and line of our own code that failed.

    It replaces the traceback, whose last line has the message of the exception, which
    may carry private data.
    """
    origin = "<external>"
    frame = exc.__traceback__
    while frame is not None:
        module = frame.tb_frame.f_globals.get("__name__", "")
        if module.startswith("app."):
            origin = f"{module}:{frame.tb_lineno}"
        frame = frame.tb_next
    return origin


class PrivateAccessLog(logging.Filter):
    """Leaves the query and the identifiers out of the access log of Uvicorn."""

    def filter(self, record: logging.LogRecord) -> bool:
        # (client, method, path with its query, HTTP version, status)
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, status = record.args
            record.args = (client, method, sanitize_path(str(path)), version, status)
        return True


def safe_error_code(code: str | None, fallback: str = "provider_error") -> str:
    """Allow only short controlled alphanumeric error codes in logs/events."""
    if code and _ALLOWED_CODE_RE.match(code):
        return code
    return fallback


def mask_iban(iban: str | None) -> str | None:
    """T3.8: Minimize account identifiers in dashboard summaries and caches."""
    if not iban:
        return None
    compact = "".join(iban.split())
    if not compact:
        return None
    if len(compact) <= 4:
        return "****"
    return f"**** {compact[-4:]}"
