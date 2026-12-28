"""Alcance de las nueve operaciones sensibles.

Para cada operacion define tres cosas:
- los parametros que la describen, sin admitir ninguno mas;
- en que campos puede el propietario reducir el alcance, y que cuenta como reduccion;
- los campos y las cantidades que puede recibir el solicitante.
"""

from __future__ import annotations

import calendar
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from tools.permisos.errores import AuthorizationDeniedError, ScopeValidationError

MAX_TEXT_LENGTH = 500
MAX_LIST_ITEMS = 100
MAX_ROWS = 1000
MAX_PARAMETERS_BYTES = 16 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
MAX_OUTPUT_DEPTH = 6

LOCAL_RECIPIENT = "servidor_local"
TOTALS_ONLY = "totales_locales"
NOTHING_LEAVES = "ninguno"

READ_ONLY = "solo_lectura"
REVERSIBLE = "reversible"
IRREVERSIBLE = "irreversible"

_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_CHANGE_HASH = re.compile(r"sha256:[0-9a-f]{64}")
_BRANCH = re.compile(r"refs/heads/[A-Za-z0-9_][A-Za-z0-9._-]*(?:/[A-Za-z0-9_][A-Za-z0-9._-]*)*")
# "ext::orden" y otros ayudantes de Git ejecutan programas en lugar de abrir una URL.
_GIT_HELPER = re.compile(r"[A-Za-z0-9+.-]*::")
_DECIMAL = re.compile(r"-?\d{1,15}(?:\.\d{1,8})?")
_IBKR_NAMES = {"ib", "ibkr", "interactivebrokers"}
_IBKR_OPERATIONS = {"leer", "informe_ibkr_lectura"}


# ── Normalizacion ──


def plain_json(value: Any, *, max_bytes: int, max_depth: int = MAX_OUTPUT_DEPTH) -> Any:
    """Copia `value` si solo contiene JSON normal y cabe en `max_bytes`.

    La copia es independiente: cambiar el original despues no cambia lo aprobado. Lanza
    ValueError, sin citar el contenido, en los demas casos.
    """
    remaining = max_bytes

    def copy(item: Any, depth: int) -> Any:
        nonlocal remaining
        remaining -= len(item) if type(item) is str else 1
        if remaining < 0:
            raise ValueError("demasiado grande")
        if depth > max_depth:
            raise ValueError("demasiados niveles")
        if isinstance(item, dict):
            result: dict[str, Any] = {}
            for key, child in item.items():
                if type(key) is not str:
                    raise ValueError("clave no valida")
                remaining -= len(key)
                result[key] = copy(child, depth + 1)
            return result
        if isinstance(item, (list, tuple)):
            return [copy(child, depth + 1) for child in item]
        if item is not None and type(item) not in (str, int, float, bool):
            raise ValueError("tipo no valido")
        return item

    copied = copy(value, 0)
    if len(json.dumps(copied, allow_nan=False).encode("ascii")) > max_bytes:
        raise ValueError("demasiado grande")
    return copied


# ── Valores admitidos ──


def is_text(value: Any) -> bool:
    """Texto de una linea. Sin caracteres de control ni de cambio de direccion, que
    podrian alterar lo que lee el propietario."""
    return (
        type(value) is str
        and 0 < len(value) <= MAX_TEXT_LENGTH
        and value == value.strip()
        and value.isprintable()
    )


def _is_text_list(value: Any) -> bool:
    return (
        type(value) is list
        and 0 < len(value) <= MAX_LIST_ITEMS
        and all(is_text(item) for item in value)
        and len(set(value)) == len(value)
    )


def _int_between(low: int, high: int) -> Callable[[Any], bool]:
    return lambda value: type(value) is int and low <= value <= high


def _one_of(*allowed: str) -> Callable[[Any], bool]:
    return lambda value: type(value) is str and value in allowed


def _matches(pattern: re.Pattern[str]) -> Callable[[Any], bool]:
    return lambda value: type(value) is str and pattern.fullmatch(value) is not None


def _is_commit(value: Any) -> bool:
    return _matches(_SHA)(value) and set(value) != {"0"}


def _is_branch(value: Any) -> bool:
    return (
        _matches(_BRANCH)(value)
        and ".." not in value
        and not any(part.endswith((".lock", ".")) for part in value.split("/"))
    )


def _is_destination(value: Any) -> bool:
    """URL exacta del receptor, sin credenciales. Una ruta local vale para simular."""
    if not is_text(value) or value.startswith("-") or _GIT_HELPER.match(value):
        return False
    try:
        url = urlsplit(value)
        has_password = url.password is not None
    except ValueError:
        return False
    if has_password:
        return False
    if url.scheme in {"http", "https"}:
        return bool(url.hostname) and not (url.username or url.query or url.fragment)
    return True


