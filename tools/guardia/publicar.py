#!/usr/bin/env python3
"""T1.6 — Publicador aislado con revision exacta de historial y aprobacion de un solo uso.

Reglas (H-01, H-03, H-04, N1, P2, P3, P5):
- Nunca ejecuta Makefile, scripts ni ganchos procedentes del repositorio candidato, ni acepta
  que la herramienta, sus huellas o su lista privada esten dentro de el.
- Verifica URL exacta del destino, referencia permitida y ultimo commit de esa referencia en
  el receptor. Para el destino publico solo permite avance fast-forward de refs/heads/main
  (sin otras ramas, sin etiquetas, sin borrados).
- Ninguna configuracion de Git del usuario, del sistema o del candidato puede redirigir la URL.
- Enumera exactamente los commits alcanzables desde candidate_sha que faltan EN ESE
  DESTINO (rev-list candidate ^base), aunque el remoto privado ya conozca esos commits.
- Revisa metadatos, rutas, contenidos de TODOS los commits pendientes y el arbol final
  con ambos detectores (guardia + lista privada obligatoria + Gitleaks verificado).
- Sin aprobacion no hay entrega. La funcion que la consume la aporta quien instala el
  ejecutor (ver `aprobacion.py`) y recibe el alcance exacto: destino, nombre_destino, rama,
  base_sha, candidato_sha y digest_commits. La caducidad y el uso unico los garantiza el
  broker en el mismo paso en que la entrega se ejecuta.
- Condiciona la actualizacion al valor esperado en el receptor (--force-with-lease) y
  verifica el estado final recibido.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from tools.guardia.guard import (
    EXIT_ACCEPTED,
    EXIT_AUTH_ERROR,
    EXIT_CONTROL_ERROR,
    ControlError,
    run_guard,
)

GIT_TIMEOUT_SECONDS = 300

Result = tuple[int, dict[str, Any]]
Deliver = Callable[[], dict[str, Any]]
# Consume la aprobacion de ese alcance exacto y, solo si lo consigue, llama a `deliver`.
# Lanza ApprovalDenied si no esta autorizado y cualquier otro error si no pudo comprobarlo.
ApprovalConsumer = Callable[[dict[str, "str | None"], Deliver], object]


class ApprovalDenied(Exception):
    """No hay una aprobacion vigente y sin usar para este alcance."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class DeliveryFailed(Exception):
    """La entrega aprobada no se completo."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class _Rejected(Exception):
    def __init__(self, motivo: str) -> None:
        self.motivo = motivo
        super().__init__(motivo)


@dataclass(frozen=True)
class DestinationPolicy:
    name: str
    url: str
    is_public: bool
    allowed_refs: tuple[str, ...]
    allow_delete: bool = False
    allow_tags: bool = False
    require_fast_forward: bool = True
    require_anonymous_email: bool = True


@dataclass(frozen=True)
class PublishPlan:
    destination_name: str
    destination_url: str
    target_ref: str
    base_sha: str | None
    candidate_sha: str
    commits_to_send: tuple[str, ...]
    commits_digest: str


def approval_scope(plan: PublishPlan) -> dict[str, str | None]:
    """Parametros exactos de ``publicar_en_github`` que se solicitan, aprueban y consumen."""
    return {
        "destino": plan.destination_url,
        "nombre_destino": plan.destination_name,
        "rama": plan.target_ref,
        "base_sha": plan.base_sha,
        "candidato_sha": plan.candidate_sha,
        "digest_commits": plan.commits_digest,
    }


def summarize_for_owner(plan: PublishPlan) -> str:
    """Resumen para el canal de aprobacion del propietario (sin datos sensibles)."""
    return json.dumps(
        {**approval_scope(plan), "commits_pendientes": len(plan.commits_to_send)},
        ensure_ascii=True,
    )


# ── Git aislado ──


def _isolated_env(publisher_env: dict[str, str] | None, protocol: str) -> dict[str, str]:
    """Entorno minimo. Descarta la configuracion que podria cambiar el destino (insteadOf...).

    De las variables GIT_* del publicador solo admite GIT_ASKPASS, que entrega la credencial.
    """
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}
    for name, value in (publisher_env or {}).items():
        if name == "GIT_ASKPASS" or not name.startswith("GIT_"):
            env[name] = value
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_ALLOW_PROTOCOL=protocol,
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        LC_ALL="C",
        LANGUAGE="",
    )
    return env


def _git_isolated(
    cwd: Path,
    *args: str,
    publisher_env: dict[str, str] | None = None,
    protocol: str = "file",
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            [
                "git",
                "-c", "core.hooksPath=/dev/null",
                "-c", "protocol.version=2",
                "-c", "http.followRedirects=false",
                "-C", str(cwd),
                *args,
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=_isolated_env(publisher_env, protocol),
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ControlError("git_unavailable", "Git no ha respondido.") from exc


def _require_git(motivo: str, cwd: Path, *args: str, **kwargs: Any) -> bytes:
    proc = _git_isolated(cwd, *args, **kwargs)
    if proc.returncode != 0:
        raise ControlError(motivo, "Fallo de Git durante la publicacion.")
    return proc.stdout


def _destination_protocol(url: str) -> str | None:
    """Protocolo de una URL admitida, o None. Solo https sin credenciales o ruta local exacta."""
    if not url or not url.isprintable() or any(ch.isspace() for ch in url):
        return None
    try:
        parts = urlsplit(url)
        has_userinfo = "@" in parts.netloc
    except ValueError:
        return None
    if parts.scheme == "https":
        exact = parts.hostname and parts.path.strip("/") and not (parts.query or parts.fragment)
        return "https" if exact and not has_userinfo else None
    path = Path(url)
    # Un enlace simbolico permitiria cambiar el receptor sin cambiar la URL aprobada.
    if path.is_absolute() and os.path.realpath(path) == url and path.is_dir():
        return "file"
    return None


def _require_destination(policy: DestinationPolicy) -> str:
    protocol = _destination_protocol(policy.url)
    if protocol is None:
        raise _Rejected("destination_not_allowed")
    return protocol


def _remote_ref_sha(
    stage: Path, policy: DestinationPolicy, target_ref: str, publisher_env: dict[str, str] | None
) -> str | None:
    out = _require_git(
        "remote_unreachable", stage, "ls-remote", "--", policy.url, target_ref,
        publisher_env=publisher_env, protocol=_require_destination(policy),
    )
    for line in out.decode("utf-8", errors="replace").splitlines():
        oid, _, ref = line.partition("\t")
        if ref == target_ref:
            if not re.fullmatch(r"[0-9a-f]{40,64}", oid):
                raise ControlError("remote_unreachable", "Respuesta no valida del destino.")
            return oid
    return None


def _validate_policy_for_ref(policy: DestinationPolicy, target_ref: str, delete: bool) -> str | None:
    if delete and not policy.allow_delete:
        return "delete_forbidden"
    if target_ref.startswith("refs/tags/") and not policy.allow_tags:
        return "tags_forbidden"
    if policy.is_public and target_ref != "refs/heads/main":
        return "public_only_main"
    if target_ref not in policy.allowed_refs:
        return "ref_not_allowed"
    return None


def _require_external_controls(source_repo: Path, controls: list[Path]) -> None:
    """El candidato no puede aportar la herramienta ni los datos con los que se le revisa."""
    roots = {source_repo.resolve()}
    top = _git_isolated(source_repo, "rev-parse", "--show-toplevel")
    if top.returncode == 0 and top.stdout.strip():
        roots.add(Path(os.fsdecode(top.stdout.rstrip(b"\n"))).resolve())
    for control in [Path(__file__), *controls]:
        if any(control.resolve().is_relative_to(root) for root in roots):
            raise ControlError(
                "control_inside_candidate", "Un control de la guardia pertenece al candidato."
            )


def _init_stage(tmp: str) -> Path:
    stage = Path(tmp) / "stage"
    stage.mkdir(mode=0o700)
    _require_git("stage_init_failed", stage, "init", "--quiet", "--bare", "--template=")
    return stage


def _failure(exc: ControlError | _Rejected) -> Result:
    if isinstance(exc, _Rejected):
        return EXIT_AUTH_ERROR, {"estado": "rechazo_autorizacion", "motivo": exc.motivo}
    return EXIT_CONTROL_ERROR, {"estado": "averia_control", "motivo": exc.code}


# ── Revision ──


def _inspect(
    stage: Path,
    *,
    source_repo: Path,
    candidate_ref: str,
    policy: DestinationPolicy,
    target_ref: str,
    provenance_path: Path,
    gitleaks_lock_path: Path,
    private_list_path: Path,
    private_key_path: Path,
    delete: bool = False,
    publisher_env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], PublishPlan | None]:
    """Reune en ``stage`` lo que llegaria al destino y lo revisa por completo."""
    ref_err = _validate_policy_for_ref(policy, target_ref, delete)
    if ref_err is not None:
        raise _Rejected(ref_err)
    protocol = _require_destination(policy)
    _require_external_controls(
        source_repo, [provenance_path, gitleaks_lock_path, private_list_path, private_key_path]
    )

    candidate_sha = (
        _require_git(
            "candidate_not_found", source_repo,
            "rev-parse", "--verify", "--quiet", "--end-of-options", f"{candidate_ref}^{{commit}}",
        )
        .decode("ascii")
        .strip()
    )
    # Un origen superficial no permite conocer todo lo que se enviaria.
    shallow = _require_git(
        "incomplete_history", source_repo, "rev-parse", "--is-shallow-repository"
    )
    if shallow.strip() != b"false":
        raise ControlError("incomplete_history", "Historial de origen incompleto.")

    base_sha = _remote_ref_sha(stage, policy, target_ref, publisher_env)

    # Se trabaja sobre una copia propia de los objetos, sin confiar en las referencias del origen.
    _require_git(
        "candidate_fetch_failed", stage, "fetch", "--quiet", "--no-tags", "--",
        str(source_repo.resolve()), f"{candidate_sha}:refs/guardia/candidate",
    )
    rev_range = [candidate_sha]
    if base_sha is not None:
        _require_git(
            "base_fetch_failed", stage, "fetch", "--quiet", "--no-tags", "--",
            policy.url, f"{target_ref}:refs/guardia/base",
            publisher_env=publisher_env, protocol=protocol,
        )
        fetched = _require_git("base_fetch_failed", stage, "rev-parse", "refs/guardia/base")
        if fetched.decode("ascii").strip() != base_sha:
            raise _Rejected("remote_base_changed_during_review")
        if policy.require_fast_forward:
            ancestor = _git_isolated(stage, "merge-base", "--is-ancestor", base_sha, candidate_sha)
            if ancestor.returncode == 1:
                raise _Rejected("not_fast_forward")
            if ancestor.returncode != 0:
                raise ControlError("rev_list_failed", "No se pudo comparar con la base.")
        rev_range.append(f"^{base_sha}")

    commits = tuple(
        _require_git("rev_list_failed", stage, "rev-list", "--topo-order", *rev_range)
        .decode("ascii")
        .split()
    )
    if not commits:
        raise _Rejected("nothing_to_publish")

    # Modo publish-check: lista privada y Gitleaks obligatorios
    report = run_guard(
        mode="publish-check",
        repo=stage,
        provenance_path=provenance_path,
        gitleaks_lock_path=gitleaks_lock_path,
        private_list_path=private_list_path,
        private_key_path=private_key_path,
        candidate=candidate_sha,
        base=base_sha,
        require_anonymous_email=policy.require_anonymous_email,
        scan_final_tree=True,
        allow_without_private_list=False,
    )
    if report.codigo_salida == EXIT_ACCEPTED and report.commits_revisados != len(commits):
        raise ControlError("incomplete_history", "No se han revisado todos los commits.")

    plan = PublishPlan(
        destination_name=policy.name,
        destination_url=policy.url,
        target_ref=target_ref,
        base_sha=base_sha,
        candidate_sha=candidate_sha,
        commits_to_send=commits,
        commits_digest=hashlib.sha256("\n".join(commits).encode("ascii")).hexdigest(),
    )
    details: dict[str, Any] = {
        "estado": report.estado,
        **approval_scope(plan),
        "commits_pendientes_recuento": len(commits),
        "commits_pendientes": list(commits),
        "informe_guardia": report.to_dict(),
    }
    accepted = report.codigo_salida == EXIT_ACCEPTED
    return report.codigo_salida, details, plan if accepted else None


def prepare_and_inspect(
    *,
    source_repo: Path,
    candidate_ref: str,
    policy: DestinationPolicy,
    target_ref: str,
    provenance_path: Path,
    gitleaks_lock_path: Path,
    private_list_path: Path,
    private_key_path: Path,
    delete: bool = False,
    publisher_env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], PublishPlan | None]:
    """Inspecciona el conjunto exacto de commits que llegaria al destino. No envia nada."""
    with tempfile.TemporaryDirectory(prefix="guardia_pub_") as tmp:
        try:
            return _inspect(
                _init_stage(tmp),
                source_repo=source_repo,
                candidate_ref=candidate_ref,
                policy=policy,
                target_ref=target_ref,
                provenance_path=provenance_path,
                gitleaks_lock_path=gitleaks_lock_path,
                private_list_path=private_list_path,
                private_key_path=private_key_path,
                delete=delete,
                publisher_env=publisher_env,
            )
        except (ControlError, _Rejected) as exc:
            return *_failure(exc), None


# ── Entrega ──


def _push(
    stage: Path,
    policy: DestinationPolicy,
    plan: PublishPlan,
    publisher_env: dict[str, str] | None,
) -> Result:
    """Envia el objeto revisado, condicionado a la base aprobada, y comprueba el resultado."""
    if _remote_ref_sha(stage, policy, plan.target_ref, publisher_env) != plan.base_sha:
        raise _Rejected("remote_base_changed_after_approval")
    proc = _git_isolated(
        stage,
        "push",
        "--quiet",
        "--atomic",
        "--no-follow-tags",
        f"--force-with-lease={plan.target_ref}:{plan.base_sha or ''}",
        "--",
        policy.url,
        f"{plan.candidate_sha}:{plan.target_ref}",
        publisher_env=publisher_env,
        protocol=_require_destination(policy),
    )
    try:
        final_sha = _remote_ref_sha(stage, policy, plan.target_ref, publisher_env)
    except ControlError as exc:
        raise ControlError("final_state_unknown", "No se pudo comprobar el receptor.") from exc
    if proc.returncode != 0:
        reason = proc.stderr.decode("utf-8", errors="replace").lower()
        denied = any(
            word in reason for word in ("permission", "denied", "authorized", "stale info", "rejected")
        )
        return (
            EXIT_AUTH_ERROR if denied else EXIT_CONTROL_ERROR,
            {
                "estado": "rechazo_autorizacion" if denied else "averia_control",
                "motivo": "remote_rejected_push" if denied else "push_failed",
                "receptor_intacto": final_sha == plan.base_sha,
            },
        )
    if final_sha != plan.candidate_sha:
        raise ControlError("final_remote_sha_mismatch", "El receptor no tiene el commit aprobado.")
    return (
        EXIT_ACCEPTED,
        {
            "estado": "aceptado",
            "enviado": True,
            **approval_scope(plan),
            "sha_final_receptor": final_sha,
            "commits_enviados_recuento": len(plan.commits_to_send),
        },
    )


def execute_approved_publish(
    *,
    source_repo: Path,
    policy: DestinationPolicy,
    plan: PublishPlan,
    consume_approval: ApprovalConsumer | None,
    provenance_path: Path,
    gitleaks_lock_path: Path,
    private_list_path: Path,
    private_key_path: Path,
    publisher_env: dict[str, str] | None = None,
) -> Result:
    """Repite la revision y envia ``plan`` solo si se consume una aprobacion para el.

    ``consume_approval`` la fija quien instala el ejecutor, nunca el candidato ni el agente.
    """
    if consume_approval is None:
        return _failure(_Rejected("approval_required"))
    if (plan.destination_name, plan.destination_url) != (policy.name, policy.url):
        return _failure(_Rejected("destination_mismatch"))

    with tempfile.TemporaryDirectory(prefix="guardia_pub_") as tmp:
        try:
            stage = _init_stage(tmp)
            code, details, current = _inspect(
                stage,
                source_repo=source_repo,
                candidate_ref=plan.candidate_sha,
                policy=policy,
                target_ref=plan.target_ref,
                provenance_path=provenance_path,
                gitleaks_lock_path=gitleaks_lock_path,
                private_list_path=private_list_path,
                private_key_path=private_key_path,
                publisher_env=publisher_env,
            )
            if details["base_sha"] != plan.base_sha:
                raise _Rejected("remote_base_changed_after_approval")
            if current is None:
                return code, details
            if current != plan:
                raise _Rejected("candidate_or_history_changed_after_approval")
        except (ControlError, _Rejected) as exc:
            return _failure(exc)

        # Ultimo paso: consumir la aprobacion y enviar, desde la misma copia ya revisada.
        outcome: Result | None = None
        may_deliver = True

        def deliver() -> dict[str, Any]:
            nonlocal outcome, may_deliver
            if not may_deliver:
                raise DeliveryFailed("delivery_already_closed")
            may_deliver = False
            try:
                outcome = _push(stage, policy, current, publisher_env)
            except (ControlError, _Rejected) as exc:
                outcome = _failure(exc)
            if outcome[0] != EXIT_ACCEPTED:
                raise DeliveryFailed(outcome[1]["motivo"])
            return dict(outcome[1])

        refusal: Result | None = None
        try:
            consume_approval(approval_scope(current), deliver)
        except ApprovalDenied as exc:
            refusal = _failure(_Rejected("approval_denied"))
            refusal[1]["codigo_aprobacion"] = exc.code
        except Exception:
            refusal = _failure(ControlError("approval_service_error", "Aprobacion no comprobada."))
        may_deliver = False

        if outcome is None:
            return refusal or _failure(_Rejected("approval_not_consumed"))
        if refusal is not None and outcome[0] == EXIT_ACCEPTED:
            # Lo ocurrido en el receptor prevalece, pero falta la constancia del broker.
            outcome[1]["registro_aprobacion"] = "incompleto"
        return outcome
