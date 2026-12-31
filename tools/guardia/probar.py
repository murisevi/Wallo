#!/usr/bin/env python3
"""Ensayo completo de la Fase 1 (T1.1–T1.8) sobre repositorios desechables.

Cubre todos los casos de la tabla de salida de Fase 1 del plan:
1. Cambio limpio con aprobacion: solo llega al destino el identificador aprobado.
2. Tarjeta, IBAN, nombre compuesto con acentos/mayusculas, localidad de 1 palabra,
   correo, clave privada, nombre de fichero y metadatos de autor/mensaje: cada caso
   se rechaza por su regla y NINGUN marcador aparece en stdout, stderr o informes.
3. Caso N1/P3: 3 commits en privado y 1 en publico; un dato introducido en C2 y
   retirado en C3 sigue siendo revisado (2 commits exactos) y bloqueado al publicar
   en publico, dejando el receptor intacto. Incluye tambien commit de fusion.
4. Averia de control (exit 3) diferenciada de deteccion (exit 2) y autorizacion (exit 4):
   falta Gitleaks, checksum alterado, modo desconocido, lista privada ausente/vacia/
   caducada/truncada/otra version/recuento insuficiente, historial superficial (shallow),
   intento de publish-check sin lista privada.
5. Rechazo de autorizacion (exit 4): identidad de desarrollo sin permiso en el receptor,
   rama o etiqueta no permitida, borrado prohibido, cambio de candidato/referencia/base
   tras la aprobacion.
6. T1.8 procedencia: alterar statement.xml o anadir binario/imagen sin procedencia
   exige nueva revision; documentacion de limitaciones separada de la aprobacion.
7. T1.5 inventario y aislamiento: copia renombrada detectada aunque desaparezca la ruta
   original; clon aislado de publicacion sin objeto alcanzable; trabajo legitimo
   conservado; distincion explicita entre 'aislado' y 'eliminado'.
8. T1.2 ganchos externos preservando previos y compatibilidad con dos sesiones de
   desarrollo simultaneas sin permisos sensibles de Wallo.
9. T1.7 simulacion de CI: rango intermedio, historial incompleto y revision programada
   que cubre tambien ramas distintas de main y etiquetas. Con los pasos reales de ci.yml
   sin modificar, un PR no puede autorizar sus propios archivos, IBAN, tarjetas, dominios
   ni correos de servicio o de autor (proteger .github/ y tools/guardia/ corresponde a
   reglas de GitHub).
10. Regresiones: contenido exclusivo de una fusion, destino sustituido, aprobacion de un solo
    uso con el broker real, rutas ocultas, limites de la lista, binarios en el inventario,
    choque de ganchos, instalacion verificada de Gitleaks y rechazos de los propios archivos.

Todo ocurre en un directorio temporal con su propio HOME. Los marcadores se generan en
memoria: ningun valor completo aparece escrito en este archivo.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from itertools import takewhile
from pathlib import Path
from typing import Any
from unittest import mock

from tools.guardia import guard
from tools.guardia.aprobacion import PUBLISH_OPERATION, BrokerApproval
from tools.guardia.cargar_nombres import (
    LIST_VERSION,
    MAX_NGRAM,
    PrivateListError,
    build_private_list,
    generate_key_bytes,
    load_and_verify_private_list,
    write_key_file,
    write_private_list,
)
from tools.guardia.guard import (
    EXIT_ACCEPTED,
    EXIT_AUTH_ERROR,
    EXIT_CONTROL_ERROR,
    EXIT_DETECTION,
    ControlError,
    GuardReport,
    load_provenance,
    run_guard,
    scan_blob,
    sha256_bytes,
    sha256_file,
)
from tools.guardia.instalar_ganchos import HookCollisionError, install_hooks
from tools.guardia.instalar_gitleaks import install as install_gitleaks
from tools.guardia.inventario_restos import inventory_repository, isolate_publish_copy
from tools.guardia.publicar import (
    ApprovalConsumer,
    DeliveryFailed,
    DestinationPolicy,
    PublishPlan,
    approval_scope,
    execute_approved_publish,
    prepare_and_inspect,
)
from tools.permisos.broker import PermissionBroker, PermissionErrorBase, RequesterContext

REPO_ROOT = Path(__file__).resolve().parents[2]
PROVENANCE_PATH = REPO_ROOT / "tools" / "guardia" / "procedencia.json"
REAL_LOCK_PATH = REPO_ROOT / "tools" / "guardia" / "gitleaks.lock.json"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"
LOCK_VERSION = "8.24.2"
MAIN = "refs/heads/main"


def _synthetic_iban(bban: str, country: str = "ES") -> str:
    """IBAN inventado con digitos de control validos."""
    check = 98 - int("".join(str(int(ch, 36)) for ch in f"{bban}{country}00")) % 97
    return f"{country}{check:02d}{bban}"


def _synthetic_card(prefix: str) -> str:
    """Tarjeta inventada con digito de Luhn valido."""
    for digit in "0123456789":
        if guard._valid_luhn(prefix + digit):
            return prefix + digit
    raise AssertionError("prefijo no valido")


# Marcadores sinteticos construidos en memoria (nunca datos reales)
M_IBAN = _synthetic_iban("6621" + "0004" * 4)
M_CARD = _synthetic_card("4" + "012" * 4 + "34")
M_LOCALITY = "VillanuevaSintetica"
M_COMPOUND_NAME = "José María Valenzuela"
M_EMAIL = "titular.sintetico" + "@" + "dominio-privado-ficticio.es"
M_IDENTIFIER = "CUENTA-PRIV-9001"
M_LONG_NAME = "Ana de la Fuente y de los Santos Inventada"  # 9 palabras
M_PRIVKEY = (
    "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEowIBAAKCAQEAsintetico\n-----END RSA " + "PRIVATE KEY-----"
)
M_GITLEAKS_MARKER = "SYNTH_GITLEAKS_ONLY_" + "SECRET_9988776655"

ALL_MARKERS = [
    M_IBAN,
    M_CARD,
    M_LOCALITY,
    M_LOCALITY.lower(),
    M_COMPOUND_NAME,
    "jose maria valenzuela",
    M_EMAIL,
    M_IDENTIFIER,
    M_LONG_NAME,
    "MIIEowIBAAKCAQEAsintetico",
    M_GITLEAKS_MARKER,
]


def _assert_no_marker_leaked(payload: Any, label: str) -> None:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    folded = text.casefold()
    for marker in ALL_MARKERS:
        if marker.casefold() in folded:
            raise AssertionError(f"FUGA DE MARCADOR en {label}!")


def _make_stub_gitleaks(directory: Path) -> tuple[Path, str]:
    """Crea un binario verificable de prueba que emula el contrato CLI de Gitleaks."""
    script = directory / "gitleaks_stub"
    code = f"""#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
if args and args[0] == "version":
    print("v{LOCK_VERSION}")
    sys.exit(0)
if args and args[0] == "detect":
    src = pathlib.Path(args[args.index("--source") + 1])
    rep = pathlib.Path(args[args.index("--report-path") + 1])
    if any(name.startswith("GITLEAKS") for name in os.environ) or os.listdir("."):
        sys.exit(1)  # entorno o directorio heredados del candidato
    findings = []
    for f in sorted(src.rglob("*")):
        if not f.is_file():
            continue
        content = f.read_text(encoding="utf-8", errors="ignore")
        if "{M_GITLEAKS_MARKER}" in content or "BEGIN RSA " + "PRIVATE KEY" in content:
            findings.append({{"RuleID": "stub-secret-rule", "File": str(f)}})
    rep.write_text(json.dumps(findings), encoding="utf-8")
    sys.exit(int(args[args.index("--exit-code") + 1]) if findings else 0)
sys.exit(2)
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(0o755)
    return script, sha256_file(script)


def _make_gitleaks_lock(path: Path, bin_sha: str, archive_sha: str = "0" * 64) -> Path:
    base = f"https://github.com/gitleaks/gitleaks/releases/download/v{LOCK_VERSION}"
    releases = {
        key: {
            "url": f"{base}/gitleaks_{LOCK_VERSION}_{key}.tar.gz",
            "archive_sha256": archive_sha,
            "binary_sha256": bin_sha,
        }
        for key in ("linux_x64", "linux_arm64")
    }
    path.write_text(json.dumps({"version": LOCK_VERSION, "releases": releases}), encoding="utf-8")
    return path


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=merged_env,
        check=True,
    )
    return proc.stdout.strip()