def _date_span(text: str) -> tuple[date, date] | None:
    match = re.fullmatch(r"(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?", text)
    if match is None:
        return None
    year = int(match[1])
    try:
        if match[2] is None:
            return date(year, 1, 1), date(year, 12, 31)
        month = int(match[2])
        if match[3] is None:
            last_day = calendar.monthrange(year, month)[1]
            return date(year, month, 1), date(year, month, last_day)
        day = date(year, month, int(match[3]))
        return day, day
    except ValueError:
        return None


def _period(value: Any) -> tuple[date, date] | None:
    """Un año, un mes, un dia, o dos de ellos separados por una barra."""
    if type(value) is not str:
        return None
    start, separator, end = value.partition("/")
    first = _date_span(start)
    last = _date_span(end) if separator else first
    if first is None or last is None or first[0] > last[1]:
        return None
    return first[0], last[1]


# ── Reducciones admitidas. `reduced` ya ha pasado la validacion de su campo ──


def _never(reduced: Any, original: Any) -> bool:
    return False


def _subset(reduced: Any, original: Any) -> bool:
    return set(reduced) < set(original)


def _less(reduced: Any, original: Any) -> bool:
    return bool(reduced < original)


def _only(value: str) -> Callable[[Any, Any], bool]:
    return lambda reduced, original: reduced == value


def _shorter_period(reduced: Any, original: Any) -> bool:
    inner, outer = _period(reduced), _period(original)
    return inner is not None and outer is not None and (
        outer[0] <= inner[0] and inner[1] <= outer[1]
    )


def _less_data_leaves(reduced: Any, original: Any) -> bool:
    if reduced == NOTHING_LEAVES:
        return True
    return type(reduced) is list and type(original) is list and _subset(reduced, original)


# ── Parametros de cada operacion ──


@dataclass(frozen=True)
class Field:
    is_valid: Callable[[Any], bool] = is_text
    # Decide si un valor distinto del solicitado lo reduce. Por defecto, ninguno.
    is_narrower: Callable[[Any, Any], bool] = _never
    error: str = "invalid_parameter"


FIELDS: dict[str, dict[str, Field]] = {
    "consultar_movimientos_reales": {
        "cuenta": Field(),
        "periodo": Field(lambda value: _period(value) is not None, _shorter_period),
        "columnas": Field(_is_text_list, _subset),
        "limite_filas": Field(_int_between(0, MAX_ROWS), _less, "invalid_row_limit"),
        "destinatario": Field(is_text, _only(LOCAL_RECIPIENT)),
        "modo": Field(
            _one_of(TOTALS_ONLY, "muestra_concreta"), _only(TOTALS_ONLY), "invalid_query_mode"
        ),
    },
    "consultar_saldos_reales": {
        "cuentas": Field(_is_text_list, _subset),
        "fecha": Field(),
        "moneda": Field(),
        "nivel_detalle": Field(is_text, _only("totales")),
    },
    "usar_credenciales_bancarias": {
        "proveedor": Field(),
        "identidad": Field(),
        "finalidad": Field(),
        "llamada_permitida": Field(),
    },
    "usar_claves_privadas": {
        "clave_id": Field(),
        "operacion": Field(),
        "destino": Field(),
    },
    "acceder_copias_seguridad": {
        "copia": Field(),
        "fecha": Field(),
        "accion": Field(
            _one_of("inventariar", "verificar", "restaurar_maqueta", "sustituir_reales"),
            error="invalid_backup_action",
        ),
    },
    "administrar_contenedores_produccion": {
        "servicio": Field(),
        "entorno": Field(),
        "version": Field(),
        "accion": Field(
            _one_of("salud", "reiniciar", "desplegar"), error="invalid_container_action"
        ),
    },
    "modificar_base_datos_real": {
        "cambio_hash": Field(_matches(_CHANGE_HASH)),
        "titular": Field(),
        "max_filas": Field(_int_between(1, MAX_ROWS), _less, "invalid_row_limit"),
        "efectos_previstos": Field(),
        "recuperacion": Field(),
    },
    # Todos los campos son exactos: una publicacion se aprueba entera o no se aprueba.
    "publicar_en_github": {
        "destino": Field(_is_destination, error="invalid_destination"),
        "nombre_destino": Field(),
        "rama": Field(_is_branch, error="invalid_branch"),
        # None significa que la rama aun no existe en el destino.
        "base_sha": Field(
            lambda value: value is None or _is_commit(value), error="invalid_commit"
        ),
        "candidato_sha": Field(_is_commit, error="invalid_commit"),
        "digest_commits": Field(_matches(_SHA256), error="invalid_digest"),
    },
    "utilizar_conectores": {
        "cuenta": Field(),
        "proveedor": Field(),
        "operacion": Field(
            _one_of("leer", "sincronizar", "enviar", "compartir", "informe_ibkr_lectura"),
            error="invalid_connector_op",
        ),
        # "ninguno", una descripcion, o la lista exacta de campos que pueden salir.
        "datos_salientes": Field(
            lambda value: is_text(value) or _is_text_list(value), _less_data_leaves
        ),
    },
}

