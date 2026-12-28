#!/usr/bin/env python3
"""T2.1 y T2.3 — Broker de permisos por operacion para agentes (fuera de la ruta de Wallo).

Principios de diseno (H-03, P2, P7):
- Cubre las 9 operaciones sensibles de la tabla del plan (ver `alcance.py`).
- El propietario decide con una clave que esta fuera del alcance del agente. El texto del
  chat o los archivos del repositorio no pueden forjar una aprobacion.
- Cada aprobacion cubre el alcance exacto UNA SOLA VEZ, con caducidad obligatoria.
- No se hereda entre hilos, agentes, sesiones, subagentes ni tareas programadas.
- Verificacion y consumo atomicos (BEGIN IMMEDIATE en SQLite) inmediatamente antes de
  ejecutar: varios intentos concurrentes producen como maximo un efecto.
- La hora, el estado del recurso, el entorno y la reversibilidad salen de fuentes que
  configura quien instala el ejecutor. Lo que dice el solicitante se compara con ellas,
  pero nunca las sustituye.
- La salida se limita por campos y tamaño, y no puede contener un secreto del almacen.
- La app Wallo y el desarrollo ordinario no dependen de este servicio: si esta apagado,
  solo se cancelan las operaciones sensibles de agentes.

Los limites de la integracion con una identidad externa estan en `README.md`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tools.permisos.alcance import (
    CONTEXT_BINDINGS,
    REQUIRED_FIELDS,
    SENSITIVE_OPERATIONS,
    authorized_output,
    is_text,
    plain_output,
    require_reduction,
    validate_parameters,
)
from tools.permisos.alcance import reversibility as _reversibility
from tools.permisos.errores import (
    AuthorizationDeniedError,
    OperationFailedError,
    PermissionErrorBase,
    ScopeValidationError,
    ServiceUnavailableError,
)
from tools.permisos.fugas import SecretScanner

__all__ = [
    "DEFAULT_TTL_SECONDS",
    "MAX_TTL_SECONDS",
    "REQUIRED_FIELDS",
    "SENSITIVE_OPERATIONS",
    "AuthorizationDeniedError",
    "ExecutionContext",
    "OperationFailedError",
    "PermissionBroker",
    "PermissionErrorBase",
    "RequesterContext",
    "ScopeValidationError",
    "SecretVault",
    "ServiceUnavailableError",
]

MAX_TTL_SECONDS = 3600
DEFAULT_TTL_SECONDS = 600
LOCK_TIMEOUT_SECONDS = 10.0

_SAFE_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _canonical_json(obj: Any) -> str:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def _hash_scope(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _system_clock() -> datetime:
    return datetime.now(timezone.utc)


def _sign_owner_decision(owner_key: bytes, payload: dict[str, Any]) -> str:
    return hmac.new(
        owner_key, _canonical_json(payload).encode("utf-8"), hashlib.sha256
    ).hexdigest()


@dataclass(frozen=True)
class RequesterContext:
    """Identidad del solicitante. Es una declaracion mientras no la compruebe
    `identity_verifier`."""

    agent_id: str
    thread_id: str
    session_id: str
    is_delegated: bool = False


@dataclass(frozen=True)
class ExecutionContext:
    """Contexto aprobado que recibe un manejador, aparte de los parametros."""

    request_id: str
    operation: str
    requester: RequesterContext
    environment: str
    holder: str
    resource: str
    output_recipient: str
    approver: str
    expires_at: datetime
    state_hash: str | None


class SecretVault:
    """Almacen aislado del ejecutor: entrega uso controlado sin exponer valores."""

    def __init__(self, secrets_map: dict[str, str]) -> None:
        self._secrets = dict(secrets_map)
        self._scanner = SecretScanner(value for value in self._secrets.values() if value)

    def get_internal(self, key_id: str) -> str:
        if key_id not in self._secrets:
            raise ScopeValidationError("secret_not_found", "Recurso secreto no encontrado.")
        return self._secrets[key_id]

    def contains_secret_leak(self, output: Any) -> bool:
        """`output` es una estructura JSON: dict, list, str, int, float, bool o None."""
        return self._scanner.found_in(output)


Handler = Callable[[dict[str, Any], SecretVault], dict[str, Any]]
ContextHandler = Callable[[ExecutionContext, dict[str, Any], SecretVault], dict[str, Any]]
StateSource = Callable[[dict[str, Any]], str]


@dataclass(frozen=True)
class _Denial:
    code: str
    message: str

    def error(self) -> AuthorizationDeniedError:
        return AuthorizationDeniedError(self.code, self.message)


class PermissionBroker:
    """Gestor transaccional de solicitudes, aprobaciones y ejecucion acotada.

    Todos los argumentos los fija quien instala el ejecutor, nunca el solicitante:

    - `handlers`: manejadores que reciben `(parametros, almacen)`.
    - `context_handlers`: igual, pero reciben antes el `ExecutionContext` aprobado.
    - `clock`: hora con zona horaria. Por defecto, la del sistema.
    - `state_sources`: por operacion, lee el estado actual del recurso. Se llama con el
      permiso bloqueado, asi que debe ser una lectura corta y sin efectos.
    - `identity_verifier`: comprueba la identidad que declara el solicitante.
    - `environment`: unico entorno que atiende este ejecutor.
    """

    def __init__(
        self,
        db_path: Path,
        owner_key: bytes,
        *,
        vault: SecretVault | None = None,
        handlers: Mapping[str, Handler] | None = None,
        context_handlers: Mapping[str, ContextHandler] | None = None,
        clock: Callable[[], datetime] = _system_clock,
        state_sources: Mapping[str, StateSource] | None = None,
        identity_verifier: Callable[[RequesterContext], bool] | None = None,
        environment: str | None = None,
    ) -> None:
        if len(owner_key) < 32:
            raise ValueError("owner_key debe tener al menos 32 bytes")
        self._db_path = Path(db_path)
        self._owner_key = owner_key
        self._vault = vault or SecretVault({})
        self._handlers = dict(handlers or {})
        self._context_handlers = dict(context_handlers or {})
        if self._handlers.keys() & self._context_handlers.keys():
            raise ValueError("Una operacion tiene dos manejadores")
        self._clock = clock
        self._state_sources = dict(state_sources or {})
        self._identity_verifier = identity_verifier
        self._environment = environment
        self._online = True
        self._init_db()

    def set_online(self, online: bool) -> None:
        """Simula servicio disponible o apagado (no afecta al uso normal de Wallo)."""
        self._online = online

    # ── Fuentes controladas ──

    def _require_online(self) -> None:
        if not self._online:
            raise ServiceUnavailableError(
                "permission_service_offline",
                "El servicio de permisos esta apagado; la operacion sensible se cancela sin ejecutarse.",
            )

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            raise ServiceUnavailableError("clock_unavailable", "La hora no tiene zona horaria.")
        return now.astimezone(timezone.utc)

    def _require_identity(self, requester: RequesterContext) -> None:
        values = (requester.agent_id, requester.thread_id, requester.session_id)
        if not all(is_text(value) for value in values):
            raise AuthorizationDeniedError(
                "requester_not_authenticated", "Identidad del solicitante no valida."
            )
        if self._identity_verifier is None:
            return
        try:
            verified = self._identity_verifier(requester) is True
        except Exception:
            verified = False
        if not verified:
            raise AuthorizationDeniedError(
                "requester_not_authenticated",
                "No se pudo comprobar la identidad del solicitante.",
            )

    def _read_state(self, operation: str, params: dict[str, Any]) -> str | None:
        """Estado actual segun la fuente configurada, o None si no hay fuente."""
        source = self._state_sources.get(operation)
        if source is None:
            return None
        try:
            state = source(dict(params))
        except Exception:
            state = None
        if type(state) is not str or not state:
            raise ServiceUnavailableError(
                "state_source_failed", "No se pudo leer el estado actual del recurso."
            )
        return state

    # ── Almacen ──

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Transaccion exclusiva. Al salir sin errores, ya esta confirmada en disco."""
        failed = False
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(
                str(self._db_path), timeout=LOCK_TIMEOUT_SECONDS, isolation_level=None
            )
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except sqlite3.Error:
            failed = True
        finally:
            # Cerrar deshace una transaccion que no se haya confirmado.
            if conn is not None:
                conn.close()
        if failed:
            raise ServiceUnavailableError(
                "permission_store_unavailable", "El registro de permisos no esta disponible."
            )

    def _init_db(self) -> None:
        self._db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # SQLite crea sus archivos auxiliares con los permisos de la base.
        fd = os.open(
            self._db_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        os.close(fd)
        os.chmod(self._db_path, 0o600)
        with self._transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS permission_requests (
                    request_id TEXT PRIMARY KEY,
                    operation TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    holder TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    approved_parameters_json TEXT,
                    scope_hash TEXT NOT NULL,
                    output_recipient TEXT NOT NULL,
                    expected_state_hash TEXT,
                    reversibility TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    approver TEXT,
                    owner_signature TEXT,
                    consumed_at TEXT,
                    result_code TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS permission_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    approver TEXT,
                    result TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )
                """
            )

    def _audit(
        self,
        conn: sqlite3.Connection,
        row: Mapping[str, Any],
        *,
        agent_id: str,
        approver: str | None,
        result: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO permission_audit_log
                (request_id, timestamp, operation, agent_id, approver, result, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["request_id"],
                self._now().isoformat(),
                row["operation"],
                agent_id,
                approver,
                result,
                row["expires_at"],
            ),
        )

    @staticmethod
    def _find(conn: sqlite3.Connection, request_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM permission_requests WHERE request_id = ?", (request_id,)
        ).fetchone()
        return None if row is None else dict(row)

    @staticmethod
    def _scope_hash(row: Mapping[str, Any], parameters: dict[str, Any]) -> str:
        names = (
            "operation",
            "agent_id",
            "thread_id",
            "session_id",
            "environment",
            "holder",
            "resource",
            "output_recipient",
            "expected_state_hash",
        )
        return _hash_scope({**{name: row[name] for name in names}, "parameters": parameters})

    def _signature(self, row: Mapping[str, Any], scope_hash: str, approver: str) -> str:
        return _sign_owner_decision(
            self._owner_key,
            {
                "request_id": row["request_id"],
                "scope_hash": scope_hash,
                "approver": approver,
                "expires_at": row["expires_at"],
            },
        )

    # ── Solicitud ──

    def request_operation(
        self,
        *,
        requester: RequesterContext,
        operation: str,
        environment: str,
        holder: str,
        resource: str,
        parameters: dict[str, Any],
        output_recipient: str,
        reversibility: str | None = None,
        expected_state_hash: str | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict[str, Any]:
        """Crea una solicitud pendiente que el propietario revisara en su canal.

        `reversibility` se acepta por compatibilidad y no se usa: la calcula el ejecutor.
        `expected_state_hash` solo se admite si hay una fuente que permita comprobarlo.
        """
        self._require_online()
        self._require_identity(requester)
        params = validate_parameters(operation, parameters)
        context = {
            "environment": environment,
            "holder": holder,
            "resource": resource,
            "output_recipient": output_recipient,
        }
        if not all(is_text(value) for value in context.values()):
            raise ScopeValidationError("invalid_context", "Contexto de la solicitud no valido.")
        if self._environment is not None and environment != self._environment:
            raise ScopeValidationError(
                "environment_mismatch", "Este ejecutor atiende otro entorno."
            )
        for name, context_name in CONTEXT_BINDINGS.get(operation, {}).items():
            if params[name] != context[context_name]:
                raise ScopeValidationError(
                    "context_mismatch", f"{name} no coincide con el contexto de la solicitud."
                )
        if type(ttl_seconds) is not int or not 0 < ttl_seconds <= MAX_TTL_SECONDS:
            raise ScopeValidationError(
                "invalid_ttl",
                "No se admiten permisos permanentes; caducidad fuera de rango.",
            )

        state = self._read_state(operation, params)
        if expected_state_hash is not None:
            if state is None:
                raise ScopeValidationError(
                    "state_source_unavailable",
                    "No hay una fuente configurada para comprobar el estado esperado.",
                )
            if expected_state_hash != state:
                raise AuthorizationDeniedError(
                    "state_changed", "El estado actual no es el que espera la solicitud."
                )

        now = self._now()
        row: dict[str, Any] = {
            "request_id": f"req_{secrets.token_hex(12)}",
            "operation": operation,
            "agent_id": requester.agent_id,
            "thread_id": requester.thread_id,
            "session_id": requester.session_id,
            **context,
            "parameters_json": _canonical_json(params),
            "expected_state_hash": state,
            "reversibility": _reversibility(operation, params),
            "status": "pending",
            "created_at": now.isoformat(),
            "expires_at": (now + timedelta(seconds=ttl_seconds)).isoformat(),
        }
        row["scope_hash"] = self._scope_hash(row, params)

        with self._transaction() as conn:
            columns = ", ".join(row)
            values = ", ".join(f":{name}" for name in row)
            conn.execute(
                f"INSERT INTO permission_requests ({columns}) VALUES ({values})",
                row,
            )
            self._audit(
                conn, row, agent_id=requester.agent_id, approver=None, result="requested"
            )

        return {
            "request_id": row["request_id"],
            "status": "pending",
            "operation": operation,
            "scope_hash": row["scope_hash"],
            "expires_at": row["expires_at"],
            "reversibility": row["reversibility"],
            "output_recipient": output_recipient,
        }

    # ── Canal del propietario ──

    def _require_owner(self, owner_key_candidate: bytes) -> None:
        if not hmac.compare_digest(owner_key_candidate, self._owner_key):
            raise AuthorizationDeniedError(
                "owner_auth_required",
                "Decision rechazada: autenticacion del propietario invalida.",
            )

    def describe_for_owner(
        self, *, request_id: str, owner_key_candidate: bytes
    ) -> dict[str, Any]:
        """Lo que ve el propietario antes de decidir.

        Separa lo que ha comprobado el ejecutor de lo que solo declara el solicitante.
        """
        self._require_online()
        self._require_owner(owner_key_candidate)
        with self._transaction() as conn:
            row = self._find(conn, request_id)
        if row is None:
            raise ScopeValidationError("request_not_found", "Solicitud no encontrada.")
        verified: dict[str, Any] = {
            "operacion": row["operation"],
            "reversibilidad": row["reversibility"],
            "caduca": row["expires_at"],
        }
        declared: dict[str, Any] = {
            "titular": row["holder"],
            "recurso": row["resource"],
            "destinatario_salida": row["output_recipient"],
            "parametros": json.loads(row["parameters_json"]),
        }
        identity = {
            "agente": row["agent_id"],
            "hilo": row["thread_id"],
            "sesion": row["session_id"],
        }
        (declared if self._identity_verifier is None else verified).update(identity)
        (declared if self._environment is None else verified)["entorno"] = row["environment"]
        verified["estado_actual_comprobado"] = row["expected_state_hash"] is not None
        return {
            "request_id": request_id,
            "status": row["status"],
            "result_code": row["result_code"],
            "scope_hash": row["scope_hash"],
            "comprobado": verified,
            "declarado_por_solicitante": declared,
        }

    def owner_decide(
        self,
        *,
        request_id: str,
        owner_key_candidate: bytes,
        approver: str,
        decision: str,  # "approve" | "deny" | "revoke"
        reduced_parameters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Canal de confianza del propietario: aprobar, reducir alcance, denegar o revocar."""
        self._require_online()
        self._require_owner(owner_key_candidate)
        if decision not in {"approve", "deny", "revoke"}:
            raise ScopeValidationError("invalid_decision", "Decision desconocida.")
        if not is_text(approver):
            raise ScopeValidationError("invalid_approver", "Nombre de aprobador no valido.")
        if reduced_parameters is not None and decision != "approve":
            raise ScopeValidationError(
                "invalid_decision", "Solo una aprobacion puede reducir el alcance."
            )

        denial: _Denial | None = None
        result: dict[str, Any] = {}
        with self._transaction() as conn:
            row = self._find(conn, request_id)
            if row is None:
                raise ScopeValidationError("request_not_found", "Solicitud no encontrada.")

            if decision == "revoke":
                if row["status"] not in {"pending", "approved"}:
                    raise AuthorizationDeniedError(
                        "cannot_revoke",
                        "No se puede revocar una operacion ya consumida o cerrada.",
                    )
            elif row["status"] != "pending":
                raise AuthorizationDeniedError(
                    "not_pending", "La solicitud ya no esta pendiente."
                )

            if decision == "approve":
                denial = self._expiry_denial(row)
                if denial is not None:
                    self._close_expired(conn, row, denial)
                    self._audit(
                        conn,
                        row,
                        agent_id=row["agent_id"],
                        approver=approver,
                        result=denial.code,
                    )
                else:
                    result = self._approve(conn, row, approver, reduced_parameters)
            else:
                status = "denied" if decision == "deny" else "revoked"
                conn.execute(
                    """
                    UPDATE permission_requests
                    SET status = ?, approver = ?, owner_signature = NULL
                    WHERE request_id = ?
                    """,
                    (status, approver, request_id),
                )
                self._audit(
                    conn, row, agent_id=row["agent_id"], approver=approver, result=status
                )
                result = {"request_id": request_id, "status": status}
        if denial is not None:
            raise denial.error()
        return result

    def _approve(
        self,
        conn: sqlite3.Connection,
        row: Mapping[str, Any],
        approver: str,
        reduced_parameters: dict[str, Any] | None,
    ) -> dict[str, Any]:
        operation = row["operation"]
        approved = json.loads(row["parameters_json"])
        if reduced_parameters is not None:
            reduced = validate_parameters(operation, reduced_parameters)
            require_reduction(operation, approved, reduced)
            approved = reduced
        scope_hash = self._scope_hash(row, approved)
        conn.execute(
            """
            UPDATE permission_requests
            SET status = 'approved', approved_parameters_json = ?, scope_hash = ?,
                approver = ?, owner_signature = ?
            WHERE request_id = ?
            """,
            (
                _canonical_json(approved),
                scope_hash,
                approver,
                self._signature(row, scope_hash, approver),
                row["request_id"],
            ),
        )
        self._audit(
            conn, row, agent_id=row["agent_id"], approver=approver, result="approved"
        )
        return {
            "request_id": row["request_id"],
            "status": "approved",
            "scope_hash": scope_hash,
            "approved_parameters": approved,
        }

    # ── Ejecucion ──

    def execute_approved(
        self,
        *,
        request_id: str,
        requester: RequesterContext,
        parameters: dict[str, Any],
        current_state_hash: str | None = None,
    ) -> dict[str, Any]:
        """Verifica y consume el permiso atomicamente justo antes de ejecutar la accion.

        `current_state_hash` es lo que ha observado el solicitante. Si se indica, tambien
        debe coincidir, pero no sustituye la lectura del ejecutor.
        """
        self._require_online()
        if requester.is_delegated:
            raise AuthorizationDeniedError(
                "delegation_not_inherited",
                "Un agente delegado no puede heredar una autorizacion previa.",
            )
        self._require_identity(requester)

        with self._transaction() as conn:
            row = self._find(conn, request_id)
            if row is None:
                raise AuthorizationDeniedError("request_not_found", "Solicitud no encontrada.")
            denial = self._denial(row, requester, parameters, current_state_hash)
            if denial is None:
                # Se consume ANTES de ejecutar. Si el proceso muere, queda en "started".
                conn.execute(
                    """
                    UPDATE permission_requests
                    SET status = 'consumed', consumed_at = ?, result_code = 'started'
                    WHERE request_id = ? AND status = 'approved'
                    """,
                    (self._now().isoformat(), request_id),
                )
                result = "started"
            else:
                self._close_expired(conn, row, denial)
                result = f"rejected_{denial.code.removeprefix('not_approved:')}"
            self._audit(
                conn,
                row,
                agent_id=requester.agent_id,
                approver=row["approver"],
                result=result,
            )
        if denial is not None:
            raise denial.error()

        return self._run(row, requester)

    def _expiry_denial(self, row: Mapping[str, Any]) -> _Denial | None:
        now = self._now()
        if now < datetime.fromisoformat(row["created_at"]):
            return _Denial("clock_went_back", "La hora es anterior a la solicitud.")
        if now >= datetime.fromisoformat(row["expires_at"]):
            return _Denial("expired", "El permiso ha caducado.")
        return None

    @staticmethod
    def _close_expired(
        conn: sqlite3.Connection, row: Mapping[str, Any], denial: _Denial
    ) -> None:
        if denial.code == "expired":
            conn.execute(
                "UPDATE permission_requests SET status = 'expired' WHERE request_id = ?",
                (row["request_id"],),
            )

    def _denial(
        self,
        row: Mapping[str, Any],
        requester: RequesterContext,
        parameters: dict[str, Any],
        observed_state: str | None,
    ) -> _Denial | None:
        """Motivo para no ejecutar, o None. La transaccion mantiene bloqueado el permiso."""
        identity = (requester.agent_id, requester.thread_id, requester.session_id)
        if identity != (row["agent_id"], row["thread_id"], row["session_id"]):
            return _Denial(
                "requester_mismatch",
                "El solicitante, hilo o sesion no coincide con el permiso aprobado.",
            )
        status = row["status"]
        if status == "consumed":
            return _Denial("already_consumed", "El permiso ya fue utilizado una vez.")
        if status != "approved":
            return _Denial(
                f"not_approved:{status}", f"Operacion rechazada (estado actual: {status})."
            )
        expiry = self._expiry_denial(row)
        if expiry is not None:
            return expiry

        operation = row["operation"]
        try:
            scope_hash = self._scope_hash(row, validate_parameters(operation, parameters))
        except ScopeValidationError:
            scope_hash = ""
        if not hmac.compare_digest(scope_hash, row["scope_hash"]):
            return _Denial(
                "scope_mismatch",
                "Los parametros no coinciden exactamente con el alcance aprobado.",
            )
        if not row["owner_signature"] or not hmac.compare_digest(
            row["owner_signature"], self._signature(row, scope_hash, row["approver"])
        ):
            return _Denial(
                "invalid_owner_signature", "Firma del propietario invalida o alterada."
            )
        if operation not in self._handlers and operation not in self._context_handlers:
            return _Denial("handler_not_configured", "Operacion sin manejador configurado.")

        state = self._read_state(operation, json.loads(row["approved_parameters_json"]))
        if state != row["expected_state_hash"] or observed_state not in (None, state):
            return _Denial(
                "state_changed",
                "El estado objetivo cambio tras la aprobacion; operacion cancelada.",
            )
        # Leer el estado lleva tiempo.
        return self._expiry_denial(row)

    def _run(self, row: Mapping[str, Any], requester: RequesterContext) -> dict[str, Any]:
        """Ejecuta el manejador de un permiso ya consumido y registra el resultado."""
        operation = row["operation"]
        # El manejador recibe la copia aprobada, no el objeto del solicitante.
        params = json.loads(row["approved_parameters_json"])
        started = time.monotonic()
        failure: str | None = None
        interrupted = False
        output: Any = None
        allowed: dict[str, Any] = {}
        try:
            if operation in self._context_handlers:
                context = ExecutionContext(
                    request_id=row["request_id"],
                    operation=operation,
                    requester=requester,
                    environment=row["environment"],
                    holder=row["holder"],
                    resource=row["resource"],
                    output_recipient=row["output_recipient"],
                    approver=row["approver"],
                    expires_at=datetime.fromisoformat(row["expires_at"]),
                    state_hash=row["expected_state_hash"],
                )
                output = self._context_handlers[operation](context, params, self._vault)
            else:
                output = self._handlers[operation](params, self._vault)
        except KeyboardInterrupt:
            failure, interrupted = "interrupted", True
        except BaseException as exc:
            failure = self._failure_code(exc)
        duration_ms = round((time.monotonic() - started) * 1000, 2)

        # Los errores se lanzan fuera del `except`: asi no arrastran la excepcion
        # original, que podria contener un secreto en su texto o en sus variables.
        if failure is not None:
            self._record(row, requester, "failed_uncertain")
            if interrupted:
                raise KeyboardInterrupt
            raise OperationFailedError(
                failure, "La operacion fallo; consulta el resultado antes de repetirla."
            )

        blocked: AuthorizationDeniedError | None = None
        audit_result = "blocked_output"
        try:
            output = plain_output(output)
            if self._vault.contains_secret_leak(output):
                audit_result = "blocked_secret_leak"
                raise AuthorizationDeniedError(
                    "secret_output_blocked", "Salida bloqueada: intento de fuga de secreto."
                )
            approved_params = json.loads(row["approved_parameters_json"])
            allowed = authorized_output(operation, approved_params, output)
        except AuthorizationDeniedError as exc:
            blocked = AuthorizationDeniedError(exc.code, str(exc))
        omitted = len(output) - len(allowed) if blocked is None else 0
        output = None  # Una traza no debe conservar la salida bloqueada.
        if blocked is not None:
            self._record(row, requester, "executed_output_blocked", audit_result)
            raise blocked

        self._record(row, requester, "executed")
        return {
            "request_id": row["request_id"],
            "operation": operation,
            "status": "executed",
            "duration_ms": duration_ms,
            "result": allowed,
            "omitted_fields": omitted,
        }

    def _failure_code(self, exc: BaseException) -> str:
        """Conserva el codigo de los errores previstos. De los demas no dice nada."""
        code = getattr(exc, "code", None) if isinstance(exc, PermissionErrorBase) else None
        if (
            type(code) is str
            and _SAFE_CODE.fullmatch(code)
            and not self._vault.contains_secret_leak(code)
        ):
            return code
        return "handler_failed"

    def _record(
        self,
        row: Mapping[str, Any],
        requester: RequesterContext,
        result_code: str,
        audit_result: str | None = None,
    ) -> None:
        recorded = True
        try:
            with self._transaction() as conn:
                conn.execute(
                    "UPDATE permission_requests SET result_code = ? WHERE request_id = ?",
                    (result_code, row["request_id"]),
                )
                self._audit(
                    conn,
                    row,
                    agent_id=requester.agent_id,
                    approver=row["approver"],
                    result=audit_result or result_code,
                )
        except ServiceUnavailableError:
            recorded = False
        if not recorded:
            # El permiso sigue consumido y en "started": el efecto es incierto.
            raise OperationFailedError(
                "result_not_recorded", "La operacion se ejecuto, pero no se pudo registrar."
            )

    def request_outcome(
        self, *, request_id: str, requester: RequesterContext
    ) -> dict[str, Any]:
        """Resultado registrado, para decidir si hace falta repetir una operacion.

        `started` y `failed_uncertain` significan que el efecto pudo producirse.
        """
        self._require_online()
        self._require_identity(requester)
        with self._transaction() as conn:
            row = self._find(conn, request_id)
        identity = (requester.agent_id, requester.thread_id, requester.session_id)
        if row is None or identity != (row["agent_id"], row["thread_id"], row["session_id"]):
            raise AuthorizationDeniedError("request_not_found", "Solicitud no encontrada.")
        return {
            "request_id": request_id,
            "status": row["status"],
            "result_code": row["result_code"],
        }

    def get_audit_entries(self) -> list[dict[str, Any]]:
        with self._transaction() as conn:
            rows = conn.execute(
                """
                SELECT request_id, timestamp, operation, agent_id, approver, result, expires_at
                FROM permission_audit_log ORDER BY id
                """
            ).fetchall()
        return [dict(row) for row in rows]