def _run_git(repo: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    """Como lo ejecutaria un usuario: con sus ganchos y sin exigir que termine bien."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=False
    )


def _clone(source: Path, dest: Path, *args: str) -> None:
    _git(source, "clone", "--quiet", *args, f"file://{source}", str(dest))


def _init_work_repo(path: Path, *, email: str = "dev@users.noreply.github.com") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Dev Sintetico")
    _git(path, "config", "user.email", email)
    return path


def _init_bare_remote(path: Path, *, enforce_identity_token: str | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "--bare", "-b", "main")
    if enforce_identity_token:
        hook = path / "hooks" / "pre-receive"
        hook.write_text(
            f"""#!/usr/bin/env bash
set -euo pipefail
if [ "${{WALLO_PUBLISHER_TOKEN:-}}" != "{enforce_identity_token}" ]; then
  echo "ERROR: authorization denied for development identity" >&2
  exit 1
fi
while read -r oldrev newrev refname; do
  if [ "$refname" != "refs/heads/main" ]; then
    echo "ERROR: ref not allowed on public receiver" >&2
    exit 1
  fi
  if [ "$newrev" = "0000000000000000000000000000000000000000" ]; then
    echo "ERROR: delete forbidden on public receiver" >&2
    exit 1
  fi
done
""",
            encoding="utf-8",
        )
        hook.chmod(0o755)
    return path


def _commit_file(
    repo: Path, rel_path: str, content: str | bytes, message: str
) -> str:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        target.write_bytes(content)
    else:
        target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


CONTROLS = {
    "localidades": [M_LOCALITY],
    "nombres_compuestos": [M_COMPOUND_NAME],
    "correos": [M_EMAIL],
}


def _build_private_list_fixture(tmp: Path) -> tuple[Path, Path]:
    key = generate_key_bytes()
    key_path = tmp / "private.key"
    list_path = tmp / "private_list.json"
    write_key_file(key_path, key)
    manifest = build_private_list(
        key,
        {
            "nombres_compuestos": [M_COMPOUND_NAME, M_LONG_NAME],
            "localidades": [M_LOCALITY],
            "correos": [M_EMAIL],
            "identificadores": [M_IDENTIFIER],
        },
        control_samples=CONTROLS,
    )
    assert manifest["counts"]["localidades"] == 1
    assert manifest["counts"]["nombres_compuestos"] == 2
    assert manifest["counts"]["correos"] == 1
    write_private_list(list_path, manifest)
    return list_path, key_path


def _expect_list_error(code: str, action: Callable[[], object]) -> None:
    try:
        action()
    except PrivateListError as exc:
        assert exc.code == code, exc.code
        _assert_no_marker_leaked(str(exc), f"lista:{code}")
        return
    raise AssertionError(f"Se esperaba {code}")


@dataclass
class Lab:
    """Laboratorio desechable con guardia, lista privada y broker reales y receptores locales."""

    tmp: Path
    gitleaks_lock: Path
    list_path: Path
    key_path: Path
    gitleaks_bin: Path

    @property
    def controls(self) -> dict[str, Path]:
        return {
            "provenance_path": PROVENANCE_PATH,
            "gitleaks_lock_path": self.gitleaks_lock,
            "private_list_path": self.list_path,
            "private_key_path": self.key_path,
        }

    def guard(self, repo: Path, mode: str = "pre-push", **kwargs: Any) -> GuardReport:
        report = run_guard(mode=mode, repo=repo, **{**self.controls, **kwargs})
        _assert_no_marker_leaked(report.to_dict(), f"guardia:{mode}")
        return report

    def prepare(
        self,
        repo: Path,
        policy: DestinationPolicy,
        candidate: str = "HEAD",
        ref: str = MAIN,
        **kwargs: Any,
    ) -> tuple[int, dict[str, Any], PublishPlan | None]:
        code, details, plan = prepare_and_inspect(
            source_repo=repo,
            candidate_ref=candidate,
            policy=policy,
            target_ref=ref,
            **{**self.controls, **kwargs},
        )
        _assert_no_marker_leaked(details, "publicador:revision")
        return code, details, plan

    def plan(self, repo: Path, policy: DestinationPolicy) -> PublishPlan:
        code, details, plan = self.prepare(repo, policy)
        assert code == EXIT_ACCEPTED and plan is not None, details
        return plan

    def publish(
        self,
        repo: Path,
        policy: DestinationPolicy,
        plan: PublishPlan,
        consume: ApprovalConsumer | None,
        env: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        return execute_approved_publish(
            source_repo=repo,
            policy=policy,
            plan=plan,
            consume_approval=consume,
            publisher_env=env,
            **self.controls,
        )


class OwnerDesk:
    """Ejecutor con el broker real y una clave de propietario generada en memoria."""

    def __init__(self, tmp: Path) -> None:
        self.now = datetime.now(timezone.utc)
        self.owner_key = secrets.token_bytes(32)
        self.approval = BrokerApproval()
        self.broker = PermissionBroker(
            tmp / f"permisos_{secrets.token_hex(4)}.sqlite3",
            self.owner_key,
            handlers={PUBLISH_OPERATION: self.approval.handler},
            clock=lambda: self.now,
        )
        self.requester = RequesterContext("agente-1", "hilo-1", "sesion-1")

    def request(self, plan: PublishPlan, *, approve: bool = True, ttl: int = 600) -> str:
        request = self.broker.request_operation(
            requester=self.requester,
            operation=PUBLISH_OPERATION,
            environment="laboratorio",
            holder="propietario",
            resource=plan.destination_name,
            parameters=approval_scope(plan),
            output_recipient="hilo-1",
            ttl_seconds=ttl,
        )
        if approve:
            self.decide(request["request_id"], "approve")
        return str(request["request_id"])

    def decide(self, request_id: str, decision: str) -> None:
        self.broker.owner_decide(
            request_id=request_id,
            owner_key_candidate=self.owner_key,
            approver="propietario",
            decision=decision,
        )

    def consumer(self, request_id: str) -> ApprovalConsumer:
        return self.approval.consumer(
            self.broker, request_id=request_id, requester=self.requester
        )

    def outcome(self, request_id: str) -> tuple[str, str | None]:
        result = self.broker.request_outcome(request_id=request_id, requester=self.requester)
        return result["status"], result["result_code"]


def _public(url: Path | str, name: str = "publico") -> DestinationPolicy:
    return DestinationPolicy(name=name, url=str(url), is_public=True, allowed_refs=(MAIN,))


def _head(repo: Path) -> str | None:
    """Commit actual de main en un receptor, o None si aun no existe."""
    return _git(repo, "for-each-ref", "--format=%(objectname)", MAIN) or None


def _classes(report: GuardReport) -> set[str]:
    return {finding.clase for finding in report.hallazgos}


def _control_code(report: GuardReport) -> str:
    assert report.codigo_salida == EXIT_CONTROL_ERROR, report.to_dict()
    return report.errores_control[0]["code"]


# ── T1.3 ──


def check_private_list(lab: Lab) -> None:
    list_path, key_path = lab.list_path, lab.key_path
    matcher = load_and_verify_private_list(list_path, key_path)
    assert "localidades" in matcher.match_text(f"visita a {M_LOCALITY.upper()} hoy")
    assert "nombres_compuestos" in matcher.match_text("Titular: JOSE MARIA VALENZUELA")
    assert "correos" in matcher.match_text(f"Contacto {M_EMAIL.upper()}")
    assert matcher.match_text("texto limpio sin coincidencias 12345") == []

    bad_cases: dict[str, Callable[[Path], object]] = {
        "ausente": lambda p: p.unlink(),
        "vacia": lambda p: p.write_text("", encoding="utf-8"),
        "truncada": lambda p: p.write_text(p.read_text()[:40], encoding="utf-8"),
        "caducada": lambda p: _write_expired(p, key_path),
        "otra_version": lambda p: _mutate_json(p, lambda d: d.__setitem__("version", 99)),
        "version_anterior": lambda p: _mutate_json(
            p, lambda d: d.__setitem__("version", LIST_VERSION - 1)
        ),
        "recuento_insuficiente": lambda p: _write_low_count(p, key_path),
        # Una lista firmada no puede rebajar sus minimos ni prescindir de los controles.
        "minimo_rebajado": lambda p: _write_low_count(p, key_path, lower_minimum=True),
        "sin_controles": lambda p: _resign(p, key_path, lambda d: d.update(control_samples={})),
    }
    for bad_case, mutator in bad_cases.items():
        bad_list = lab.tmp / f"bad_{bad_case}.json"
        shutil.copyfile(list_path, bad_list)
        mutator(bad_list)
        try:
            load_and_verify_private_list(bad_list, key_path)
        except PrivateListError as exc:
            _assert_no_marker_leaked(str(exc), f"T1.3:{bad_case}")
        else:
            raise AssertionError(f"Lista {bad_case} debio fallar")


def check_private_list_limits(lab: Lab) -> None:
    matcher = load_and_verify_private_list(lab.list_path, lab.key_path)
    # Entradas largas, identificadores con otros separadores y caracteres invisibles
    assert matcher.match_text(f"Firmado: {M_LONG_NAME.upper()}.") == ["nombres_compuestos"]
    for variant in (
        f"({M_IDENTIFIER}).",
        M_IDENTIFIER.replace("-", " "),
        M_IDENTIFIER.replace("-", "_"),
    ):
        assert matcher.match_text(f"ref {variant} fin") == ["identificadores"], variant
    for invisible in ("\u200b", "\u00ad", "\u2060"):
        hidden = M_LOCALITY[:6] + invisible + M_LOCALITY[6:]
        assert matcher.match_text(hidden) == ["localidades"]
    assert matcher.match_text("Jose\x07Maria\x00Valenzuela") == ["nombres_compuestos"]

    key = generate_key_bytes()

    def build(extra: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        return build_private_list(
            key, {**CONTROLS, **(extra or {})}, **{"control_samples": CONTROLS, **kwargs}
        )

    longest = " ".join(f"palabra{n}" for n in range(MAX_NGRAM))
    assert build({"identificadores": [longest]})["max_ngram"] == MAX_NGRAM
    _expect_list_error("entry_too_long", lambda: build({"identificadores": [longest + " mas"]}))
    _expect_list_error("invalid_class", lambda: build({"localidad": [M_LOCALITY]}))
    _expect_list_error("control_sample_missing", lambda: build(control_samples=None))
    _expect_list_error(
        "control_sample_missing",
        lambda: build(control_samples={**CONTROLS, "localidades": ["OtraSintetica"]}),
    )
    assert build(min_counts={"localidades": 0})["min_counts"]["localidades"] == 1
    assert build({"correos": [M_EMAIL, "sin-arroba"]})["discarded"]["correos"] == 1


# ── T1.1 y T1.6 ──


def check_clean_publish(lab: Lab) -> None:
    pub_token = secrets.token_hex(16)
    pub_env = {"WALLO_PUBLISHER_TOKEN": pub_token}
    priv_remote = _init_bare_remote(lab.tmp / "remote_privado.git")
    pub_remote = _init_bare_remote(
        lab.tmp / "remote_publico.git", enforce_identity_token=pub_token
    )
    work = _init_work_repo(lab.tmp / "work_repo")
    c1 = _commit_file(work, "app.py", "print('hola wallo')\n", "feat: commit base limpio")

    # Identidad de desarrollo sin credenciales de publicador es rechazada por autorizacion
    direct_push = _run_git(work, dict(os.environ), "push", str(pub_remote), f"main:{MAIN}")
    assert direct_push.returncode != 0
    assert "authorization denied" in direct_push.stderr

    pub_policy = _public(pub_remote)
    priv_policy = DestinationPolicy("privado", str(priv_remote), False, (MAIN,))
    for policy, remote in ((priv_policy, priv_remote), (pub_policy, pub_remote)):
        desk = OwnerDesk(lab.tmp)
        plan = lab.plan(work, policy)
        request_id = desk.request(plan, approve=False)

        # Solicitar no basta: hasta que el propietario aprueba, el receptor queda intacto
        code, details = lab.publish(work, policy, plan, desk.consumer(request_id), pub_env)
        assert code == EXIT_AUTH_ERROR and details["motivo"] == "approval_denied", details
        assert _head(remote) is None

        desk.decide(request_id, "approve")
        code, details = lab.publish(work, policy, plan, desk.consumer(request_id), pub_env)
        assert code == EXIT_ACCEPTED, details
        assert details["sha_final_receptor"] == c1 == _head(remote)
        assert {name: details[name] for name in approval_scope(plan)} == approval_scope(plan)
        assert desk.outcome(request_id) == ("consumed", "executed")
        assert _git(remote, "for-each-ref", "--format=%(refname)") == MAIN

    # N1/P3: 3 commits en privado, 1 en publico; dato en C2 retirado en C3
    c2 = _commit_file(work, "nota.txt", f"Temporal {M_IBAN}\n", "feat: dato temporal")
    c3 = _commit_file(work, "nota.txt", "Texto completamente limpio\n", "fix: retirar dato")
    _git(work, "push", str(priv_remote), f"main:{MAIN}")
    assert _head(priv_remote) == c3 and _head(pub_remote) == c1

    # Debe contar EXACTAMENTE 2 commits (C2, C3) aunque el privado ya los conozca, y BLOQUEAR
    code, details, no_plan = lab.prepare(work, pub_policy, c3)
    assert code == EXIT_DETECTION and no_plan is None, details
    assert details["commits_pendientes_recuento"] == 2, details
    assert set(details["commits_pendientes"]) == {c2, c3}
    assert _head(pub_remote) == c1


def check_merges(lab: Lab) -> None:
    # Fusion con dato oculto en rama secundaria
    repo = _init_work_repo(lab.tmp / "work_merge")
    base = _commit_file(repo, "a.txt", "base\n", "chore: base")
    remote = _init_bare_remote(lab.tmp / "pub_merge.git")
    _git(repo, "push", str(remote), f"main:{MAIN}")
    _git(repo, "checkout", "-b", "rama-oculta")
    _commit_file(repo, "b.txt", f"Secreto {M_CARD}\n", "feat: rama")
    _commit_file(repo, "b.txt", "limpio\n", "fix: limpia rama")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "rama-oculta", "-m", "merge rama")
    code, details, _ = lab.prepare(repo, _public(remote))
    assert code == EXIT_DETECTION and details["commits_pendientes_recuento"] == 3
    assert _head(remote) == base

    # Dato que solo existe en la propia fusion y se retira en el commit siguiente
    only = _init_work_repo(lab.tmp / "work_merge_only")
    base = _commit_file(only, "a.txt", "base\n", "chore: base")
    remote = _init_bare_remote(lab.tmp / "pub_merge_only.git")
    _git(only, "push", str(remote), f"main:{MAIN}")
    _git(only, "checkout", "-b", "lateral")
    _commit_file(only, "b.txt", "limpio\n", "feat: lateral")
    _git(only, "checkout", "main")
    _git(only, "merge", "--no-ff", "--no-commit", "lateral")
    _commit_file(only, "oculto.txt", f"Cuenta {M_IBAN}\n", "merge lateral")
    assert len(_git(only, "rev-list", "--parents", "-1", "HEAD").split()) == 3
    _git(only, "rm", "-q", "oculto.txt")
    _git(only, "commit", "-m", "fix: retirar")
    code, details, no_plan = lab.prepare(only, _public(remote))
    assert code == EXIT_DETECTION and no_plan is None, details
    assert _head(remote) == base
    for mode in ("pre-push", "ci"):
        report = lab.guard(only, mode, base=base, scan_final_tree=True)
        assert report.codigo_salida == EXIT_DETECTION and _classes(report) == {"iban"}

    # Si la enumeracion volviera a omitir algo, es una averia y no una aceptacion
    listing = guard._commit_entries

    def omits_file(target: Path, sha: str) -> list[guard.TreeEntry]:
        return [entry for entry in listing(target, sha) if entry.path != "oculto.txt"]

    with mock.patch.object(guard, "_commit_entries", omits_file):
        assert _control_code(lab.guard(only, base=base)) == "incomplete_blob_review"


def check_incomplete_history(lab: Lab) -> None:
    repo = _init_work_repo(lab.tmp / "hist")
    hidden = _commit_file(repo, "a.txt", f"Cuenta {M_IBAN}\n", "feat: dato")
    _commit_file(repo, "a.txt", "limpio\n", "fix: retirar")
    head = _commit_file(repo, "b.txt", "limpio\n", "feat: mas")

    shallow = lab.tmp / "shallow_clone"
    _clone(repo, shallow, "--depth", "1")
    assert _control_code(lab.guard(shallow)) == "incomplete_history"
    remote = _init_bare_remote(lab.tmp / "pub_shallow.git")
    code, details, _ = lab.prepare(shallow, _public(remote))
    assert code == EXIT_CONTROL_ERROR and details["motivo"] == "incomplete_history"

    # Clon parcial: faltan contenidos y no se descargan a escondidas
    _git(repo, "config", "uploadpack.allowFilter", "true")
    partial = lab.tmp / "partial_clone"
    _clone(repo, partial, "--no-checkout", "--filter=blob:none")
    assert lab.guard(partial).codigo_salida == EXIT_CONTROL_ERROR

    # Una sustitucion o un injerto locales no ocultan el historial que se enviaria
    orphan = _git(repo, "commit-tree", f"{head}^{{tree}}", "-m", "sustituto")
    _git(repo, "replace", head, orphan)
    assert hidden not in _git(repo, "rev-list", "HEAD")
    assert _classes(lab.guard(repo)) == {"iban"}
    _git(repo, "replace", "-d", head)
    grafts = repo / ".git" / "info" / "grafts"
    grafts.parent.mkdir(exist_ok=True)
    grafts.write_text(f"{head}\n", encoding="utf-8")
    assert hidden not in _git(repo, "rev-list", "HEAD")
    assert _classes(lab.guard(repo)) == {"iban"}


# ── T1.2 ──


def check_detection(lab: Lab) -> None:
    cases = [
        ("iban", "file_iban.txt", f"Cuenta {M_IBAN}\n", "iban"),
        ("tarjeta", "file_card.txt", f"Pago {M_CARD}\n", "tarjeta"),
        ("localidad", "file_loc.txt", f"Ciudad {M_LOCALITY}\n", "lista_privada:localidades"),
        ("nombre", "file_name.txt", f"Persona {M_COMPOUND_NAME}\n", "lista_privada:nombres_compuestos"),
        ("correo", "file_mail.txt", f"Mail {M_EMAIL}\n", "correo_personal"),
        ("clave", "file_key.txt", M_PRIVKEY + "\n", "clave_privada"),
        ("gitleaks_solo", "file_gl.txt", f"x = '{M_GITLEAKS_MARKER}'\n", "gitleaks"),
        ("nombre_archivo", f"docs_{M_LOCALITY}.txt", "contenido limpio\n", "lista_privada:localidades"),
        ("oculto", ".env", "limpio\n", "ruta_prohibida"),
        ("ruta_no_utf8", os.fsdecode(b"nota_\xff.txt"), "limpio\n", "formato_sin_revisar"),
    ]
    for label, fname, content, expected_class in cases:
        repo = _init_work_repo(lab.tmp / f"case_{label}")
        _commit_file(repo, fname, content, f"test: {label}")
        report = lab.guard(repo)
        assert report.codigo_salida == EXIT_DETECTION, (label, report.to_dict())
        assert report.estado == "deteccion"
        assert expected_class in _classes(report), (label, report.hallazgos)

    # Metadatos de autor y mensaje de commit
    meta = _init_work_repo(lab.tmp / "case_meta", email=M_EMAIL)
    _commit_file(meta, "ok.txt", "limpio\n", f"feat: cambio en {M_LOCALITY}")
    report = lab.guard(meta, require_anonymous_email=True)
    assert report.codigo_salida == EXIT_DETECTION
    assert any(finding.alcance == "metadatos" for finding in report.hallazgos)

    # Direcciones exactas de servicio en metadatos (fusion web, Dependabot, Co-Authored-By).
    # Se construyen en memoria para que este propio archivo pase limpio la guardia.
    at = "@"
    gh_noreply = f"noreply{at}github.com"
    ant_noreply = f"noreply{at}anthropic.com"
    dep_bot = f"49699333+dependabot[bot]{at}users.noreply.github.com"
    service_cases = [
        (
            "github_web_merge",
            "GitHub",
            gh_noreply,
            "Merge pull request #1 from wallo/limpio",
        ),
        (
            "dependabot",
            "dependabot[bot]",
            dep_bot,
            f"chore(deps): bump example\n\nSigned-off-by: dependabot[bot] <support{at}github.com>",
        ),
        (
            "coauthored_service",
            "Dev",
            f"dev{at}users.noreply.github.com",
            f"feat: cambio limpio\n\nCo-Authored-By: Asistente <{ant_noreply}>",
        ),
    ]
    for label, actor, actor_email, msg in service_cases:
        svc_repo = _init_work_repo(lab.tmp / f"case_svc_{label}", email=actor_email)
        _git(svc_repo, "config", "user.name", actor)
        _commit_file(svc_repo, "ok.txt", "limpio\n", msg)
        svc_report = lab.guard(svc_repo, require_anonymous_email=True)
        assert svc_report.codigo_salida == EXIT_ACCEPTED, (label, svc_report.to_dict())

    # La lista exacta NO abre dominios enteros ni permite esas direcciones en contenido de codigo
    for bad_label, bad_email in (
        ("github_personal", f"persona{at}github.com"),
        ("anthropic_personal", f"persona{at}anthropic.com"),
        ("gmail_personal", f"alguien{at}gmail.com"),
    ):
        bad_repo = _init_work_repo(lab.tmp / f"case_bad_{bad_label}", email=bad_email)
        _commit_file(bad_repo, "ok.txt", "limpio\n", "feat: cambio")
        bad_report = lab.guard(bad_repo, require_anonymous_email=True)
        assert bad_report.codigo_salida == EXIT_DETECTION, (bad_label, bad_report.to_dict())
        assert any(f.alcance == "metadatos" for f in bad_report.hallazgos), bad_label

    content_svc = _init_work_repo(lab.tmp / "case_svc_in_content")
    _commit_file(content_svc, "contacto.txt", f"Soporte {gh_noreply}\n", "docs: contacto")
    content_report = lab.guard(content_svc)
    assert content_report.codigo_salida == EXIT_DETECTION, content_report.to_dict()
    assert "correo_personal" in _classes(content_report)

    # El correo de autor ya publicado se acepta en metadatos, no en archivos ni en nombres
    # de rama, y nunca donde se exige uno anonimo
    published = lab.tmp / "procedencia_autor.json"
    shutil.copyfile(PROVENANCE_PATH, published)
    _mutate_json(
        published,
        lambda data: data["correos_autor_publicados"]["huellas_sha256"].append(
            sha256_bytes(M_EMAIL.encode())
        ),
    )
    reduced: dict[str, Any] = {"private_list_path": None, "private_key_path": None}

    def as_author(repo: Path, **kwargs: Any) -> set[str]:
        return _classes(lab.guard(repo, "ci", provenance_path=published, **reduced, **kwargs))

    author = _init_work_repo(lab.tmp / "case_autor", email=M_EMAIL)
    _commit_file(author, "ok.txt", "limpio\n", f"feat: x\n\nSigned-off-by: Dev <{M_EMAIL}>")
    assert _classes(lab.guard(author, "ci", **reduced)) == {"correo_personal"}
    assert as_author(author) == set()
    assert as_author(author, require_anonymous_email=True) == {"metadatos_autor"}
    _git(author, "branch", M_EMAIL)
    assert as_author(author, ref_prefixes=["refs/heads/"]) == {"correo_personal"}
    _commit_file(author, "ok.txt", "limpio\n\n", f"feat: y\n\nCo-Authored-By: Otro <otra{at}gmail.com>")
    assert as_author(author) == {"correo_personal"}
    for label, other in (("apostrofo", f"otra'{M_EMAIL}"), ("idn", f"{M_EMAIL}.\u4e2d\u56fd")):
        longer = _init_work_repo(lab.tmp / f"case_autor_{label}", email=other)
        _commit_file(longer, "ok.txt", "limpio\n", "feat: x")
        assert as_author(longer) == {"correo_personal"}, label
    in_file = _init_work_repo(lab.tmp / "case_autor_en_archivo")
    _commit_file(in_file, "contacto.txt", f"Soporte {M_EMAIL}\n", "docs: contacto")
    assert as_author(in_file) == {"correo_personal"}

    # Vale la direccion completa como campo o en una firma sencilla, y en ningun otro sitio
    provenance = load_provenance(published)
    anonymous = f"dev{at}example.com"

    def metadata(field: str, message: str = "feat: x") -> set[str]:
        found = guard.scan_commit_metadata(
            "0" * 40, "Dev", field, "Dev", field, message, provenance, None
        )
        return {finding.clase for finding in found}

    for exact in (M_EMAIL, f"support{at}github.com"):
        assert metadata(exact) == set()
        for key, name in (("Signed-off-by", "dependabot[bot]"), ("Co-Authored-By", "Dev 5.6")):
            assert metadata(anonymous, f"feat: x\n\n{key}: {name} <{exact}>") == set()
        for text in (
            f"segun {exact}",
            f"<{exact}>",
            f"Reviewed-by: Dev <{exact}>",
            f"Signed-off-by: <{exact}>",
            f"Signed-off-by: Dev <{exact}> y otra",
            f" Signed-off-by: Dev <{exact}>",
            f'Signed-off-by: "Dev <{exact}>"{at}otra.es',
            f'Signed-off-by: "Dev" <{exact}>',
        ):
            assert metadata(anonymous, f"feat: x\n\n{text}") == {"correo_personal"}, text[:15]
        for other in (
            f"otra'{exact}",
            f"otra!{exact}",
            f"otra . {exact}",
            f"otra+{exact}",
            f'"otra"{exact}',
            f'"otra <{exact}>"{at}otra.es',
            f"{exact}.\u4e2d\u56fd",
            f"{exact}\u3002\u4e2d\u56fd",
            f"{exact}.xn--fiqs8s",
            f"{exact}{at}otra.es",
            exact.upper(),
            f"jos\u00e9+{at}otra.es",
            f"dev{at}users.noreply.github.com\u00fan.es",
            f"dev{at}x.example.com\u00fan.es",
        ):
            assert metadata(other) == {"correo_personal"}, ascii(other)
            signed = f"feat: x\n\nSigned-off-by: Dev <{other}>"
            assert metadata(anonymous, signed) == {"correo_personal"}, ascii(other)
        # Una etiqueta anotada no tiene excepciones
        tag = f"v1\nDev <{exact}> 0 +0000\nversion\n\nSigned-off-by: Dev <{exact}>"
        tagged = guard.scan_text_generic(tag, "GIT_METADATA", "metadatos", "ref", provenance)
        assert {finding.clase for finding in tagged} == {"correo_personal"}

    # Un submodulo apunta a contenido que esta revision no puede leer
    linked = _init_work_repo(lab.tmp / "case_submodulo")
    head = _commit_file(linked, "ok.txt", "limpio\n", "feat: base")
    _git(linked, "update-index", "--add", "--cacheinfo", f"160000,{head},externo")
    _git(linked, "commit", "-m", "feat: submodulo")
    assert "formato_sin_revisar" in _classes(lab.guard(linked))


def check_paths(_lab: Lab) -> None:
    provenance = load_provenance(PROVENANCE_PATH)

    def classes(path: str, content: bytes = b"limpio\n") -> set[str]:
        return {finding.clase for finding in scan_blob(path, content, provenance, None)}

    for path in (
        ".env",
        "./.env",
        ".env.local",
        "Backend/.ENV",
        "Backend\\.env",
        "Backend/ .env",
        "Backend/.e\u200bnv",
        "docs/seguridad/.env.example",
        "Backend/keys/.env.example",
        "frontend/AGENTS.md",
        ".ssh/id_ed25519",
    ):
        assert "ruta_prohibida" in classes(path), path
    for path in (
        ".env.example",
        ".env.demo.example",
        ".github/workflows/ci.yml",
        ".gitignore",
        "env",
    ):
        assert classes(path) == set(), path
    # La extension de un archivo oculto tambien cuenta
    for path in (".pem", "copias/.sqlite3", ".dump", "datos.CSV"):
        assert classes(path) == {"binario_o_datos_no_autorizados"}, path

    # Una autorizacion cubre la ruta exacta, no otra que se normalice igual
    approved = "Backend/tests/investments/fixtures/statement.xml"
    content = (REPO_ROOT / approved).read_bytes()
    assert classes(approved, content) == set()
    for other in (approved.replace("/", "\\"), f".{approved}", f"copia/{approved}"):
        assert classes(other, content) == {"binario_o_datos_no_autorizados"}, other

    # Los numeros de ejemplo se autorizan por valor y archivo exactos, no en otras pruebas
    # ni en el nombre de un archivo
    sample = _synthetic_iban("21000418450200051332")
    iban_file = "Backend/tests/banking/test_banking_service.py"
    assert classes(iban_file, sample.encode()) == set()
    card = "4" + "1" * 15
    card_file = "Backend/tests/categories/test_what_leaves.py"
    spaced = " ".join(card[i : i + 4] for i in range(0, 16, 4))
    for text in (card, spaced, spaced.replace(" ", "-")):
        assert classes(card_file, text.encode()) == set(), text
    for value, own_file, expected in ((sample, iban_file, "iban"), (card, card_file, "tarjeta")):
        for path in (
            "Backend/tests/x/test_x.py",
            "Backend/tests/recurring_charges/test_router.py",
            "Backend/scripts/perf/seed.py",
            "Backend/app/categories/text_cleaner.py",
            "Backend/app/x.py",
            f"{own_file}.txt",
            f".{own_file}",
        ):
            assert classes(path, value.encode()) == {expected}, path
        assert classes(f"Backend/tests/categories/{value}.py") == {expected}

    # Una tarjeta de ejemplo junto a otras cifras avisa: podrian ser parte de otra tarjeta
    irregular = f"{M_CARD[:4]} {M_CARD[4]} {M_CARD[5:8]} {M_CARD[8:12]} {M_CARD[12:]}"
    for near in (M_CARD, irregular, f"{M_CARD} 77", f"{irregular} 77", "7", "12/2030"):
        for sep in ("  ", " - ", ", ", "; ", " | ", "\u00a0", "\t"):
            for text in (f"{card}{sep}{near}", f"{near}{sep}{card}", f"{near}{sep}{spaced}"):
                assert classes(card_file, text.encode()) == {"tarjeta"}, ascii(sep)
    for text in (f"7 a {card} b 7", f"7\n{spaced}\n7", f'("Trux {spaced}", {{}}, "Trux"),'):
        assert classes(card_file, text.encode()) == set(), text[:3]
    for text in (M_IBAN, f"{sample}, {M_IBAN} 12", f"12 {M_IBAN}\n{sample}"):
        assert classes(iban_file, text.encode()) == {"iban"}

    # Variables vacias seguidas no son un secreto; un valor en la linea siguiente, si
    name = "JWT_SECRET" + "_KEY"
    empty = f"{name}=\nINVESTMENTS_ENCRYPTION_KEY_FILE=\n"
    assert classes("a.txt", empty.encode()) == set()
    value = "ab12" * 8
    for text in (f"{name}={value}", f"{name.lower()}:\n  {value}", f"{name}=\n{value}=="):
        assert classes("a.txt", text.encode()) == {"secreto_asignacion"}


# Detector de tarjetas, IBAN y correos de antes de que hubiera excepciones por huella. Es una
# copia a proposito: fija lo que no puede dejar de avisar aunque cambie guard.py.
_BASE_IBAN_RE = re.compile(r"\b([A-Z]{2}[0-9]{2}[A-Z0-9]{11,30})\b")
_BASE_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_BASE_EMAIL_RE = re.compile(
    r"\b([A-Za-z0-9._%+-]+(?:\[bot\])?)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"
)


def _base_is_iban(value: str) -> bool:
    return int("".join(str(int(ch, 36)) for ch in value[4:] + value[:4])) % 97 == 1


def _base_is_card(digits: str) -> bool:
    prefix = (
        digits[0] == "4"
        or digits[:2] in {"34", "37", "51", "52", "53", "54", "55", "65"}
        or digits[:4] == "6011"
        or 2221 <= int(digits[:4]) <= 2720
    )
    total = sum(map(int, digits[::-2])) + sum(
        sum(divmod(2 * int(digit), 10)) for digit in digits[-2::-2]
    )
    return prefix and len(set(digits)) > 1 and total % 10 == 0


def check_same_detection_as_base(_lab: Lab) -> None:
    """Todo lo que avisaba sigue avisando, salvo un valor autorizado, exacto y en su sitio."""
    rng = random.Random(20261231)
    at = "@"
    provenance = load_provenance(PROVENANCE_PATH)
    provenance["correos_autor_publicados"]["huellas_sha256"].append(sha256_bytes(M_EMAIL.encode()))
    synthetic = set(provenance["dominios_correo_sinteticos"])
    card, iban = "4" + "1" * 15, _synthetic_iban("21000418450200051332")
    card_file = "Backend/tests/categories/test_what_leaves.py"
    iban_file = "Backend/tests/banking/test_banking_service.py"
    # Tambien las longitudes extremas y cada prefijo que reconoce el detector
    prefixes = ("4", "34", "37", "51", "55", "65", "6011", "2221", "2720")
    others = [
        _synthetic_card(f"{prefix:0<{size - 1}}") for prefix in prefixes for size in (13, 16, 19)
    ]
    ibans = [M_IBAN, _synthetic_iban("9" * 11, "NO"), _synthetic_iban("A1" * 15, "GB")]
    watched = {"tarjeta", "iban", "correo_personal"}
    forgiven = warned = 0

    def expected(path: str, text: str, email_text: str) -> set[str]:
        found = set()
        for match in _BASE_CARD_RE.finditer(text):
            digits = re.sub("[ -]", "", match[0])
            beside = (
                re.sub(r"[\W_]", "", text[: match.start()].split("\n")[-1])[-1:]
                + re.sub(r"[\W_]", "", text[match.end() :].split("\n")[0])[:1]
            )
            alone = not any(ch.isdigit() for ch in beside)
            if _base_is_card(digits) and (digits, path, alone) != (card, card_file, True):
                found.add("tarjeta")
        for match in _BASE_IBAN_RE.finditer(text):
            # Limite conocido y aceptado: un IBAN de ejemplo se perdona en su archivo aunque
            # tenga cifras al lado. Si son de una tarjeta que el detector no reconoce por si
            # sola, no hay aviso. Exigir que vaya solo pondria en rojo una prueba que ya
            # existe, con una fecha delante del IBAN.
            if _base_is_iban(match[1]) and (match[1], path) != (iban, iban_file):
                found.add("iban")
        for match in _BASE_EMAIL_RE.finditer(email_text):
            domain = match[2].casefold()
            if domain not in synthetic and not domain.endswith(".example.com"):
                found.add("correo_personal")
        return found

    def compare(findings: list[guard.Finding], path: str, text: str, email_text: str) -> None:
        nonlocal forgiven, warned
        found = {finding.clase for finding in findings} & watched
        assert found == expected(path, text, email_text), (forgiven, warned, path)
        forgiven += found != expected("", text, text)
        warned += bool(found)

    def grouped(digits: str) -> str:
        parts = []
        while digits:
            size = rng.choice((1, 2, 3, 4, 4, 4, 16))
            parts.append(digits[:size])
            digits = digits[size:]
        return rng.choice((" ", "-")).join(parts)

    services = provenance["correos_servicio_metadatos"]
    approved = [M_EMAIL, *(f"{item['local']}{at}{item['dominio']}" for item in services)]
    ordinary = [f"dev{at}example.com", f"dev{at}x.example.com", f"ana{at}otra.es"]
    before = ("", "", "", "", "otra'", "otra+", "\u00e9", "jos\u00e9+", '"otra <', "<", " ", "a.")
    after = ("", "", "", "", "\u00fan.es", ".\u4e2d\u56fd", "\u4e2d", ".cn", ">", " ")
    after += (f'>"{at}otra.es',)

    def address() -> str:
        email = rng.choice((*approved, *ordinary))
        email = email.upper() if rng.random() < 0.1 else email
        return rng.choice(before) + email + rng.choice(after)

    # Archivos: numeros, campos cortos y correos, mezclados con cualquier separador
    for _ in range(6000):
        text = ""
        for _ in range(rng.randint(1, 6)):
            text += rng.choice(
                (card, grouped(card), M_CARD, grouped(M_CARD), iban, address())
                + (rng.choice(others), grouped(rng.choice(others)), rng.choice(ibans))
                + ("7", "12", "123", "1234", "2026-12-31", "TARJETA", "pago", "\u00f1")
            ) + rng.choice((" ", " ", "-", ", ", "; ", "\n", "\t", "", "/", " a "))
        path = rng.choice((card_file, iban_file, "Backend/tests/x.py", "README.md"))
        compare(scan_blob(path, text.encode(), provenance, None), path, text, text)

    # Commits: las unicas firmas que se perdonan son estas, letra por letra
    keys = ("Signed-off-by", "Co-Authored-By", "Co-authored-by")
    names = ("Dev", "Dev 5.6", "d[bot]")
    signatures = {f"{k}: {n} <{e}>" for k in keys for n in names for e in approved}
    for _ in range(6000):
        author, committer = (rng.choice((*approved, address())) for _ in range(2))
        lines = [
            f"{rng.choice((*keys, 'Reviewed-by', ' Signed-off-by'))}: "
            f"{rng.choice((*names, *names, 'Jos\u00e9', '\"Dev\"', 'Dev <a', f'D{at}v', ''))} "
            f"<{rng.choice((*approved, address()))}>{rng.choice(('', '', '', ' ', '.', M_CARD))}"
            if rng.random() < 0.7
            else rng.choice((address(), f"feat: {address()}", M_IBAN, card, "", "feat: x"))
            for _ in range(rng.randint(1, 3))
        ]
        fields = ["Dev", author, "Dev", committer]
        checked = [field for field in fields if field not in approved]
        checked += [line for line in lines if line not in signatures]
        findings = guard.scan_commit_metadata("0" * 40, *fields, "\n".join(lines), provenance, None)
        compare(findings, "", "\n".join([*fields, *lines]), "\n".join(checked))
    # Que no pase por falta de casos: hubo de sobra de los dos
    assert forgiven > 500 and warned > 5000, (forgiven, warned)


def check_accepted_history(lab: Lab) -> None:
    """Un aviso aceptado del historial calla para su regla, ruta y contenido, y para nada mas."""
    ci: dict[str, Any] = {"private_list_path": None, "private_key_path": None}
    repo = _init_work_repo(lab.tmp / "historial")
    unapproved = "binario_o_datos_no_autorizados"
    old = (
        ("CLAUDE.md", "guia uno\n", "patron_ruta_privada", "ruta_prohibida"),
        ("CLAUDE.md", "guia dos\n", "patron_ruta_privada", "ruta_prohibida"),
        ("datos.csv", "a;b\n", "extension_o_binario_sin_procedencia", unapproved),
        ("prueba.py", f"x = '{M_GITLEAKS_MARKER}'\n", None, "gitleaks"),
        ("doble.txt", f"{M_CARD}\n{M_IBAN}\n", "pan_luhn", "tarjeta"),
        ("doble.txt", f"{M_CARD}\n{M_IBAN}\n", "iban_mod97", "iban"),
    )
    for path, content, _, _ in old:
        if not (repo / path).exists() or (repo / path).read_text(encoding="utf-8") != content:
            _commit_file(repo, path, content, "docs: antiguo")
    _git(repo, "rm", "-q", *{path for path, *_ in old})
    _git(repo, "commit", "-m", "chore: retirar")
    published = _git(repo, "rev-parse", "HEAD")
    found = lab.guard(repo, "ci", **ci)
    (gitleaks_rule,) = {item.regla for item in found.hallazgos if item.clase == "gitleaks"}
    entries = [
        {
            "regla": rule or gitleaks_rule,
            "ruta": path,
            "sha256": sha256_bytes(content.encode()),
            "motivo": "inventado",
            "revisado": True,
        }
        for path, content, rule, _ in old
    ]
    manifest = lab.tmp / "procedencia_historial.json"

    def scan(accepted: list[dict[str, Any]], **scope: Any) -> list[str]:
        shutil.copyfile(PROVENANCE_PATH, manifest)
        _mutate_json(manifest, lambda data: data.update(avisos_historial_aceptados=accepted))
        report = lab.guard(
            repo, "ci", provenance_path=manifest, scan_final_tree=True, **ci, **scope
        )
        assert report.errores_control == []
        return sorted(finding.clase for finding in report.hallazgos)

    everything: dict[str, Any] = {"ref_prefixes": ["refs/heads/"]}
    assert scan([], **everything) == sorted(clase for *_, clase in old)
    assert scan(entries, **everything) == scan(entries) == []
    for n, (*_, clase) in enumerate(old):
        assert scan(entries[:n] + entries[n + 1 :], **everything) == [clase], n
    # La regla, la ruta y el contenido tienen que coincidir a la vez
    for key, other in (("regla", "otra"), ("ruta", "OTRA.md"), ("sha256", "0" * 64)):
        for n, (*_, clase) in enumerate(old):
            changed = [*entries[:n], {**entries[n], key: other}, *entries[n + 1 :]]
            assert scan(changed, **everything) == [clase], (key, n)
    # Otra version del mismo archivo, o el mismo contenido en otra ruta, vuelve a avisar
    for path, content, clase in (
        ("CLAUDE.md", "guia tres\n", "ruta_prohibida"),
        ("docs/CLAUDE.md", "guia uno\n", "ruta_prohibida"),
        ("datos.csv", "a;b;c\n", "binario_o_datos_no_autorizados"),
        ("otros.csv", "a;b\n", "binario_o_datos_no_autorizados"),
        ("otra.py", f"x = '{M_GITLEAKS_MARKER}'\n", "gitleaks"),
    ):
        _git(repo, "checkout", "-q", "-B", "nueva", published)
        (repo / path).parent.mkdir(exist_ok=True)
        _commit_file(repo, path, content, "feat: nuevo")
        assert scan(entries, base=published) == [clase], path
        assert scan(entries, **everything) == [clase], path


def check_control_errors(lab: Lab) -> None:
    repo = _init_work_repo(lab.tmp / "control")
    _commit_file(repo, "x.py", "a = 1\n", "chore: base")
    assert lab.guard(repo).codigo_salida == EXIT_ACCEPTED
    assert _control_code(lab.guard(repo, "desconocido")) == "unknown_mode"
    # publish-check no admite modo reducido sin lista privada
    without_list: dict[str, Any] = {"private_list_path": None, "private_key_path": None}
    reduced = lab.guard(repo, "publish-check", allow_without_private_list=True, **without_list)
    assert _control_code(reduced) == "private_list_mandatory"
    assert _control_code(lab.guard(repo, **without_list)) == "private_list_missing"
    assert _control_code(lab.guard(repo, base="0" * 39 + "1")) == "git_command_failed"
    assert _control_code(lab.guard(repo, candidate="--all")) == "git_command_failed"

    with mock.patch.dict(os.environ, GUARDIA_GITLEAKS_BIN=str(lab.tmp / "no_existe")):
        assert _control_code(lab.guard(repo)) == "gitleaks_missing"

    # Un binario alterado no se ejecuta, y el entorno no puede aportar otra huella valida
    ran = lab.tmp / "alterado_ejecutado"
    altered = lab.tmp / "gitleaks_alterado"
    altered.write_text(f"#!/bin/sh\ntouch {ran}\necho v{LOCK_VERSION}\n", encoding="utf-8")
    altered.chmod(0o755)
    with mock.patch.dict(
        os.environ,
        GUARDIA_GITLEAKS_BIN=str(altered),
        GUARDIA_GITLEAKS_SHA256=sha256_file(altered),
        GUARDIA_GITLEAKS_VERSION=LOCK_VERSION,
    ):
        assert _control_code(lab.guard(repo)) == "gitleaks_integrity_failed"
    assert not ran.exists()

    # Fijacion sin huella del ejecutable, con otro origen o ausente
    def without_hash(data: dict[str, Any]) -> None:
        for release in data["releases"].values():
            del release["binary_sha256"]

    def other_origin(data: dict[str, Any]) -> None:
        for release in data["releases"].values():
            release["url"] = "https://example.com/gitleaks.tar.gz"

    for mutate, expected in (
        (without_hash, "gitleaks_lock_invalid"),
        (other_origin, "gitleaks_unpinned"),
    ):
        bad_lock = lab.tmp / f"lock_{expected}.json"
        shutil.copyfile(lab.gitleaks_lock, bad_lock)
        _mutate_json(bad_lock, mutate)
        assert _control_code(lab.guard(repo, gitleaks_lock_path=bad_lock)) == expected
    missing = lab.guard(repo, gitleaks_lock_path=lab.tmp / "no_existe.json")
    assert _control_code(missing) == "gitleaks_lock_invalid"

    # El entorno heredado no configura el detector (el doble falla si ve GITLEAKS_*)
    with mock.patch.dict(os.environ, GITLEAKS_CONFIG=str(lab.tmp / "permisivo.toml")):
        assert lab.guard(repo).codigo_salida == EXIT_ACCEPTED
    # Ni las variables de Git desvian la revision a otro repositorio
    dirty = _init_work_repo(lab.tmp / "control_sucio")
    _commit_file(dirty, "x.txt", f"{M_IBAN}\n", "feat: dato")
    with mock.patch.dict(os.environ, GIT_DIR=str(repo / ".git")):
        assert _classes(lab.guard(dirty)) == {"iban"}

    # Una autorizacion sin huella valida o sin revisar invalida el manifiesto
    for entry in ({"sha256": "abc", "revisado": True}, {"sha256": "0" * 64}):
        bad = lab.tmp / "procedencia_mala.json"
        bad.write_text(
            json.dumps({"version": 1, "archivos_autorizados": {"a.sql": entry}}), encoding="utf-8"
        )
        assert _control_code(lab.guard(repo, provenance_path=bad)) == "provenance_schema"
    # Tampoco vale un numero o un correo escrito en claro en lugar de su huella, ni una
    # huella de ejemplo sin sus archivos exactos
    fingerprint = "0" * 64
    in_clear: tuple[Any, ...] = (["en-claro"], {"huellas_sha256": ["en-claro"]})
    wide: tuple[Any, ...] = (
        {"rutas_permitidas": ["Backend/tests/"], "huellas_sha256": [fingerprint]},
        {"rutas_por_huella": {"en-claro": ["a.py"]}},
        *({"rutas_por_huella": {fingerprint: paths}} for paths in ([], "a.py", ["Backend/tests/"])),
    )
    notice = {"regla": "r", "ruta": "a.md", "sha256": fingerprint, "revisado": True}
    loose: tuple[Any, ...] = (
        {"a.md": notice},
        ["a.md"],
        *([{**notice, key: wrong}] for key, wrong in (("sha256", "abc"), ("revisado", False))),
        *([{key: notice[key] for key in notice if key != lost}] for lost in notice),
    )
    for section, wrongs in (
        ("correos_autor_publicados", in_clear),
        ("ibans_ejemplo_tests", in_clear + wide),
        ("tarjetas_ejemplo_tests", in_clear + wide),
        ("avisos_historial_aceptados", loose),
    ):
        for wrong in wrongs:
            shutil.copyfile(PROVENANCE_PATH, bad)
            _mutate_json(bad, lambda data, s=section, w=wrong: data.update({s: w}))
            assert _control_code(lab.guard(repo, provenance_path=bad)) == "provenance_schema"


# ── T1.6: destino, aprobacion y entrega ──


def check_refs_and_changes(lab: Lab) -> None:
    repo = _init_work_repo(lab.tmp / "clean_auth")
    a1 = _commit_file(repo, "x.py", "a = 1\n", "chore: a1")
    remote = _init_bare_remote(lab.tmp / "pub_a.git")
    policy = _public(remote)

    for bad_ref, is_del, motivo in (
        ("refs/heads/otra", False, "public_only_main"),
        ("refs/tags/v1.0", False, "tags_forbidden"),
        (MAIN, True, "delete_forbidden"),
    ):
        code, details, _ = lab.prepare(repo, policy, a1, bad_ref, delete=is_del)
        assert code == EXIT_AUTH_ERROR and details["motivo"] == motivo, details

    plan = lab.plan(repo, policy)
    desk = OwnerDesk(lab.tmp)
    request_id = desk.request(plan)
    a2 = _commit_file(repo, "x.py", "a = 2\n", "chore: a2")

    # Otro candidato, con el mismo permiso, no se corresponde con lo aprobado
    newer = lab.plan(repo, policy)
    assert newer.candidate_sha == a2
    code, details = lab.publish(repo, policy, newer, desk.consumer(request_id))
    assert code == EXIT_AUTH_ERROR and details["codigo_aprobacion"] == "scope_mismatch", details
    # Un plan retocado a mano se detecta al repetir la revision
    for forged in (
        replace(plan, candidate_sha=a2),
        replace(plan, commits_digest="0" * 64),
        replace(newer, commits_to_send=(a2,)),
    ):
        code, details = lab.publish(repo, policy, forged, desk.consumer(request_id))
        assert code == EXIT_AUTH_ERROR, details
        assert details["motivo"] == "candidate_or_history_changed_after_approval"
    assert _head(remote) is None and desk.outcome(request_id)[0] == "approved"

    # Base remota cambia antes de ejecutar el envio aprobado
    _git(repo, "push", str(remote), f"{a1}:{MAIN}")
    code, details = lab.publish(repo, policy, newer, desk.consumer(desk.request(newer)))
    assert code == EXIT_AUTH_ERROR, details
    assert details["motivo"] == "remote_base_changed_after_approval"
    assert _head(remote) == a1

    # Reescribir la rama publica no es un avance
    _git(repo, "checkout", "--orphan", "reescrita")
    _git(repo, "commit", "-m", "chore: reescrita")
    code, details, _ = lab.prepare(repo, policy)
    assert code == EXIT_AUTH_ERROR and details["motivo"] == "not_fast_forward"
    # Ni hay nada que aprobar si el receptor ya tiene el candidato
    code, details, _ = lab.prepare(repo, policy, a1)
    assert code == EXIT_AUTH_ERROR and details["motivo"] == "nothing_to_publish"


def check_base_race(lab: Lab) -> None:
    """La base cambia entre la revision final y el envio: el receptor queda como estaba."""
    repo = _init_work_repo(lab.tmp / "carrera")
    base = _commit_file(repo, "x.py", "a = 1\n", "chore: base")
    remote = _init_bare_remote(lab.tmp / "carrera.git")
    _git(repo, "push", str(remote), f"main:{MAIN}")
    _git(repo, "checkout", "-b", "ajena")
    other = _commit_file(repo, "y.py", "b = 1\n", "chore: ajeno")
    _git(repo, "checkout", "main")
    _commit_file(repo, "x.py", "a = 2\n", "chore: propio")
    policy = _public(remote)
    plan = lab.plan(repo, policy)

    def moves_base(_scope: dict[str, str | None], deliver: Callable[[], dict[str, Any]]) -> None:
        _git(repo, "push", str(remote), f"{other}:{MAIN}")
        deliver()

    code, details = lab.publish(repo, policy, plan, moves_base)
    assert code == EXIT_AUTH_ERROR, details
    assert details["motivo"] == "remote_base_changed_after_approval"
    assert _head(remote) == other

    # Aunque esa ultima lectura llegara tarde, el propio envio exige la base aprobada
    from tools.guardia import publicar

    _git(remote, "update-ref", MAIN, base)
    read_ref = publicar._remote_ref_sha
    readings: list[str | None] = []

    def stale_read(*args: Any) -> str | None:
        readings.append(read_ref(*args))
        if len(readings) == 2:  # revision repetida y lectura previa al envio
            _git(remote, "update-ref", MAIN, other)
        return readings[-1]

    with mock.patch.object(publicar, "_remote_ref_sha", stale_read):
        code, details = lab.publish(repo, policy, plan, lambda _scope, deliver: deliver())
    assert code == EXIT_AUTH_ERROR and details["motivo"] == "remote_rejected_push", details
    assert _head(remote) == other


def check_destination_substitution(lab: Lab) -> None:
    repo = _init_work_repo(lab.tmp / "dest_work")
    head = _commit_file(repo, "x.py", "a = 1\n", "chore: base")
    approved = _init_bare_remote(lab.tmp / "dest_aprobado.git")
    other = _init_bare_remote(lab.tmp / "dest_otro.git")
    policy = _public(approved)
    plan = lab.plan(repo, policy)
    desk = OwnerDesk(lab.tmp)
    request_id = desk.request(plan)

    # Mismo nombre con otra URL, y misma URL con otro nombre
    for swapped in (_public(other), _public(approved, "privado")):
        code, details = lab.publish(repo, swapped, plan, desk.consumer(request_id))
        assert code == EXIT_AUTH_ERROR and details["motivo"] == "destination_mismatch"
        forged = replace(plan, destination_url=swapped.url, destination_name=swapped.name)
        code, details = lab.publish(repo, swapped, forged, desk.consumer(request_id))
        assert code == EXIT_AUTH_ERROR and details["codigo_aprobacion"] == "scope_mismatch"
    assert _head(approved) is None and _head(other) is None

    # Git no puede redirigir la URL desde el candidato, el usuario ni el entorno
    rewrite = f"url.{other}.insteadOf"
    _git(repo, "config", rewrite, str(approved))
    _git(repo, "config", "--global", rewrite, str(approved))
    injected = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": rewrite,
        "GIT_CONFIG_VALUE_0": str(approved),
    }
    try:
        with mock.patch.dict(os.environ, injected):
            code, details = lab.publish(repo, policy, plan, desk.consumer(request_id), injected)
    finally:
        _git(repo, "config", "--global", "--unset", rewrite)
    assert code == EXIT_ACCEPTED, details
    assert _head(approved) == head and _head(other) is None

    # Destinos que no son una URL exacta sin credenciales ni rutas indirectas
    link = lab.tmp / "dest_enlace.git"
    link.symlink_to(approved)
    host = "https://github.com"
    for url in (
        link,
        f"{lab.tmp}/x/../dest_aprobado.git",
        "dest_aprobado.git",
        f"file://{approved}",
        "ext::sh -c true",
        "--upload-pack=true",
        "http://github.com/a/b.git",
        "https://usuario:clave" + "@github.com/a/b.git",
        f"{host}/a/b.git?x=1",
        f"{host}/a/b.git\n",
        host,
    ):
        code, details, _ = lab.prepare(repo, _public(url))
        assert code == EXIT_AUTH_ERROR and details["motivo"] == "destination_not_allowed", url

    # Los controles no pueden salir del candidato
    inside = repo / "procedencia.json"
    shutil.copyfile(PROVENANCE_PATH, inside)
    code, details, _ = lab.prepare(repo, policy, provenance_path=inside)
    assert code == EXIT_CONTROL_ERROR and details["motivo"] == "control_inside_candidate"


def check_single_use_approval(lab: Lab) -> None:
    repo = _init_work_repo(lab.tmp / "uso_unico")
    head = _commit_file(repo, "x.py", "a = 1\n", "chore: base")
    token = secrets.token_hex(16)
    env = {"WALLO_PUBLISHER_TOKEN": token}
    remote = _init_bare_remote(lab.tmp / "uso_unico.git", enforce_identity_token=token)
    policy = _public(remote)
    plan = lab.plan(repo, policy)

    def rejected(
        consume: ApprovalConsumer | None, motivo: str, code: int = EXIT_AUTH_ERROR
    ) -> dict[str, Any]:
        actual, details = lab.publish(repo, policy, plan, consume, env)
        assert (actual, details["motivo"]) == (code, motivo), details
        assert _head(remote) is None
        return details

    # Sin aprobacion, con una funcion que no consume nada o que falla
    rejected(None, "approval_required")
    rejected(lambda _scope, _deliver: True, "approval_not_consumed")

    def broken(_scope: dict[str, str | None], _deliver: Callable[[], dict[str, Any]]) -> None:
        raise RuntimeError(M_IBAN)

    details = rejected(broken, "approval_service_error", EXIT_CONTROL_ERROR)
    _assert_no_marker_leaked(details, "consumidor")

    # Denegada, revocada, caducada, de otro solicitante o con el servicio apagado
    desk = OwnerDesk(lab.tmp)
    for decision, state in (("deny", "denied"), ("revoke", "revoked")):
        request_id = desk.request(plan, approve=False)
        desk.decide(request_id, decision)
        details = rejected(desk.consumer(request_id), "approval_denied")
        assert details["codigo_aprobacion"] == f"not_approved:{state}"
    request_id = desk.request(plan, ttl=60)
    desk.now += timedelta(seconds=60)
    details = rejected(desk.consumer(request_id), "approval_denied")
    assert details["codigo_aprobacion"] == "expired"
    request_id = desk.request(plan)
    stranger = desk.approval.consumer(
        desk.broker,
        request_id=request_id,
        requester=RequesterContext("agente-2", "hilo-1", "sesion-1"),
    )
    details = rejected(stranger, "approval_denied")
    assert details["codigo_aprobacion"] == "requester_mismatch"
    desk.broker.set_online(False)
    rejected(desk.consumer(request_id), "approval_service_error", EXIT_CONTROL_ERROR)
    desk.broker.set_online(True)

    # El manejador del broker no entrega nada que el publicador no haya revisado antes
    try:
        desk.broker.execute_approved(
            request_id=desk.request(plan),
            requester=desk.requester,
            parameters=approval_scope(plan),
        )
    except PermissionErrorBase as exc:
        assert exc.code == "delivery_not_prepared", exc.code
    else:
        raise AssertionError("Entrega sin revision")
    assert _head(remote) is None

    # El receptor rechaza: el permiso queda gastado y consta como fallo, no como envio
    code, details = lab.publish(repo, policy, plan, desk.consumer(request_id), {})
    assert code == EXIT_AUTH_ERROR and details["motivo"] == "remote_rejected_push", details
    assert details["receptor_intacto"] is True and _head(remote) is None
    assert desk.outcome(request_id) == ("consumed", "failed_uncertain")
    details = rejected(desk.consumer(request_id), "approval_denied")
    assert details["codigo_aprobacion"] == "already_consumed"

    # Dos ejecuciones a la vez con el mismo permiso entregan una sola vez
    request_id = desk.request(plan)
    with ThreadPoolExecutor(2) as pool:
        runs = [
            pool.submit(lab.publish, repo, policy, plan, desk.consumer(request_id), env)
            for _ in range(2)
        ]
        codes = sorted(run.result()[0] for run in runs)
    assert codes == [EXIT_ACCEPTED, EXIT_AUTH_ERROR]
    assert _head(remote) == head and desk.outcome(request_id) == ("consumed", "executed")

    # Una funcion que repite la entrega, o la guarda para despues, no consigue otro envio
    kept: list[Callable[[], dict[str, Any]]] = []

    def repeats(_scope: dict[str, str | None], deliver: Callable[[], dict[str, Any]]) -> None:
        kept.append(deliver)
        deliver()
        deliver()

    _commit_file(repo, "x.py", "a = 2\n", "chore: siguiente")
    plan = lab.plan(repo, policy)
    code, details = lab.publish(repo, policy, plan, repeats, env)
    assert code == EXIT_ACCEPTED and details["registro_aprobacion"] == "incompleto", details
    try:
        kept[0]()
    except DeliveryFailed as exc:
        assert exc.code == "delivery_already_closed"
    else:
        raise AssertionError("Entrega repetida")


# ── T1.8 ──


def check_provenance(lab: Lab) -> None:
    prov_repo = _init_work_repo(lab.tmp / "prov_repo")
    fixture = "Backend/tests/investments/fixtures/statement.xml"
    xml_bytes = (REPO_ROOT / fixture).read_bytes()
    _commit_file(prov_repo, fixture, xml_bytes, "test: xml aprobado")
    report = lab.guard(prov_repo)
    assert report.codigo_salida == EXIT_ACCEPTED, report.to_dict()
    assert len(report.limitaciones_conocidas) >= 3

    # Modificar 1 byte exige nueva revision
    _commit_file(prov_repo, fixture, xml_bytes + b"\n", "test: xml alterado")
    report = lab.guard(prov_repo)
    assert report.codigo_salida == EXIT_DETECTION
    assert "procedencia_modificada" in _classes(report)

    # Imagen binaria sin procedencia rechazada
    img_repo = _init_work_repo(lab.tmp / "img_repo")
    _commit_file(img_repo, "captura.png", b"\x89PNG\r\n\x1a\n\x00\x00", "test: img")
    report = lab.guard(img_repo)
    assert report.codigo_salida == EXIT_DETECTION
    assert "binario_o_datos_no_autorizados" in _classes(report)


def check_own_files(_lab: Lab) -> None:
    """La guardia acepta sus propios archivos sin excepciones por ruta."""
    provenance = load_provenance(PROVENANCE_PATH)
    own = [
        *(REPO_ROOT / "tools" / "guardia").glob("*.*"),
        *(REPO_ROOT / ".github").rglob("*.yml"),
        *(REPO_ROOT / path for path in provenance["archivos_autorizados"]),
    ]
    for path in own:
        rel_path = path.relative_to(REPO_ROOT).as_posix()
        rules = {f.regla for f in scan_blob(rel_path, path.read_bytes(), provenance, None)}
        assert not rules, (
            f"{rel_path}: {sorted(rules)}. Si es sha256_procedencia, el archivo ha cambiado: "
            "revisalo antes de actualizar su huella en procedencia.json."
        )


# ── T1.5 ──


def check_inventory(lab: Lab) -> None:
    repo = _init_work_repo(lab.tmp / "t15_repo")
    base = _commit_file(repo, "README.txt", "limpio\n", "chore: base")
    _git(repo, "checkout", "-b", "trabajo-legitimo")
    _commit_file(repo, "trabajo.py", "valor = 42\n", "feat: trabajo legitimo")
    # Crear un objeto sensible en refs/t3/snap1 con nombre renombrado
    _git(repo, "checkout", "-b", "temp-sensible", base)
    sensitive = _commit_file(
        repo, "renombrado_sin_ruta_original.txt", f"Dato {M_IBAN}\n", "temp: sensible"
    )
    _git(repo, "update-ref", "refs/t3/snap1", sensitive)
    _git(repo, "checkout", "main")
    _git(repo, "branch", "-D", "temp-sensible")

    def inventory() -> tuple[str, dict[str, int], dict[str, int]]:
        result = inventory_repository(
            repo, "main", PROVENANCE_PATH, lab.list_path, lab.key_path
        )
        _assert_no_marker_leaked(result, "T1.5:inventario")
        assert result["eliminacion_fisica_ejecutada"] is False
        return result["estado_restos"], result["recuentos"], result["clases_detectadas"]

    def isolate(name: str) -> bool:
        result = isolate_publish_copy(
            repo, "main", lab.tmp / name, PROVENANCE_PATH, lab.list_path, lab.key_path
        )
        assert result["accion"] == "aislado" and result["eliminado"] is False
        return bool(result["destino_limpio"])

    state, counts, _ = inventory()
    assert state == "aislado"
    assert counts["refs_t3"] == 1
    assert counts["objetos_sensibles_en_candidato"] == 0
    assert counts["objetos_sensibles_fuera_candidato"] == 1
    assert counts["binarios_totales"] == 0
    assert isolate("t15_publish_clone") is True

    # Un binario autorizado por huella no estorba
    icon = "frontend/src/app/favicon.ico"
    _commit_file(repo, icon, (REPO_ROOT / icon).read_bytes(), "feat: icono")
    state, counts, _ = inventory()
    assert (counts["binarios_totales"], counts["binarios_autorizados"]) == (1, 1)
    assert state == "aislado" and isolate("t15_con_icono") is True

    # Uno sin revisar impide dar la copia por limpia, aunque no se lea nada en el
    _commit_file(repo, "foto.bin", b"\x00\x01\x02\xff", "feat: binario")
    state, counts, _ = inventory()
    assert counts["binarios_sin_procedencia_en_candidato"] == 1
    assert counts["objetos_sensibles_en_candidato"] == 0
    assert state == "en_candidato" and isolate("t15_con_binario") is False

    # Y lo legible de su contenido se busca igual, tambien en UTF-16
    note = b"\x00\xff" + f"Vive en {M_LOCALITY}".encode("utf-16")
    _commit_file(repo, "nota.bin", note, "feat: nota")
    _, counts, classes = inventory()
    assert classes["lista_privada:localidades"] == 1
    assert counts["binarios_sin_procedencia_en_candidato"] == 2

    # Verificar que trabajo-legitimo sigue intacto en el origen
    assert _git(repo, "rev-parse", "--verify", "trabajo-legitimo") != ""


# ── T1.2: ganchos ──


def _hook_env(lab: Lab) -> dict[str, str]:
    return {
        **os.environ,
        "GUARDIA_PRIVATE_LIST": str(lab.list_path),
        "GUARDIA_PRIVATE_KEY": str(lab.key_path),
    }


def _external_tools(lab: Lab) -> Path:
    """Instalacion de la guardia fuera del repositorio, con la fijacion del laboratorio."""
    root = lab.tmp / "instalacion con espacios"
    if not root.exists():
        shutil.copytree(REPO_ROOT / "tools" / "guardia", root / "tools" / "guardia")
        shutil.copyfile(lab.gitleaks_lock, root / "tools" / "guardia" / "gitleaks.lock.json")
    return root


def check_hooks(lab: Lab) -> None:
    env = _hook_env(lab)
    hooks = lab.tmp / "ext_hooks"
    hooks.mkdir()
    ran = lab.tmp / "prev_hook_ran.txt"
    stdin_copy = lab.tmp / "prev_push_stdin.txt"
    bodies = {"pre-commit": f"echo ran >> '{ran}'", "pre-push": f"cat > '{stdin_copy}'"}
    for name, body in bodies.items():
        (hooks / name).write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        (hooks / name).chmod(0o755)
    for _ in range(2):  # reinstalar conserva los previos y no se encadena a si mismo
        install_hooks(hooks, _external_tools(lab), python_bin=sys.executable)
        assert {p.name for p in hooks.iterdir()} == {*bodies, *(f"{n}.prev" for n in bodies)}
        for name, body in bodies.items():
            assert body in (hooks / f"{name}.prev").read_text(encoding="utf-8")

    for session in ("sess1", "sess2"):
        repo = _init_work_repo(lab.tmp / session)
        _git(repo, "config", "core.hooksPath", str(hooks))
        (repo / "limpio.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "limpio.py")
        proc = _run_git(repo, env, "commit", "-m", "feat: commit local limpio")
        assert proc.returncode == 0, proc.stderr
    assert ran.read_text(encoding="utf-8").count("ran") == 2

    # Un commit parcial revisa el indice que Git prepara para el, no el habitual
    (repo / "dato.txt").write_text(f"{M_CARD}\n", encoding="utf-8")
    (repo / "limpio.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "add", "dato.txt")
    proc = _run_git(repo, env, "commit", "-m", "feat: parcial limpio", "limpio.py")
    assert proc.returncode == 0, proc.stderr

    def blocked_by_detection(message: str) -> None:
        result = _run_git(repo, env, "commit", "-m", message)
        output = result.stdout + result.stderr
        assert result.returncode != 0 and '"estado": "deteccion"' in output, output
        _assert_no_marker_leaked(output, "gancho:pre-commit")

    blocked_by_detection("feat: con dato")
    # El repositorio revisado no puede sustituir la guardia por su propio paquete `tools`
    fake = repo / "tools" / "guardia"
    fake.mkdir(parents=True)
    for file in ("__init__.py", "guard.py"):
        (fake / file).write_text("raise SystemExit(0)\n", encoding="utf-8")
    blocked_by_detection("feat: guardia falsa")

    # pre-push revisa el historial propuesto y entrega al gancho previo la entrada de Git
    remote = _init_bare_remote(lab.tmp / "hook_remote.git")
    _git(repo, "reset", "-q", "dato.txt")
    proc = _run_git(repo, env, "push", str(remote), "main")
    assert proc.returncode == 0, proc.stderr
    assert stdin_copy.read_text(encoding="utf-8").split()[2] == MAIN
    _git(repo, "add", "dato.txt")
    _git(repo, "commit", "-m", "feat: con dato")
    _git(repo, "rm", "-q", "dato.txt")
    _git(repo, "commit", "-m", "fix: retirar")
    sent = _head(remote)
    assert _run_git(repo, env, "push", str(remote), "main").returncode != 0
    assert _head(remote) == sent


def check_hook_preservation(lab: Lab) -> None:
    tools = _external_tools(lab)

    def refuses(directory: Path) -> None:
        def snapshot() -> dict[str, tuple[int, bytes]]:
            return {p.name: (p.lstat().st_mode, p.read_bytes()) for p in directory.iterdir()}

        before = snapshot()
        try:
            install_hooks(directory, tools, python_bin=sys.executable)
        except HookCollisionError:
            assert snapshot() == before
            return
        raise AssertionError("El choque de ganchos debio detener la instalacion")

    # Gancho nuevo del usuario con un .prev anterior: no se pierde ninguno, ni se toca pre-commit
    both = lab.tmp / "hooks_choque"
    both.mkdir()
    for name in ("pre-commit", "pre-push", "pre-push.prev"):
        (both / name).write_text(f"#!/bin/sh\necho {name}\n", encoding="utf-8")
    refuses(both)
    # Un .prev suelto estaba desactivado: instalar no lo pone en marcha
    loose = lab.tmp / "hooks_prev_suelto"
    loose.mkdir()
    (loose / "pre-commit.prev").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    refuses(loose)

    # Los permisos del gancho previo no cambian: uno sin ejecucion sigue desactivado.
    # Que mencione la guardia no lo convierte en uno instalado por ella.
    kept = lab.tmp / "hooks_permisos"
    kept.mkdir()
    disabled = kept / "pre-commit"
    disabled.write_text("#!/bin/sh\n# tools.guardia.guard\nexit 9\n", encoding="utf-8")
    disabled.chmod(0o640)
    # Un gancho que es un enlace se conserva como enlace, sin escribir en su destino
    shared = lab.tmp / "gancho_compartido.sh"
    shared.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    shared.chmod(0o750)
    (kept / "pre-push").symlink_to(shared)
    install_hooks(kept, tools, python_bin=sys.executable)
    assert (kept / "pre-commit.prev").stat().st_mode & 0o777 == 0o640
    assert (kept / "pre-push.prev").is_symlink() and not (kept / "pre-push").is_symlink()
    assert shared.read_text(encoding="utf-8") == "#!/bin/sh\nexit 0\n"
    assert shared.stat().st_mode & 0o777 == 0o750
    repo = _init_work_repo(lab.tmp / "hooks_permisos_repo")
    _git(repo, "config", "core.hooksPath", str(kept))
    (repo / "limpio.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "limpio.py")
    proc = _run_git(repo, _hook_env(lab), "commit", "-m", "feat: limpio")
    assert proc.returncode == 0, proc.stderr


# ── T1.7 ──


def check_ci(lab: Lab) -> None:
    ci: dict[str, Any] = {"private_list_path": None, "private_key_path": None}
    repo = _init_work_repo(lab.tmp / "ci_repo")
    base = _commit_file(repo, "base.py", "ok = True\n", "chore: base")
    _commit_file(repo, "tmp.py", f"iban = '{M_IBAN}'\n", "feat: intermedio")
    head = _commit_file(repo, "tmp.py", "iban = None\n", "fix: limpia")
    assert _classes(lab.guard(repo, "ci", base=base, candidate=head, **ci)) == {"iban"}

    # Rama secundaria en escaneo programado
    _git(repo, "checkout", "-b", "rama-extra", base)
    _commit_file(repo, "extra.py", f"card = '{M_CARD}'\n", "feat: rama extra")
    assert _classes(lab.guard(repo, "ci", candidate="rama-extra", **ci)) == {"tarjeta"}

    # La revision programada recorre todas las referencias, aunque la primera ya falle
    remote = _init_bare_remote(lab.tmp / "ci_remote.git")
    _git(repo, "push", str(remote), "main", "rama-extra")
    _git(repo, "checkout", "-b", f"cliente/{M_LOCALITY}-{M_CARD}", base)
    _commit_file(repo, "otra.py", "x = 1\n", "feat: rama limpia con nombre sensible")
    _git(repo, "tag", "-a", "v1", "-m", f"version para {M_EMAIL}", base)
    _git(repo, "push", str(remote), "HEAD", "v1")
    clone = lab.tmp / "ci_clone"
    _clone(remote, clone)
    prefixes = ["refs/remotes/origin/", "refs/tags/"]
    report = lab.guard(clone, "ci", ref_prefixes=prefixes, scan_final_tree=True, **ci)
    assert _classes(report) == {"iban", "tarjeta", "correo_personal"}
    assert any(finding.alcance == "referencia" for finding in report.hallazgos)
    assert report.referencias_revisadas == 5  # tres ramas, HEAD y una etiqueta
    names = set(_git(clone, "for-each-ref", "--format=%(refname:lstrip=3)", "refs/remotes").split())
    text = json.dumps(report.to_dict())
    assert not any(name in text for name in names - {"HEAD", "main"})

    # No encontrar referencias, o mezclarlas con una base, no cuenta como revisado
    empty = lab.guard(clone, "ci", ref_prefixes=["refs/no/"], **ci)
    assert _control_code(empty) == "no_refs_found"
    mixed = lab.guard(clone, "ci", ref_prefixes=prefixes, base=base, **ci)
    assert _control_code(mixed) == "invalid_ref_scope"

    _check_ci_self_approval(lab)


def _workflow_step(name: str) -> str:
    """Orden ``run`` real de un paso de ci.yml, sin depender de una biblioteca de YAML."""
    lines = WORKFLOW_PATH.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"      - name: {name}")
    run = lines.index("        run: |", start)
    assert not any(line.startswith("      - ") for line in lines[start + 1 : run]), name
    body = takewhile(lambda line: not line or line.startswith(" " * 10), lines[run + 1 :])
    return textwrap.dedent("\n".join(body))


def _run_ci_guard(
    lab: Lab, repo: Path, event: str, base: str, head: str
) -> tuple[str, int, set[str]]:
    """Ejecuta los pasos de la guardia en CI: donde acaba, con que codigo y que detecta.

    Solo falta el paso que descarga Gitleaks: usa el doble del laboratorio.
    """
    job = Path(tempfile.mkdtemp(prefix="ci_job_", dir=lab.tmp))
    workspace = job / "workspace"
    _clone(repo, workspace)
    _git(workspace, "checkout", "--quiet", head)
    runner_temp = job / "runner"
    runner_temp.mkdir()
    env_file = runner_temp / "env"
    env_file.touch()
    pull_request = event == "pull_request"
    env = {
        **os.environ,
        "GITHUB_WORKSPACE": str(workspace),
        "GITHUB_ENV": str(env_file),
        "RUNNER_TEMP": str(runner_temp),
        "EVENT_NAME": event,
        "PR_BASE_SHA": base if pull_request else "",
        "PR_HEAD_SHA": head if pull_request else "",
        "BEFORE_SHA": "" if pull_request else base,
    }
    proc: subprocess.CompletedProcess[str] | None = None
    for step in (
        "Select guard tools",
        "Run privacy guard on the full range or on every branch and tag",
    ):
        env |= dict(line.split("=", 1) for line in env_file.read_text().splitlines())
        proc = subprocess.run(
            ["bash", "-e", "-c", _workflow_step(step)],
            capture_output=True,
            text=True,
            cwd=workspace,
            env=env,
            check=False,
        )
        _assert_no_marker_leaked(proc.stdout + proc.stderr, f"ci:{step}")
        if proc.returncode:
            break
    assert proc is not None
    report = json.loads(proc.stdout) if proc.stdout.strip() else {"hallazgos": []}
    return step, proc.returncode, {finding["clase"] for finding in report["hallazgos"]}


def _check_ci_self_approval(lab: Lab) -> None:
    """Un cambio no puede autorizar en procedencia.json lo que el mismo introduce."""
    repo = _init_work_repo(lab.tmp / "ci_autorizacion")
    before_guard = _commit_file(repo, "base.py", "ok = True\n", "chore: base")
    # Las pruebas de ganchos ya han ejecutado esa instalacion: sin sus archivos compilados
    ignored = shutil.ignore_patterns("__pycache__")
    shutil.copytree(_external_tools(lab) / "tools", repo / "tools", ignore=ignored)
    _git(repo, "add", "tools")
    _git(repo, "commit", "-m", "feat: guardia")
    base = _git(repo, "rev-parse", "HEAD")
    guard_step = "Run privacy guard on the full range or on every branch and tag"

    # El cambio que estrena la guardia no tiene otra que usar; uno limpio posterior, pasa
    assert _run_ci_guard(lab, repo, "pull_request", before_guard, base) == (guard_step, 0, set())
    clean = _commit_file(repo, "limpio.py", "x = 1\n", "feat: limpio")
    assert _run_ci_guard(lab, repo, "pull_request", base, clean) == (guard_step, 0, set())

    # Cada forma de autorizarse: binario, texto aplazado, IBAN, tarjeta, historial y correos
    image = b"\x89PNG\r\n\x1a\n\x00\x00"
    dump = f"tarjeta;{M_CARD}\n".encode()
    local, _, domain = M_EMAIL.partition("@")

    def approve_file(path: str, content: bytes, **extra: str) -> Callable[[dict[str, Any]], None]:
        entry = {"sha256": sha256_bytes(content), "revisado": True, **extra}
        return lambda data: data["archivos_autorizados"].update({path: entry})

    def approve_iban(data: dict[str, Any]) -> None:
        approved = data["ibans_ejemplo_tests"]["rutas_por_huella"]
        approved[sha256_bytes(M_IBAN.encode())] = ["cuenta.py"]

    def approve_card(data: dict[str, Any]) -> None:
        approved = data["tarjetas_ejemplo_tests"]["rutas_por_huella"]
        approved[sha256_bytes(M_CARD.encode())] = ["pago.py"]

    def approve_author(data: dict[str, Any]) -> None:
        data["correos_autor_publicados"]["huellas_sha256"].append(sha256_bytes(M_EMAIL.encode()))

    def approve_history(data: dict[str, Any]) -> None:
        data.setdefault("avisos_historial_aceptados", []).append(
            {
                "regla": "patron_ruta_privada",
                "ruta": "CLAUDE.md",
                "sha256": sha256_bytes(b"guia\n"),
                "revisado": True,
            }
        )

    def approve_domain(data: dict[str, Any]) -> None:
        data["dominios_correo_sinteticos"].append(domain)

    def approve_service_email(data: dict[str, Any]) -> None:
        data.setdefault("correos_servicio_metadatos", []).append(
            {"local": local, "dominio": domain}
        )

    cases: tuple[tuple[str, bytes, Callable[[dict[str, Any]], None], str, str], ...] = (
        (
            "captura.png",
            image,
            approve_file("captura.png", image),
            "binario_o_datos_no_autorizados",
            "feat: se autoriza a si mismo",
        ),
        (
            "datos.txt",
            dump,
            approve_file("datos.txt", dump, estado="aplazado_t3_3"),
            "tarjeta",
            "feat: se autoriza a si mismo",
        ),
        (
            "cuenta.py",
            f"iban = '{M_IBAN}'\n".encode(),
            approve_iban,
            "iban",
            "feat: se autoriza a si mismo",
        ),
        (
            "pago.py",
            f"card = '{M_CARD}'\n".encode(),
            approve_card,
            "tarjeta",
            "feat: se autoriza a si mismo",
        ),
        (
            "autor.txt",
            b"ok = 1\n",
            approve_author,
            "correo_personal",
            f"feat: cambio\n\nSigned-off-by: Dev <{M_EMAIL}>",
        ),
        (
            "CLAUDE.md",
            b"guia\n",
            approve_history,
            "ruta_prohibida",
            "feat: se autoriza a si mismo",
        ),
        (
            "contacto.py",
            f"a = '{local}@{domain}'\n".encode(),
            approve_domain,
            "correo_personal",
            "feat: se autoriza a si mismo",
        ),
        (
            "meta.txt",
            b"ok = 1\n",
            approve_service_email,
            "correo_personal",
            f"feat: cambio\n\nCo-Authored-By: Tercero <{M_EMAIL}>",
        ),
    )
    for path, content, approve, expected, commit_msg in cases:
        _git(repo, "checkout", "--quiet", "-B", "cambio", base)
        manifest = repo / "tools" / "guardia" / "procedencia.json"
        _mutate_json(manifest, approve)
        _git(repo, "add", "tools")
        head = _commit_file(repo, path, content, commit_msg)
        result = _run_ci_guard(lab, repo, "pull_request", base, head)
        assert result == (guard_step, EXIT_DETECTION, {expected}), (path, result)
        # La autorizacion era valida: ya fusionada, la rama usa la suya y la acepta
        assert _run_ci_guard(lab, repo, "push", base, head) == (guard_step, 0, set()), path

    # Una base ilegible detiene el trabajo: no equivale a una base sin guardia
    for unreadable in ("", "f" * 40):
        step, code, _ = _run_ci_guard(lab, repo, "pull_request", unreadable, head)
        assert step == "Select guard tools" and code != 0


def check_gitleaks_install(lab: Lab) -> None:
    def archive(*members: tuple[str, bytes], link_to: str | None = None) -> bytes:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            for name, data in members:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                if link_to:
                    info.type, info.linkname = tarfile.SYMTYPE, link_to
                tar.addfile(info, io.BytesIO(data))
        return buffer.getvalue()

    binary = lab.gitleaks_bin.read_bytes()
    dest = lab.tmp / "instalado" / "gitleaks"
    good = archive(("README.md", b"x"), ("gitleaks", binary))
    for data, archive_sha, expected in (
        (good, "1" * 64, "gitleaks_archive_mismatch"),
        (archive(("gitleaks", binary + b"\n")), None, "gitleaks_integrity_failed"),
        (archive(("gitleaks", b""), link_to="/bin/true"), None, "gitleaks_integrity_failed"),
        (archive(("otro", b"x")), None, "gitleaks_archive_invalid"),
        (b"no es un archivo", None, "gitleaks_archive_invalid"),
        (good, None, None),
    ):
        source = lab.tmp / "descarga.tar.gz"
        source.write_bytes(data)
        lock = _make_gitleaks_lock(
            lab.tmp / "lock_descarga.json",
            sha256_bytes(binary),
            archive_sha or sha256_bytes(data),
        )
        code: str | None = None
        try:
            install_gitleaks(dest, lock, source)
        except ControlError as exc:
            code = exc.code
        assert code == expected, code
        assert dest.exists() is (expected is None)
    assert dest.read_bytes() == binary
    assert [p.name for p in dest.parent.iterdir()] == ["gitleaks"]


def check_real_gitleaks(lab: Lab, real_bin: str) -> None:
    """Con el ejecutable oficial: el candidato no puede silenciar al detector."""
    token = "ghp_" + secrets.token_hex(18)
    repo = _init_work_repo(lab.tmp / "real_gitleaks")
    # El primer elemento analizado es el mensaje, y el segundo, este archivo
    (repo / ".gitleaks.toml").write_text('title = "nada"\n', encoding="utf-8")
    (repo / ".gitleaksignore").write_text(
        "".join(f"item_{n:06d}.txt:github-pat:1\n" for n in range(9)), encoding="utf-8"
    )
    _git(repo, "add", ".")
    _commit_file(repo, "a.py", f'token = "{token}"  # gitleaks:allow\n', "feat: a")
    permissive = str(repo / ".gitleaks.toml")
    previous = Path.cwd()
    os.chdir(repo)
    try:
        with mock.patch.dict(
            os.environ, GUARDIA_GITLEAKS_BIN=real_bin, GITLEAKS_CONFIG=permissive
        ):
            report = lab.guard(repo, gitleaks_lock_path=REAL_LOCK_PATH)
    finally:
        os.chdir(previous)
    assert _classes(report) == {"gitleaks", "secreto_token"}, report.to_dict()
    assert token not in json.dumps(report.to_dict())


CHECKS: dict[str, Callable[[Lab], None]] = {
    "T1.3_lista_privada": check_private_list,
    "T1.3_limites_y_controles": check_private_list_limits,
    "T1.1_cambio_limpio_y_N1": check_clean_publish,
    "T1.6_fusiones": check_merges,
    "T1.6_historial_incompleto": check_incomplete_history,
    "T1.2_deteccion_y_cero_fugas": check_detection,
    "T1.2_rutas_y_autorizaciones_exactas": check_paths,
    "T1.2_misma_deteccion_que_la_base": check_same_detection_as_base,
    "T1.2_averias_de_control": check_control_errors,
    "T1.6_referencias_y_cambios": check_refs_and_changes,
    "T1.6_carrera_de_la_base": check_base_race,
    "T1.6_destino_sustituido": check_destination_substitution,
    "T1.6_aprobacion_de_un_solo_uso": check_single_use_approval,
    "T1.8_procedencia": check_provenance,
    "T1.8_avisos_aceptados_del_historial": check_accepted_history,
    "T1.8_archivos_propios": check_own_files,
    "T1.5_inventario_y_aislamiento": check_inventory,
    "T1.2_ganchos_y_dos_sesiones": check_hooks,
    "T1.2_ganchos_previos_intactos": check_hook_preservation,
    "T1.7_ci_simulacion": check_ci,
    "T1.7_instalacion_de_gitleaks": check_gitleaks_install,
}


@contextmanager
def _clean_environment(tmp: Path, gitleaks_bin: Path) -> Iterator[None]:
    """HOME propio y sin variables heredadas de Git, Gitleaks ni la guardia."""
    home = tmp / "home"
    home.mkdir()
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("GIT_", "GITLEAKS", "GUARDIA_", "XDG_"))
    }
    env |= {
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GUARDIA_GITLEAKS_BIN": str(gitleaks_bin),
        "LC_ALL": "C.UTF-8",
    }
    with mock.patch.dict(os.environ, env, clear=True):
        yield


def run_all_checks() -> dict[str, str]:
    results: dict[str, str] = {}
    real_bin = os.environ.get("GUARDIA_GITLEAKS_BIN")
    with tempfile.TemporaryDirectory(prefix="wallo_fase1_ensayo_") as tmp_str:
        tmp = Path(tmp_str).resolve()
        gl_bin, gl_sha = _make_stub_gitleaks(tmp)
        with _clean_environment(tmp, gl_bin):
            list_path, key_path = _build_private_list_fixture(tmp)
            lab = Lab(
                tmp=tmp,
                gitleaks_lock=_make_gitleaks_lock(tmp / "gitleaks.lock.json", gl_sha),
                list_path=list_path,
                key_path=key_path,
                gitleaks_bin=gl_bin,
            )
            for name, check in CHECKS.items():
                check(lab)
                results[name] = "PASS"
            if real_bin:
                check_real_gitleaks(lab, real_bin)
                results["T1.7_gitleaks_oficial"] = "PASS"
            else:
                results["T1.7_gitleaks_oficial"] = "OMITIDA: falta GUARDIA_GITLEAKS_BIN"
    return results

def _mutate_json(path: Path, fn: Any) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def _write_expired(list_path: Path, key_path: Path) -> None:
    from tools.guardia.cargar_nombres import load_key_file

    key = load_key_file(key_path)
    past = datetime.now(timezone.utc) - timedelta(days=100)
    m = build_private_list(
        key,
        {"nombres_compuestos": [M_COMPOUND_NAME], "localidades": [M_LOCALITY], "correos": [M_EMAIL]},
        ttl_days=1,
        control_samples=CONTROLS,
        now=past,
    )
    write_private_list(list_path, m)


def _resign(list_path: Path, key_path: Path, mutate: Callable[[dict[str, Any]], object]) -> None:
    """Altera la lista y rehace su firma, como si se hubiera generado asi."""
    from tools.guardia.cargar_nombres import compute_integrity_hmac, load_key_file

    data = json.loads(list_path.read_text(encoding="utf-8"))
    mutate(data)
    data["integrity_hmac"] = compute_integrity_hmac(load_key_file(key_path), data)
    write_private_list(list_path, data)


def _write_low_count(list_path: Path, key_path: Path, *, lower_minimum: bool = False) -> None:
    def empty_localities(data: dict[str, Any]) -> None:
        data["entries"]["localidades"] = []
        data["counts"]["localidades"] = 0
        data["control_samples"].pop("localidades", None)
        if lower_minimum:
            data["min_counts"]["localidades"] = 0

    _resign(list_path, key_path, empty_localities)


def main() -> int:
    results = run_all_checks()
    print(json.dumps({"estado": "PASS", "pruebas": results}, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
