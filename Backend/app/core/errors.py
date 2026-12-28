"""T3.2 — Answers to errors that say what failed without copying private data."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging_utils import error_origin, route_template

logger = logging.getLogger(__name__)

# Enough to fix a form. A list with thousands of wrong items must not be sent back.
MAX_REPORTED_ERRORS = 20
INVALID_VALUE = "El valor no es válido."

# Pydantic writes these messages only with the limits of the schema. Others quote the
# rejected value, or part of it, like those of an email or a UUID.
_MESSAGES_WITHOUT_INPUT = frozenset(
    {
        "bool_parsing",
        "bool_type",
        "date_type",
        "decimal_max_digits",
        "decimal_max_places",
        "decimal_parsing",
        "decimal_type",
        "enum",
        "finite_number",
        "greater_than",
        "greater_than_equal",
        "int_from_float",
        "int_parsing",
        "int_type",
        "less_than",
        "less_than_equal",
        "list_type",
        "literal_error",
        "missing",
        "model_attributes_type",
        "string_too_long",
        "string_too_short",
        "string_type",
        "too_long",
        "too_short",
        "uuid_type",
    }
)


def _safe_message(error: dict[str, Any]) -> str:
    kind = error.get("type")
    # Only the errors raised by our own validators carry the exception.
    ours = kind == "value_error" and "error" in (error.get("ctx") or {})
    if ours or kind in _MESSAGES_WITHOUT_INPUT:
        return str(error.get("msg"))
    return INVALID_VALUE


async def handle_validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """T3.2 / T3.9: say which field is wrong without repeating what was sent."""
    errors = exc.errors()
    logger.info(
        "validation_rejected op=%s route=%s count=%d",
        request.method,
        route_template(request.scope),
        len(errors),
    )
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={
            "detail": [
                {
                    "loc": error.get("loc"),
                    "msg": _safe_message(error),
                    "type": error.get("type"),
                }
                for error in errors[:MAX_REPORTED_ERRORS]
            ]
        },
    )


async def handle_database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    """T3.2: the message of the driver can include values of the row."""
    logger.error(
        "db_error op=%s route=%s code=%s at=%s",
        request.method,
        route_template(request.scope),
        type(exc).__name__,
        error_origin(exc),
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "No se pudo completar la operación en la base de datos."},
    )


class SafeErrorMiddleware:
    """Answers any other exception, so that it never reaches the server.

    A handler for ``Exception`` is not enough: Starlette answers with it and then raises
    the exception again, and Uvicorn logs it whole, with its message.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def note_start(message: Message) -> None:
            nonlocal response_started
            response_started = response_started or (
                message["type"] == "http.response.start"
            )
            await send(message)

        try:
            await self.app(scope, receive, note_start)
        except Exception as exc:
            logger.error(
                "unhandled_error op=%s route=%s code=%s at=%s",
                scope["method"],
                route_template(scope),
                type(exc).__name__,
                error_origin(exc),
            )
            if response_started:
                # Too late for another answer. Uvicorn sees that this one is not
                # complete and closes the connection, so the client notices.
                return
            response = JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={"detail": "Error interno del servidor."},
            )
            await response(scope, receive, send)
