"""Errors of the Interactive Brokers integration.

Every error carries ``user_message``: Spanish text that is safe to show. None of
them may contain the Flex token.
"""


class FlexError(Exception):
    def __init__(self, code: int | None, user_message: str) -> None:
        self.code = code
        self.user_message = user_message
        super().__init__(f"[{code}] {user_message}")


class FlexCredentialsError(FlexError):
    """IBKR rejected the token or the query. Retrying cannot help."""


class FlexTemporaryError(FlexError):
    """IBKR did not answer properly this time."""


class FlexNoDataError(FlexError):
    """There is no statement for the requested dates."""


class FlexParseError(FlexError):
    """The statement cannot be read."""

    def __init__(
        self,
        user_message: str = (
            "No hemos podido leer el informe de Interactive Brokers. "
            "Comprueba que la consulta es de actividad y está en formato XML."
        ),
    ) -> None:
        super().__init__(None, user_message)


class FlexQueryIncompleteError(FlexError):
    """The user's Flex query lacks sections or fields that Wallo needs."""

    def __init__(self, missing: tuple[str, ...]) -> None:
        self.missing = missing
        super().__init__(
            None,
            "A tu consulta de Interactive Brokers le falta: "
            f"{', '.join(missing)}. Añádelo en Client Portal.",
        )


_CREDENTIAL_CODES = frozenset({*range(1010, 1017), 1020, 1025})
_NO_DATA_CODE = 1003

_CREDENTIAL_MESSAGES = {
    1012: (
        "Tu token de Interactive Brokers ha caducado. "
        "Genera uno nuevo y actualízalo aquí."
    ),
    1013: (
        "Tu token solo admite ciertas direcciones IP y la de Wallo no está entre ellas."
    ),
    1014: "No encontramos esa consulta. Revisa el ID de consulta.",
    1015: "El token no es válido. Cópialo de nuevo desde Client Portal.",
    1025: (
        "Interactive Brokers ha bloqueado temporalmente el acceso por demasiados "
        "intentos fallidos. Espera antes de volver a probar."
    ),
}


def temporary_error(code: int | None = None) -> FlexTemporaryError:
    return FlexTemporaryError(
        code,
        "Interactive Brokers no ha podido generar el informe ahora mismo. "
        "Volveremos a intentarlo.",
    )


def error_for_code(code: int) -> FlexError:
    """Translate an IBKR error code. Unknown codes are treated as temporary."""
    if code in _CREDENTIAL_CODES:
        fallback = f"Interactive Brokers ha rechazado la conexión (código {code})."
        return FlexCredentialsError(code, _CREDENTIAL_MESSAGES.get(code, fallback))
    if code == _NO_DATA_CODE:
        return FlexNoDataError(
            code, "Interactive Brokers no tiene datos para esas fechas."
        )
    return temporary_error(code)
