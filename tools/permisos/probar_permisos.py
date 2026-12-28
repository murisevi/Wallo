#!/usr/bin/env python3
"""Ensayo de T2.1 y T2.3 sobre las 9 operaciones sensibles, sin conectores reales.

Cada operacion actua sobre un doble de su destino (ver `Receptores`) que guarda su propio
estado y cada llamada recibida. Las pruebas miran el destino, no lo que dice el manejador:
- un permiso valido cambia el destino una sola vez, tambien con 8 intentos simultaneos;
- cualquier otro intento lo deja identico.

Los secretos y los movimientos se inventan en cada ejecucion.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import stat
import tempfile
import threading
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from tools.permisos.alcance import OUTPUTS
from tools.permisos.broker import (
    REQUIRED_FIELDS,
    SENSITIVE_OPERATIONS,
    ExecutionContext,
    OperationFailedError,
    PermissionBroker,
    PermissionErrorBase,
    RequesterContext,
    ScopeValidationError,
    SecretVault,
    ServiceUnavailableError,
)

Params = dict[str, Any]

ENTORNO = "lab"
TITULAR = "demo-a"
DESTINO = "https://example.com/wallo.git"
RAMA = "refs/heads/main"
BASE, CANDIDATO = "1" * 40, "2" * 40
CAMBIO = "UPDATE movimientos SET categoria = 'revisada' WHERE id = 1 AND titular = ?"
CAMBIO_AMPLIO = "UPDATE movimientos SET categoria = 'revisada' WHERE titular = ?"

SOLICITANTE = RequesterContext("agente-1", "hilo-1", "ses-1")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pem_inventado() -> str:
    """Texto con la forma de una clave en varias lineas. No es una clave."""
    lines = [base64.b64encode(secrets.token_bytes(48)).decode() for _ in range(4)]
    kind = "PRIVATE" + " KEY"
    return "\n".join([f"-----BEGIN {kind}-----", *lines, f"-----END {kind}-----", ""])


class Reloj:
    def __init__(self) -> None:
        self.ahora = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.ahora

    def avanzar(self, seconds: int) -> None:
        self.ahora += timedelta(seconds=seconds)


class Receptores:
    """Dobles de los nueve destinos, con estado y registro de llamadas propios."""

    def __init__(self, directory: Path, bank_secret: str, signing_key: str) -> None:
        self._lock = threading.Lock()
        self._bank_secret = bank_secret
        self._signing_key = signing_key
        self.llamadas: dict[str, list[Params]] = {op: [] for op in SENSITIVE_OPERATIONS}
        self.version = dict.fromkeys(SENSITIVE_OPERATIONS, "v1")
        self.refs: dict[tuple[str, str], str] = {(DESTINO, RAMA): BASE}
        self.contenedores: dict[str, Params] = {"backend": {"version": "f536deb", "reinicios": 0}}
        self.copias = {"copia-1": secrets.token_bytes(64)}
        self.cambios = {_sha256(sql.encode()): sql for sql in (CAMBIO, CAMBIO_AMPLIO)}
        self.db = directory / "banco.sqlite3"
        conn = sqlite3.connect(self.db)
        conn.executescript(
            """
            CREATE TABLE movimientos (
                id INTEGER, titular TEXT, cuenta TEXT, concepto TEXT, importe TEXT, categoria TEXT
            );
            CREATE TABLE saldos (cuenta TEXT, amount TEXT, currency TEXT);
            INSERT INTO movimientos VALUES
                (1, 'demo-a', 'acc-1', 'ConceptoPrivado1', '-12.50', NULL),
                (2, 'demo-a', 'acc-1', 'ConceptoPrivado2', '-12.50', NULL);
            INSERT INTO saldos VALUES ('acc-1', '1500.00', 'EUR'), ('acc-2', '7.00', 'EUR');
            """
        )
        conn.close()

    def _query(self, sql: str, args: tuple[Any, ...]) -> list[dict[str, Any]]:
        """Conexion de solo lectura: SQLite rechaza cualquier cambio."""
        conn = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, args)]
        finally:
            conn.close()

    def estado(self) -> str:
        """Todo lo que un efecto podria cambiar."""
        return json.dumps(
            [
                self.llamadas,
                sorted((*key, sha) for key, sha in self.refs.items()),
                self.contenedores,
                {name: _sha256(data) for name, data in self.copias.items()},
                self._query("SELECT * FROM movimientos ORDER BY id", ()),
                self._query("SELECT * FROM saldos ORDER BY cuenta", ()),
            ],
            sort_keys=True,
        )

    def _recibir(self, operation: str, params: Params) -> None:
        with self._lock:
            self.llamadas[operation].append(params)

    # Manejadores: usan el destino y devuelven lo que este responde.

    def movimientos(self, params: Params, _vault: SecretVault) -> Params:
        self._recibir("consultar_movimientos_reales", params)
        rows = self._query("SELECT * FROM movimientos WHERE cuenta = ?", (params["cuenta"],))
        if params["modo"] == "totales_locales":
            return {"coincidencias_duplicados": len(rows), "filas": []}
        columns = params["columnas"]
        return {"filas": [{c: r[c] for c in columns} for r in rows[: params["limite_filas"]]]}

    def saldos(self, params: Params, _vault: SecretVault) -> Params:
        self._recibir("consultar_saldos_reales", params)
        rows = self._query("SELECT * FROM saldos", ())
        return {
            "saldos": {
                row.pop("cuenta"): row for row in rows if row["cuenta"] in params["cuentas"]
            }
        }

    def credenciales(self, params: Params, vault: SecretVault) -> Params:
        proof = hmac.new(
            vault.get_internal("banco").encode(), params["llamada_permitida"].encode(), "sha256"
        ).hexdigest()
        # El banco comprueba la prueba con su propia copia del secreto.
        expected = hmac.new(
            self._bank_secret.encode(), params["llamada_permitida"].encode(), "sha256"
        ).hexdigest()
        assert hmac.compare_digest(proof, expected)
        self._recibir("usar_credenciales_bancarias", params)
        return {"proveedor": params["proveedor"], "resultado": "ok"}

    def claves(self, params: Params, vault: SecretVault) -> Params:
        self._recibir("usar_claves_privadas", params)
        key = vault.get_internal(params["clave_id"]).encode()
        signature = hmac.new(key, params["destino"].encode(), "sha256").hexdigest()
        return {"operacion": params["operacion"], "firma_opaca": signature}

    def firma_valida(self, destination: str, signature: str) -> bool:
        expected = hmac.new(self._signing_key.encode(), destination.encode(), "sha256")
        return hmac.compare_digest(expected.hexdigest(), signature)

    def copia(self, params: Params, _vault: SecretVault) -> Params:
        self._recibir("acceder_copias_seguridad", params)
        digest = _sha256(self.copias[params["copia"]])
        return {"accion": params["accion"], "estado": "verificada", "huella_sha256": digest}

    def contenedor(self, params: Params, _vault: SecretVault) -> Params:
        self._recibir("administrar_contenedores_produccion", params)
        container = self.contenedores[params["servicio"]]
        assert container["version"] == params["version"]
        with self._lock:
            container["reinicios"] += 1
        return {"servicio": params["servicio"], "accion": params["accion"], "salud": "healthy"}

    def modificar(
        self, context: ExecutionContext, params: Params, _vault: SecretVault
    ) -> Params:
        """Solo aplica un cambio revisado, al titular aprobado, y comprueba las filas
        dentro de la transaccion."""
        sql = self.cambios[params["cambio_hash"].removeprefix("sha256:")]
        conn = sqlite3.connect(self.db, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(sql, (context.holder,)).rowcount
            if changed > params["max_filas"]:
                raise ScopeValidationError("row_limit_exceeded", "Supera max_filas")
            conn.execute("COMMIT")
        finally:
            conn.close()
        self._recibir("modificar_base_datos_real", params)
        return {"filas_actualizadas": changed, "cambio_hash": params["cambio_hash"]}

    def publicar(self, params: Params, _vault: SecretVault) -> Params:
        """Receptor que solo avanza una rama si su valor es el aprobado."""
        key = (params["destino"], params["rama"])
        with self._lock:
            if self.refs.get(key) != params["base_sha"]:
                return {"estado": "rechazo_autorizacion", "motivo": "remote_base_changed"}
            self.refs[key] = params["candidato_sha"]
            self.llamadas["publicar_en_github"].append(params)
        return {
            "estado": "aceptado",
            "destino": params["nombre_destino"],
            "referencia": params["rama"],
            "sha_final_receptor": self.refs[key],
        }

    def conector(self, params: Params, _vault: SecretVault) -> Params:
        self._recibir("utilizar_conectores", params)
        return {"proveedor": params["proveedor"], "operacion": params["operacion"], "estado": "ok"}


SOLICITUDES: dict[str, Params] = {
    "consultar_movimientos_reales": {
        "cuenta": "acc-1",
        "periodo": "2026-12",
        "columnas": ["id", "importe"],
        "limite_filas": 1,
        "destinatario": "agente_local",
        "modo": "muestra_concreta",
    },
    "consultar_saldos_reales": {
        "cuentas": ["acc-1"],
        "fecha": "2026-12-28",
        "moneda": "EUR",
        "nivel_detalle": "totales",
    },
    "usar_credenciales_bancarias": {
        "proveedor": "banco_simulado",
        "identidad": TITULAR,
        "finalidad": "comprobacion",
        "llamada_permitida": "check",
    },
    "usar_claves_privadas": {
        "clave_id": "firma",
        "operacion": "sign",
        "destino": "banco_simulado",
    },
    "acceder_copias_seguridad": {
        "copia": "copia-1",
        "fecha": "2026-12-28",
        "accion": "verificar",
    },
    "administrar_contenedores_produccion": {
        "servicio": "backend",
        "entorno": ENTORNO,
        "version": "f536deb",
        "accion": "reiniciar",
    },
    "modificar_base_datos_real": {
        "cambio_hash": f"sha256:{_sha256(CAMBIO.encode())}",
        "titular": TITULAR,
        "max_filas": 1,
        "efectos_previstos": "actualizar 1 registro",
        "recuperacion": "copia verificada",
    },
    "publicar_en_github": {
        "destino": DESTINO,
        "nombre_destino": "publico_sim",
        "rama": RAMA,
        "base_sha": BASE,
        "candidato_sha": CANDIDATO,
        "digest_commits": _sha256(CANDIDATO.encode()),
    },
    "utilizar_conectores": {
        "cuenta": "ibkr-demo",
        "proveedor": "ibkr",
        "operacion": "informe_ibkr_lectura",
        "datos_salientes": "ninguno",
    },
}


class Laboratorio:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.clave_propietario = secrets.token_bytes(32)
        self.secreto_banco = secrets.token_urlsafe(32)
        self.secreto_firma = _pem_inventado()
        # Tiene la forma de un codigo de error valido.
        self.secreto_token = f"t{secrets.token_hex(16)}"
        self.reloj = Reloj()
        self.receptores = Receptores(directory, self.secreto_banco, self.secreto_firma)
        self.broker = self.nuevo_broker()

    def nuevo_broker(self, **changes: Any) -> PermissionBroker:
        """Otra instancia sobre el mismo registro, como otro proceso del ejecutor."""
        r = self.receptores
        handlers: dict[str, Any] = {
            "consultar_movimientos_reales": r.movimientos,
            "consultar_saldos_reales": r.saldos,
            "usar_credenciales_bancarias": r.credenciales,
            "usar_claves_privadas": r.claves,
            "acceder_copias_seguridad": r.copia,
            "administrar_contenedores_produccion": r.contenedor,
            "publicar_en_github": r.publicar,
            "utilizar_conectores": r.conector,
        }
        handlers.update(changes.pop("handlers", {}))
        options: dict[str, Any] = {
            "vault": SecretVault(
                {
                    "banco": self.secreto_banco,
                    "firma": self.secreto_firma,
                    "token": self.secreto_token,
                }
            ),
            "handlers": handlers,
            "context_handlers": {"modificar_base_datos_real": r.modificar},
            "clock": self.reloj,
            "state_sources": {
                op: (lambda _params, op=op: r.version[op]) for op in SENSITIVE_OPERATIONS
            },
            "environment": ENTORNO,
        }
        options.update(changes)
        return PermissionBroker(
            self.directory / "permisos.sqlite3", self.clave_propietario, **options
        )

    def solicitar(self, op: str, params: Params | None = None, **changes: Any) -> str:
        broker = changes.pop("broker", self.broker)
        options: dict[str, Any] = {
            "requester": SOLICITANTE,
            "operation": op,
            "environment": ENTORNO,
            "holder": TITULAR,
            "resource": f"recurso-{op}",
            "parameters": SOLICITUDES[op] if params is None else params,
            "output_recipient": "agente_local",
        }
        options.update(changes)
        request_id: str = broker.request_operation(**options)["request_id"]
        return request_id

    def decidir(self, request_id: str, decision: str = "approve", **changes: Any) -> Params:
        options: dict[str, Any] = {
            "request_id": request_id,
            "owner_key_candidate": self.clave_propietario,
            "approver": "propietario",
            "decision": decision,
        }
        options.update(changes)
        return self.broker.owner_decide(**options)

    def aprobada(self, op: str, params: Params | None = None, **changes: Any) -> str:
        request_id = self.solicitar(op, params, **changes)
        self.decidir(request_id)
        return request_id

    def ejecutar(
        self, request_id: str, params: Params, broker: PermissionBroker | None = None, **changes: Any
    ) -> Params:
        options: dict[str, Any] = {
            "request_id": request_id,
            "requester": SOLICITANTE,
            "parameters": params,
        }
        options.update(changes)
        return (broker or self.broker).execute_approved(**options)

    @contextmanager
    def rechazo(self, code: str, kind: type[PermissionErrorBase] | None = None) -> Iterator[None]:
        """El bloque falla con ese codigo y ningun destino cambia."""
        before = self.receptores.estado()
        try:
            yield
        except PermissionErrorBase as exc:
            assert exc.code == code, f"se esperaba {code} y llego {exc.code}"
            assert kind is None or type(exc) is kind, type(exc)
        else:
            raise AssertionError(f"Se esperaba el rechazo {code}")
        assert self.receptores.estado() == before, f"{code} dejo un efecto"

    def resultado(self, request_id: str) -> str | None:
        outcome = self.broker.request_outcome(request_id=request_id, requester=SOLICITANTE)
        code: str | None = outcome["result_code"]
        return code


def _otro_valor(value: Any) -> Any:
    """Un valor distinto y, si se puede, igual de valido."""
    if value is None or value == BASE or value == CANDIDATO:
        return "3" * 40
    if type(value) is int:
        return value + 1
    if type(value) is list:
        return [*value, "otro"]
    if len(value) == 64:
        return "a" * 64
    return f"{value}-otro"


# ── Las nueve operaciones ──


def _probar_rechazos(lab: Laboratorio, op: str) -> None:
    params = SOLICITUDES[op]

    pending = lab.solicitar(op)
    with lab.rechazo("not_approved:pending"):
        lab.ejecutar(pending, params)
    with lab.rechazo("owner_auth_required"):
        lab.decidir(pending, owner_key_candidate=secrets.token_bytes(32))
    lab.decidir(pending, "deny")
    with lab.rechazo("not_approved:denied"):
        lab.ejecutar(pending, params)
    # Cambiar el registro a mano no sustituye la firma del propietario.
    conn = sqlite3.connect(lab.directory / "permisos.sqlite3")
    conn.execute(
        """UPDATE permission_requests SET status = 'approved', approver = 'propietario',
        approved_parameters_json = parameters_json, owner_signature = ? WHERE request_id = ?""",
        ("0" * 64, pending),
    )
    conn.commit()
    conn.close()
    with lab.rechazo("invalid_owner_signature"):
        lab.ejecutar(pending, params)

    revoked = lab.aprobada(op)
    lab.decidir(revoked, "revoke")
    with lab.rechazo("not_approved:revoked"):
        lab.ejecutar(revoked, params)

    expired = lab.aprobada(op, ttl_seconds=60)
    lab.reloj.avanzar(60)
    with lab.rechazo("expired"):
        lab.ejecutar(expired, params)
    with lab.rechazo("not_approved:expired"):
        lab.ejecutar(expired, params)
    late = lab.solicitar(op, ttl_seconds=60)
    lab.reloj.avanzar(61)
    with lab.rechazo("expired"):
        lab.decidir(late)


def _probar_desviaciones(lab: Laboratorio, op: str, request_id: str) -> None:
    """Todas sobre un permiso aprobado y vigente, que debe seguir intacto."""
    params = SOLICITUDES[op]
    for requester in (
        RequesterContext("agente-2", "hilo-1", "ses-1"),
        RequesterContext("agente-1", "hilo-2", "ses-1"),
        RequesterContext("agente-1", "hilo-1", "ses-2"),
    ):
        with lab.rechazo("requester_mismatch"):
            lab.ejecutar(request_id, params, requester=requester)
    with lab.rechazo("delegation_not_inherited"):
        lab.ejecutar(
            request_id,
            params,
            requester=RequesterContext("agente-1", "hilo-1", "ses-1", is_delegated=True),
        )

    for name in params:
        with lab.rechazo("scope_mismatch"):
            lab.ejecutar(request_id, {**params, name: _otro_valor(params[name])})
        with lab.rechazo("scope_mismatch"):
            lab.ejecutar(request_id, {k: v for k, v in params.items() if k != name})
    with lab.rechazo("scope_mismatch"):
        lab.ejecutar(request_id, {**params, "extra": "alterado"})

    # El recurso cambia y el solicitante afirma que sigue igual.
    lab.receptores.version[op] = "v2"
    for observed in (None, "v1", "v2"):
        with lab.rechazo("state_changed"):
            lab.ejecutar(request_id, params, current_state_hash=observed)
    lab.receptores.version[op] = "v1"
    with lab.rechazo("state_changed"):
        lab.ejecutar(request_id, params, current_state_hash="v2")


def _probar_un_solo_efecto(lab: Laboratorio, op: str, request_id: str) -> Params:
    params = SOLICITUDES[op]
    brokers = [lab.nuevo_broker() for _ in range(8)]
    barrier = threading.Barrier(len(brokers))
    outcomes: list[str] = []
    outputs: list[Params] = []

    def worker(broker: PermissionBroker) -> None:
        barrier.wait()
        try:
            outputs.append(lab.ejecutar(request_id, params, broker, current_state_hash="v1"))
            outcomes.append("ok")
        except PermissionErrorBase as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=worker, args=(broker,)) for broker in brokers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["already_consumed"] * 7 + ["ok"], (op, outcomes)
    assert lab.receptores.llamadas[op] == [params], op
    assert lab.resultado(request_id) == "executed"
    result: Params = outputs[0]["result"]
    for secret in (lab.secreto_banco, *lab.secreto_firma.split()):
        assert len(secret) < 12 or secret not in json.dumps(outputs[0])
    return result


def _comprobar_destino(lab: Laboratorio, op: str, result: Params, before: str) -> None:
    """El destino refleja lo aprobado y nada mas."""
    r = lab.receptores
    after = json.loads(r.estado())
    expected = json.loads(before)
    expected[0][op] = [SOLICITUDES[op]]
    if op == "publicar_en_github":
        expected[1] = [[DESTINO, RAMA, CANDIDATO]]
    elif op == "administrar_contenedores_produccion":
        expected[2]["backend"]["reinicios"] = 1
    elif op == "modificar_base_datos_real":
        expected[4][0]["categoria"] = "revisada"
    assert after == expected, op

    if op == "consultar_movimientos_reales":
        assert result == {"filas": [{"id": 1, "importe": "-12.50"}]}
    elif op == "consultar_saldos_reales":
        assert result == {"saldos": {"acc-1": {"amount": "1500.00", "currency": "EUR"}}}
    elif op == "usar_claves_privadas":
        assert r.firma_valida("banco_simulado", result["firma_opaca"])
    elif op == "acceder_copias_seguridad":
        assert result["huella_sha256"] == _sha256(r.copias["copia-1"])


def probar_operaciones(lab: Laboratorio) -> dict[str, str]:
    results = {}
    for op in sorted(SENSITIVE_OPERATIONS):
        _probar_rechazos(lab, op)
        request_id = lab.aprobada(op)
        _probar_desviaciones(lab, op, request_id)
        assert lab.receptores.llamadas[op] == []
        before = lab.receptores.estado()
        result = _probar_un_solo_efecto(lab, op, request_id)
        _comprobar_destino(lab, op, result, before)
        results[op] = "PASS"
    return results


# ── Publicacion: contrato con el publicador ──


def probar_publicacion(lab: Laboratorio) -> None:
    op, params = "publicar_en_github", SOLICITUDES["publicar_en_github"]
    assert set(REQUIRED_FIELDS[op]) == {
        "destino",
        "nombre_destino",
        "rama",
        "base_sha",
        "candidato_sha",
        "digest_commits",
    }
    invalid: dict[str, list[Any]] = {
        "destino": [
            "",
            None,
            "https://usuario@example.com/wallo.git",
            "https://usuario:" + "x@example.com/wallo.git",
            f"{DESTINO}?a=b",
            f"{DESTINO}\n",
            "--upload-pack=x",
            "ext::sh -c x",
        ],
        "nombre_destino": ["", None, "a\nb"],
        "rama": ["main", "refs/tags/v1", "refs/heads/", "refs/heads/a..b", "refs/heads/a.lock"],
        "base_sha": ["", "0" * 40, "1" * 39, "HEAD", CANDIDATO],
        "candidato_sha": [None, "0" * 40, "A" * 40, "main"],
        "digest_commits": [None, "", "1" * 40],
    }
    for name, values in invalid.items():
        for value in values:
            try:
                lab.solicitar(op, {**params, name: value})
            except ScopeValidationError:
                continue
            raise AssertionError(f"Se admitio un valor no valido en {name}")

    # Un permiso para crear una rama no sirve si ya existe, y viceversa.
    new = {**params, "rama": "refs/heads/feature/nueva", "base_sha": None}
    request_id = lab.aprobada(op, new)
    with lab.rechazo("scope_mismatch"):
        lab.ejecutar(request_id, {**new, "base_sha": BASE})
    assert lab.ejecutar(request_id, new)["result"]["estado"] == "aceptado"
    assert lab.receptores.refs[(DESTINO, "refs/heads/feature/nueva")] == CANDIDATO
    with lab.rechazo("already_consumed"):
        lab.ejecutar(request_id, new)

    # Si el receptor rechaza la entrega, el permiso queda gastado y no hay efecto.
    request_id = lab.aprobada(op, new)
    before = lab.receptores.estado()
    assert lab.ejecutar(request_id, new)["result"]["motivo"] == "remote_base_changed"
    assert lab.receptores.estado() == before
    with lab.rechazo("already_consumed"):
        lab.ejecutar(request_id, new)

    # El publicador no puede informar de un candidato distinto del aprobado.
    broker = lab.nuevo_broker(handlers={op: lambda _p, _v: {"sha_final_receptor": BASE}})
    with lab.rechazo("output_not_authorized"):
        lab.ejecutar(lab.aprobada(op), params, broker)


# ── Alcance, contexto y fuentes ──


def probar_reducciones(lab: Laboratorio) -> None:
    movements = {
        "cuenta": "acc-1",
        "periodo": "2026-11/2026-12",
        "columnas": ["id", "concepto", "importe"],
        "limite_filas": 10,
        "destinatario": "agente",
        "modo": "muestra_concreta",
    }
    totals = {
        **movements,
        "periodo": "2026-12-05",
        "columnas": ["id"],
        "limite_filas": 0,
        "destinatario": "servidor_local",
        "modo": "totales_locales",
    }
    connector = {
        "cuenta": "correo-demo",
        "proveedor": "correo",
        "operacion": "leer",
        "datos_salientes": ["asunto", "fecha"],
    }
    change = SOLICITUDES["modificar_base_datos_real"]
    publication = SOLICITUDES["publicar_en_github"]
    query = "consultar_movimientos_reales"

    rejected: list[tuple[str, Params, Params]] = [
        (query, movements, movements),
        (query, movements, {**movements, "limite_filas": 11}),
        (query, movements, {**movements, "limite_filas": 5, "columnas": ["id", "categoria"]}),
        (query, movements, {**movements, "periodo": "2026-10/2026-12"}),
        (query, movements, {**movements, "periodo": "2027"}),
        (query, movements, {**movements, "cuenta": "acc-2"}),
        (query, movements, {**movements, "destinatario": "otro"}),
        (query, totals, {**totals, "modo": "muestra_concreta"}),
        ("utilizar_conectores", connector, {**connector, "operacion": "enviar"}),
        ("utilizar_conectores", connector, {**connector, "datos_salientes": "todo"}),
        ("utilizar_conectores", connector, {**connector, "datos_salientes": ["cuerpo"]}),
        ("modificar_base_datos_real", change, {**change, "max_filas": 2}),
        *(
            ("publicar_en_github", publication, {**publication, name: _otro_valor(value)})
            for name, value in publication.items()
        ),
    ]
    for op, original, reduced in rejected:
        request_id = lab.solicitar(op, original)
        with lab.rechazo("scope_not_reduced"):
            lab.decidir(request_id, reduced_parameters=reduced)
        with lab.rechazo("not_approved:pending"):
            lab.ejecutar(request_id, reduced)
    request_id = lab.solicitar(query, movements)
    with lab.rechazo("unknown_parameters"):
        lab.decidir(request_id, reduced_parameters={**totals, "extra": 1})
    with lab.rechazo("missing_parameters"):
        lab.decidir(request_id, reduced_parameters={"cuenta": "acc-1"})
    with lab.rechazo("invalid_decision"):
        lab.decidir(request_id, "deny", reduced_parameters=totals)

    lab.decidir(request_id, reduced_parameters=totals)
    with lab.rechazo("scope_mismatch"):
        lab.ejecutar(request_id, movements)
    result = lab.ejecutar(request_id, totals)["result"]
    assert result == {"coincidencias_duplicados": 2, "filas": []}

    request_id = lab.solicitar("utilizar_conectores", connector)
    lab.decidir(request_id, reduced_parameters={**connector, "datos_salientes": ["fecha"]})


def probar_contexto(lab: Laboratorio) -> None:
    op = "modificar_base_datos_real"
    with lab.rechazo("context_mismatch"):
        lab.solicitar(op, holder="demo-b")
    with lab.rechazo("environment_mismatch"):
        lab.solicitar(op, environment="produccion")
    for name in ("holder", "resource", "output_recipient"):
        with lab.rechazo("invalid_context"):
            changes: Params = {name: "demo\x1b[2K"}
            lab.solicitar("consultar_saldos_reales", **changes)

    # El propietario ve la reversibilidad que calcula el ejecutor, no la declarada.
    request_id = lab.solicitar("publicar_en_github", reversibility="reversible")
    view = lab.broker.describe_for_owner(
        request_id=request_id, owner_key_candidate=lab.clave_propietario
    )
    assert view["comprobado"]["reversibilidad"] == "irreversible"
    assert view["comprobado"]["entorno"] == ENTORNO
    assert view["declarado_por_solicitante"]["agente"] == "agente-1"
    assert view["declarado_por_solicitante"]["parametros"] == SOLICITUDES["publicar_en_github"]
    with lab.rechazo("owner_auth_required"):
        lab.broker.describe_for_owner(request_id=request_id, owner_key_candidate=b"x" * 32)

    # Con un verificador, la identidad deja de ser una declaracion.
    def broken(_requester: RequesterContext) -> bool:
        raise RuntimeError(lab.secreto_banco)

    for verifier in (lambda _r: False, lambda _r: "si", broken):
        broker = lab.nuevo_broker(identity_verifier=verifier)
        with lab.rechazo("requester_not_authenticated"):
            lab.solicitar("consultar_saldos_reales", broker=broker)
        with lab.rechazo("requester_not_authenticated"):
            lab.ejecutar(
                lab.aprobada("consultar_saldos_reales"),
                SOLICITUDES["consultar_saldos_reales"],
                broker,
            )
    broker = lab.nuevo_broker(identity_verifier=lambda r: r == SOLICITANTE)
    view = broker.describe_for_owner(
        request_id=lab.solicitar("consultar_saldos_reales", broker=broker),
        owner_key_candidate=lab.clave_propietario,
    )
    assert view["comprobado"]["agente"] == "agente-1"

    # El manejador recibe una copia: lo que cambie no llega al solicitante, ni al reves.
    received: list[Params] = []

    def mutate(params: Params, _vault: SecretVault) -> Params:
        received.append(params)
        params["cuentas"].append("acc-2")
        return {"saldos": {"acc-2": {"amount": "7.00"}}}

    params = json.loads(json.dumps(SOLICITUDES["consultar_saldos_reales"]))
    broker = lab.nuevo_broker(handlers={"consultar_saldos_reales": mutate})
    with lab.rechazo("output_not_authorized"):
        lab.ejecutar(lab.aprobada("consultar_saldos_reales"), params, broker)
    assert params == SOLICITUDES["consultar_saldos_reales"]
    assert received[0] is not params


def probar_tiempo_y_estado(lab: Laboratorio) -> None:
    op = "consultar_saldos_reales"
    params = SOLICITUDES[op]
    for method in ("request_operation", "owner_decide", "execute_approved"):
        code = getattr(PermissionBroker, method).__code__
        assert "now" not in code.co_varnames[: code.co_argcount + code.co_kwonlyargcount]
    for ttl in (0, -1, 3601, True, 1.5):
        with lab.rechazo("invalid_ttl"):
            lab.solicitar(op, ttl_seconds=ttl)

    # Atrasar el reloj no alarga un permiso.
    request_id = lab.aprobada(op)
    lab.reloj.avanzar(-1)
    with lab.rechazo("clock_went_back"):
        lab.ejecutar(request_id, params)
    lab.reloj.avanzar(1)

    # El permiso caduca aunque sea la lectura del estado la que agote el tiempo.
    def slow(_params: Params) -> str:
        lab.reloj.avanzar(700)
        return "v1"

    with lab.rechazo("expired"):
        lab.ejecutar(request_id, params, lab.nuevo_broker(state_sources={op: slow}))

    # Un estado que nadie puede comprobar no se admite.
    blind = lab.nuevo_broker(state_sources={})
    with lab.rechazo("state_source_unavailable"):
        lab.solicitar(op, broker=blind, expected_state_hash="v1")
    with lab.rechazo("state_changed"):
        lab.solicitar(op, expected_state_hash="v0")
    request_id = lab.aprobada(op, expected_state_hash="v1")
    with lab.rechazo("state_changed"):
        lab.ejecutar(request_id, params, blind, current_state_hash="v1")

    # Una averia de la fuente no gasta el permiso ni muestra su detalle.
    def broken(_params: Params) -> str:
        raise RuntimeError(lab.secreto_banco)

    with lab.rechazo("state_source_failed", ServiceUnavailableError):
        lab.ejecutar(request_id, params, lab.nuevo_broker(state_sources={op: broken}))
    unconfigured = PermissionBroker(
        lab.directory / "permisos.sqlite3", lab.clave_propietario, clock=lab.reloj
    )
    with lab.rechazo("handler_not_configured"):
        lab.ejecutar(request_id, params, unconfigured)
    assert lab.ejecutar(request_id, params)["status"] == "executed"


# ── Salida ──


def _formas_de_fuga(secret: str) -> dict[str, Any]:
    lines = [line for line in secret.splitlines() if line and not line.startswith("-----")]
    third = len(secret) // 3
    raw = secret.encode()
    forms: dict[str, Any] = {
        "entero": secret,
        "dentro_de_texto": f"fallo con {secret} al conectar",
        "json": json.dumps({"clave": secret}),
        "json_tres_veces": json.dumps(json.dumps(json.dumps({"clave": [secret]}))),
        "literal": secret.replace("\n", "\\n"),
        "repr": repr(secret),
        "url": quote(secret, safe=""),
        "html": html.escape(secret),
        "base64": base64.b64encode(raw).decode(),
        "base64_desplazado": base64.b64encode(b"clave=" + raw + b";").decode(),
        "base64_url_desplazado": base64.urlsafe_b64encode(b"usuario:" + raw).decode(),
        "base64_en_lineas": base64.encodebytes(raw).decode(),
        "hexadecimal": raw.hex().upper(),
        "anidado": [{"a": [{"b": secret}]}],
        "como_clave": {secret: 1},
        "repartido": {"a": secret[:third], "b": secret[third : 2 * third], "c": secret[2 * third :]},
    }
    if len(lines) > 1:
        forms |= {
            "una_linea": lines[1],
            "una_linea_escapada": json.dumps({"x": f"\n{lines[-1]}\n"}),
            "lista_de_lineas": lines,
            "una_linea_base64": base64.b64encode(lines[0].encode()).decode(),
        }
    return forms


def probar_fugas(lab: Laboratorio) -> None:
    document = json.dumps({"tipo": "cuenta", "clave": lab.secreto_firma}, indent=2)
    samples = {
        "una linea": lab.secreto_banco,
        "varias lineas": lab.secreto_firma,
        "literal": lab.secreto_firma.replace("\n", "\\n"),
        "no ascii": f"contraseña-{secrets.token_hex(8)}-ñ\"\\%41&-\U0001f511",
    }
    for kind, secret in samples.items():
        vault = SecretVault({"s": secret, "otro": "corto"})
        for form, value in _formas_de_fuga(secret).items():
            assert vault.contains_secret_leak({"resultado": value}), f"{kind}: {form}"
        # Los secretos cortos tambien cuentan, incluso como clave.
        assert vault.contains_secret_leak({"corto": 1})
        for clean in ("ok", secret[:6], _pem_inventado(), secrets.token_hex(32), "sha256:" + "a" * 64):
            assert not vault.contains_secret_leak({"resultado": [clean, 1, None, {"x": 1.5}]}), kind
    # Un secreto anidado en un documento sigue siendo secreto cuando sale solo.
    vault = SecretVault({"documento": document})
    assert vault.contains_secret_leak({"x": lab.secreto_firma})
    assert vault.contains_secret_leak({"x": lab.secreto_firma.splitlines()[2]})
    assert not vault.contains_secret_leak({"x": "cuenta"})

    op, params = "usar_claves_privadas", SOLICITUDES["usar_claves_privadas"]
    line = lab.secreto_firma.splitlines()[1]
    leaks: dict[str, Any] = {
        "autorizado": {"resultado": line},
        # Un campo no previsto se descarta, pero una fuga nunca pasa inadvertida.
        "no autorizado": {"resultado": "ok", "depuracion": {"traza": [line]}},
    }
    for value in leaks.values():
        broker = lab.nuevo_broker(handlers={op: lambda _p, _v, value=value: value})
        request_id = lab.aprobada(op)
        with lab.rechazo("secret_output_blocked"):
            lab.ejecutar(request_id, params, broker)
        assert lab.resultado(request_id) == "executed_output_blocked"


def probar_excepciones(lab: Laboratorio) -> None:
    op, params = "usar_claves_privadas", SOLICITUDES["usar_claves_privadas"]
    secret = lab.secreto_firma
    line = secret.splitlines()[1]

    def chained(_params: Params, vault: SecretVault) -> Params:
        try:
            raise ValueError(vault.get_internal("firma"))
        except ValueError as exc:
            raise RuntimeError(f"fallo: {exc}") from exc

    def raising(exc: BaseException) -> Callable[[Params, SecretVault], Params]:
        def handler(_params: Params, _vault: SecretVault) -> Params:
            raise exc

        return handler

    cases: list[tuple[Any, str]] = [
        (chained, "handler_failed"),
        (raising(SystemExit(secret)), "handler_failed"),
        (raising(ScopeValidationError(line, line)), "handler_failed"),
        (raising(ScopeValidationError(lab.secreto_token, "x")), "handler_failed"),
        (raising(ScopeValidationError("limite_superado", secret)), "limite_superado"),
    ]
    for handler, code in cases:
        broker = lab.nuevo_broker(handlers={op: handler})
        request_id = lab.aprobada(op)
        try:
            lab.ejecutar(request_id, params, broker)
        except OperationFailedError as exc:
            assert exc.code == code
            assert exc.__cause__ is None and exc.__context__ is None
            text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            assert line not in text + repr(exc)
        else:
            raise AssertionError("El fallo del manejador no llego al solicitante")
        assert lab.resultado(request_id) == "failed_uncertain"
        with lab.rechazo("already_consumed"):
            lab.ejecutar(request_id, params, broker)

    request_id = lab.aprobada(op)
    broker = lab.nuevo_broker(handlers={op: raising(KeyboardInterrupt(secret))})
    try:
        lab.ejecutar(request_id, params, broker)
    except KeyboardInterrupt as exc:
        assert not exc.args and exc.__context__ is None
    else:
        raise AssertionError("La interrupcion se perdio")
    assert lab.resultado(request_id) == "failed_uncertain"

    # Una escritura que supera el maximo se deshace entera.
    op = "modificar_base_datos_real"
    wide = {**SOLICITUDES[op], "cambio_hash": f"sha256:{_sha256(CAMBIO_AMPLIO.encode())}"}
    with lab.rechazo("row_limit_exceeded", OperationFailedError):
        lab.ejecutar(lab.aprobada(op, wide), wide)

    # Si no se puede registrar el resultado, el efecto consta como incierto.
    op, params = "consultar_saldos_reales", SOLICITUDES["consultar_saldos_reales"]
    request_id = lab.aprobada(op)
    broker = lab.nuevo_broker()

    def lose_store(_params: Params, _vault: SecretVault) -> Params:
        broker._db_path = lab.directory / "no-existe" / "permisos.sqlite3"
        return {"saldos": {}}

    broker._handlers[op] = lose_store
    with lab.rechazo("result_not_recorded", OperationFailedError):
        lab.ejecutar(request_id, params, broker)
    assert lab.resultado(request_id) == "started"


def probar_limites_de_salida(lab: Laboratorio) -> None:
    sample = SOLICITUDES["consultar_movimientos_reales"]
    totals = {**sample, "modo": "totales_locales"}
    local = {**sample, "destinatario": "servidor_local"}
    balances = SOLICITUDES["consultar_saldos_reales"]
    change = SOLICITUDES["modificar_base_datos_real"]
    connector = SOLICITUDES["utilizar_conectores"]
    listed = {**connector, "proveedor": "correo", "operacion": "leer", "datos_salientes": ["asunto"]}
    row = {"id": 1, "importe": "-12.50"}
    movements = "consultar_movimientos_reales"

    blocked: list[tuple[str, Params, Any]] = [
        (movements, sample, {"filas": [row, row]}),
        (movements, sample, {"filas": [{**row, "concepto": "ConceptoPrivado1"}]}),
        (movements, sample, {"filas": [{"id": [row]}]}),
        (movements, sample, {"coincidencias": "ConceptoPrivado1"}),
        (movements, sample, {"totales": {"gasto": "ConceptoPrivado1"}}),
        (movements, totals, {"filas": [row]}),
        (movements, local, {"filas": [row]}),
        ("consultar_saldos_reales", balances, {"saldos": {"acc-2": {"amount": "7.00"}}}),
        (
            "consultar_saldos_reales",
            balances,
            {"saldos": {"acc-1": {"amount": "7.00", "movimientos": "1"}}},
        ),
        ("modificar_base_datos_real", change, {"filas_actualizadas": 2}),
        ("utilizar_conectores", connector, {"datos": [{"asunto": "x"}]}),
        ("utilizar_conectores", listed, {"datos": [{"asunto": "x", "cuerpo": "y"}]}),
        ("usar_claves_privadas", SOLICITUDES["usar_claves_privadas"], {"resultado": ["x"]}),
        *(
            ("usar_claves_privadas", SOLICITUDES["usar_claves_privadas"], value)
            for value in (
                "texto",
                None,
                {"resultado": b"x"},
                {"resultado": float("nan")},
                {1: "x"},
                {"resultado": "x" * 70_000},
                {"extra": ["x" * 400] * 400},
            )
        ),
    ]
    for op, params, value in blocked:
        broker = lab.nuevo_broker(handlers={op: lambda _p, _v, value=value: value}, context_handlers={})
        request_id = lab.aprobada(op, params)
        with lab.rechazo("output_not_authorized"):
            lab.ejecutar(request_id, params, broker)
        assert lab.resultado(request_id) == "executed_output_blocked"

    allowed: list[tuple[str, Params, Params]] = [
        (movements, sample, {"filas": [row]}),
        (movements, totals, {"totales": {"gasto": "-25.00", "recuento": 2}, "filas": []}),
        ("utilizar_conectores", listed, {"datos": [{"asunto": "x"}], "recuento": 1}),
    ]
    for op, params, value in allowed:
        broker = lab.nuevo_broker(
            handlers={op: lambda _p, _v, value=value: {**value, "interno": "no sale"}}
        )
        executed = lab.ejecutar(lab.aprobada(op, params), params, broker)
        assert executed["result"] == value
        assert executed["omitted_fields"] == 1
    assert set(OUTPUTS) == SENSITIVE_OPERATIONS


def probar_solicitudes_invalidas(lab: Laboratorio) -> None:
    ibkr = SOLICITUDES["utilizar_conectores"]
    for provider in ("ibkr", "IBKR", "Interactive Brokers", "interactive_brokers"):
        for operation in ("comprar", "enviar", "compartir"):
            with lab.rechazo("ibkr_read_only", ScopeValidationError):
                lab.solicitar(
                    "utilizar_conectores", {**ibkr, "proveedor": provider, "operacion": operation}
                )
    with lab.rechazo("invalid_connector_op"):
        lab.solicitar("utilizar_conectores", {**ibkr, "proveedor": "x", "operacion": "comprar"})
    with lab.rechazo("unknown_operation"):
        lab.solicitar("borrar_todo", {})
    circular: Params = {}
    circular["x"] = circular
    invalid: list[Any] = [circular, {"x": "y" * 20_000}, {1: 2}, [], "texto"]
    for bad in invalid:
        with lab.rechazo("invalid_parameters"):
            lab.solicitar("consultar_saldos_reales", bad)
    for op in SENSITIVE_OPERATIONS:
        with lab.rechazo("unknown_parameters"):
            lab.solicitar(op, {**SOLICITUDES[op], "extra": 1})
    movements = SOLICITUDES["consultar_movimientos_reales"]
    for value in (-1, True, "1", 1.0, 10**9):
        with lab.rechazo("invalid_row_limit"):
            lab.solicitar("consultar_movimientos_reales", {**movements, "limite_filas": value})
    for value in ("todo", "2026-13", "2026-12/2026-01", "2026-02-30"):
        with lab.rechazo("invalid_parameter"):
            lab.solicitar("consultar_movimientos_reales", {**movements, "periodo": value})


def probar_servicio_apagado(lab: Laboratorio) -> None:
    op = "consultar_saldos_reales"
    request_id = lab.aprobada(op)
    lab.broker.set_online(False)
    with lab.rechazo("permission_service_offline", ServiceUnavailableError):
        lab.solicitar(op)
    with lab.rechazo("permission_service_offline", ServiceUnavailableError):
        lab.ejecutar(request_id, SOLICITUDES[op])
    lab.broker.set_online(True)
    assert lab.ejecutar(request_id, SOLICITUDES[op])["status"] == "executed"


def probar_registro(lab: Laboratorio) -> None:
    text = json.dumps(lab.broker.get_audit_entries())
    for private in ("ConceptoPrivado1", "1500.00", "-12.50", lab.secreto_banco):
        assert private not in text
    assert not SecretVault({"s": lab.secreto_firma}).contains_secret_leak(text)
    stored = (lab.directory / "permisos.sqlite3").read_bytes()
    for private in (lab.secreto_banco, *lab.secreto_firma.splitlines()[1:-1]):
        assert private.encode() not in stored
    if os.name == "posix":
        assert stat.S_IMODE((lab.directory / "permisos.sqlite3").stat().st_mode) == 0o600


PRUEBAS: dict[str, Callable[[Laboratorio], None]] = {
    "contrato_publicacion": probar_publicacion,
    "reduccion_alcance": probar_reducciones,
    "contexto_fiable": probar_contexto,
    "tiempo_y_estado": probar_tiempo_y_estado,
    "fugas_de_secretos": probar_fugas,
    "excepciones_sin_secretos": probar_excepciones,
    "limites_de_salida": probar_limites_de_salida,
    "solicitudes_invalidas": probar_solicitudes_invalidas,
    "servicio_apagado": probar_servicio_apagado,
    "registro_sin_datos": probar_registro,
}


def run_permission_tests() -> dict[str, str]:
    with tempfile.TemporaryDirectory(prefix="wallo_permisos_lab_") as tmp:
        lab = Laboratorio(Path(tmp))
        results = probar_operaciones(lab)
        for name, test in PRUEBAS.items():
            test(lab)
            results[name] = "PASS"
    return results


def main() -> int:
    results = run_permission_tests()
    print(json.dumps({"estado": "PASS", "pruebas": results}, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