SENSITIVE_OPERATIONS = frozenset(FIELDS)
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    operation: tuple(fields) for operation, fields in FIELDS.items()
}

# Parametros que deben coincidir con el contexto que ve el propietario. Sin esta
# comprobacion, la solicitud podria mostrar un titular y modificar los datos de otro.
CONTEXT_BINDINGS: dict[str, dict[str, str]] = {
    "administrar_contenedores_produccion": {"entorno": "environment"},
    "modificar_base_datos_real": {"titular": "holder"},
}


def _is_ibkr(provider: Any) -> bool:
    return (
        type(provider) is str
        and re.sub(r"[^a-z0-9]", "", provider.casefold()) in _IBKR_NAMES
    )


def validate_parameters(operation: str, parameters: Any) -> dict[str, Any]:
    """Devuelve una copia independiente de los parametros, si describen la operacion."""
    fields = FIELDS.get(operation)
    if fields is None:
        raise ScopeValidationError("unknown_operation", "Operacion sensible no permitida.")
    try:
        params = plain_json(parameters, max_bytes=MAX_PARAMETERS_BYTES)
    except (ValueError, RecursionError):
        params = None
    if type(params) is not dict:
        raise ScopeValidationError("invalid_parameters", "Parametros no validos.")

    missing = [name for name in fields if name not in params]
    if missing:
        raise ScopeValidationError(
            "missing_parameters", f"Faltan parametros obligatorios: {', '.join(missing)}."
        )
    if len(params) != len(fields):
        raise ScopeValidationError(
            "unknown_parameters", "Hay parametros que la operacion no define."
        )
    if (
        operation == "utilizar_conectores"
        and _is_ibkr(params["proveedor"])
        and params["operacion"] not in _IBKR_OPERATIONS
    ):
        raise ScopeValidationError(
            "ibkr_read_only",
            "Wallo integra IBKR solo en modo lectura; no se permiten operaciones de compraventa.",
        )
    for name, field in fields.items():
        if not field.is_valid(params[name]):
            raise ScopeValidationError(field.error, f"Valor no valido en {name}.")
    if operation == "publicar_en_github" and params["base_sha"] == params["candidato_sha"]:
        raise ScopeValidationError("invalid_commit", "No hay nada que publicar.")
    return params


def require_reduction(
    operation: str, original: dict[str, Any], reduced: dict[str, Any]
) -> None:
    """Comprueba que `reduced` autoriza menos que `original` y nada distinto."""
    changed = [name for name in original if reduced[name] != original[name]]
    if not changed:
        raise ScopeValidationError(
            "scope_not_reduced", "El alcance reducido es igual al solicitado."
        )
    for name in changed:
        if not FIELDS[operation][name].is_narrower(reduced[name], original[name]):
            raise ScopeValidationError(
                "scope_not_reduced", f"El cambio en {name} no reduce el alcance."
            )


def reversibility(operation: str, params: dict[str, Any]) -> str:
    """La calcula el ejecutor. Ante la duda, irreversible."""
    if operation in {"consultar_movimientos_reales", "consultar_saldos_reales"}:
        return READ_ONLY
    action = params.get("accion", params.get("operacion"))
    if operation == "acceder_copias_seguridad":
        if action in {"inventariar", "verificar"}:
            return READ_ONLY
        return REVERSIBLE if action == "restaurar_maqueta" else IRREVERSIBLE
    if operation == "administrar_contenedores_produccion":
        if action == "salud":
            return READ_ONLY
        return REVERSIBLE if action == "reiniciar" else IRREVERSIBLE
    if operation == "utilizar_conectores" and action in _IBKR_OPERATIONS:
        return READ_ONLY
    return IRREVERSIBLE


# ── Salida autorizada ──


def _is_scalar(value: Any) -> bool:
    if type(value) is str:
        return len(value) <= MAX_TEXT_LENGTH
    return value is None or type(value) in (int, float, bool)


def _is_amount(value: Any) -> bool:
    return type(value) is int or _matches(_DECIMAL)(value)


def _is_record(value: Any, allowed: Any) -> bool:
    return (
        type(value) is dict
        and set(value) <= set(allowed)
        and all(_is_scalar(item) for item in value.values())
    )


def _movements_ok(output: dict[str, Any], params: dict[str, Any]) -> bool:
    rows = output.get("filas", [])
    totals = output.get("totales", {})
    counts = [output[k] for k in ("coincidencias", "coincidencias_duplicados") if k in output]
    if type(rows) is not list or type(totals) is not dict:
        return False
    if params["modo"] == TOTALS_ONLY or params["destinatario"] == LOCAL_RECIPIENT:
        limit = 0
    else:
        limit = params["limite_filas"]
    return (
        len(rows) <= limit
        and all(_is_record(row, params["columnas"]) for row in rows)
        and all(_is_amount(total) for total in totals.values())
        and all(type(count) is int for count in counts)
    )


def _balances_ok(output: dict[str, Any], params: dict[str, Any]) -> bool:
    balances = output.get("saldos", {})
    return (
        type(balances) is dict
        and set(balances) <= set(params["cuentas"])
        and all(_is_record(b, {"amount", "currency", "date"}) for b in balances.values())
    )


def _change_ok(output: dict[str, Any], params: dict[str, Any]) -> bool:
    updated = output.get("filas_actualizadas", 0)
    return (
        _is_record(output, output)
        and type(updated) is int
        and 0 <= updated <= params["max_filas"]
        and output.get("cambio_hash", params["cambio_hash"]) == params["cambio_hash"]
    )


def _publication_ok(output: dict[str, Any], params: dict[str, Any]) -> bool:
    exact = {name: params[name] for name in params if name != "destino"}
    exact |= {"referencia": params["rama"], "sha_final_receptor": params["candidato_sha"]}
    return (
        _is_record(output, output)
        and all(output.get(name, value) == value for name, value in exact.items())
        # El publicador llama "destino" al nombre del receptor.
        and output.get("destino", params["destino"])
        in {params["destino"], params["nombre_destino"]}
    )


def _connector_ok(output: dict[str, Any], params: dict[str, Any]) -> bool:
    rest = {name: value for name, value in output.items() if name != "datos"}
    if not _is_record(rest, rest):
        return False
    data, allowed = output.get("datos", []), params["datos_salientes"]
    # Sin una lista de campos aprobada no se puede comprobar que datos salen.
    allowed = allowed if type(allowed) is list else []
    records = data if type(data) is list else [data]
    return all(_is_record(record, allowed) for record in records) and (
        bool(allowed) or not records
    )


def _scalars_ok(output: dict[str, Any], params: dict[str, Any]) -> bool:
    return _is_record(output, output)


@dataclass(frozen=True)
class Output:
    fields: frozenset[str]
    is_authorized: Callable[[dict[str, Any], dict[str, Any]], bool] = _scalars_ok


OUTPUTS: dict[str, Output] = {
    "consultar_movimientos_reales": Output(
        frozenset({"coincidencias", "coincidencias_duplicados", "totales", "filas"}),
        _movements_ok,
    ),
    "consultar_saldos_reales": Output(frozenset({"saldos"}), _balances_ok),
    "usar_credenciales_bancarias": Output(
        frozenset({"proveedor", "resultado", "ref_comprobacion"})
    ),
    "usar_claves_privadas": Output(frozenset({"operacion", "resultado", "firma_opaca"})),
    "acceder_copias_seguridad": Output(
        frozenset({"accion", "estado", "copia", "fecha", "huella_sha256"})
    ),
    "administrar_contenedores_produccion": Output(
        frozenset({"servicio", "accion", "estado", "salud", "version"})
    ),
    "modificar_base_datos_real": Output(
        frozenset({"estado", "filas_actualizadas", "cambio_hash"}), _change_ok
    ),
    "publicar_en_github": Output(
        frozenset(
            {
                "estado",
                "motivo",
                "codigo_salida",
                "enviado",
                "destino",
                "nombre_destino",
                "rama",
                "referencia",
                "base_sha",
                "candidato_sha",
                "digest_commits",
                "sha_final_receptor",
                "commits_enviados_recuento",
            }
        ),
        _publication_ok,
    ),
    "utilizar_conectores": Output(
        frozenset({"proveedor", "operacion", "estado", "recuento", "datos"}), _connector_ok
    ),
}


def plain_output(output: Any) -> dict[str, Any]:
    """Copia de la salida del manejador, si es JSON normal y no es demasiado grande."""
    try:
        plain = plain_json(output, max_bytes=MAX_OUTPUT_BYTES)
    except (ValueError, RecursionError):
        plain = None
    if type(plain) is not dict:
        raise AuthorizationDeniedError(
            "output_not_authorized", "Salida bloqueada: formato o tamaño no permitidos."
        )
    return plain


def authorized_output(
    operation: str, params: dict[str, Any], output: dict[str, Any]
) -> dict[str, Any]:
    """Solo los campos previstos. Lanza un error si su contenido excede lo aprobado."""
    contract = OUTPUTS[operation]
    allowed = {name: value for name, value in output.items() if name in contract.fields}
    if not contract.is_authorized(allowed, params):
        raise AuthorizationDeniedError(
            "output_not_authorized", "Salida bloqueada: excede el alcance aprobado."
        )
    return allowed
