#!/usr/bin/env python3
"""T1.2 y T1.8 — Guardia de privacidad, secretos y procedencia de Wallo.

Distingue siempre:
- 0 (aceptado): revisado completamente sin hallazgos ni averias.
- 2 (deteccion): contenido, ruta, metadato o procedencia bloqueado por regla.
- 3 (averia_control): falta detector, configuracion invalida, lista privada invalida,
  modo desconocido, lectura incompleta o historial incompleto.
- 4 (rechazo_autorizacion): actor, referencia o aprobacion no permitida.

Reglas de salida (N2, P4):
- Nunca emite marcadores, fragmentos, claves, rutas ni nombres de referencias en claro
  (pueden contener datos sensibles). Solo emite clase, regla y referencia opaca.

Revision de historial (N1, P3):
- Cada fusion se compara con todos sus padres, de modo que tambien se revisa lo que solo
  existe en la fusion aunque se retire despues.
- Antes de aceptar, se contrasta lo revisado con todos los objetos que Git enviaria. Si
  falta alguno, el resultado es una averia de control, nunca una aceptacion.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tools.guardia.cargar_nombres import (
    PrivateListError,
    PrivateListMatcher,
    load_and_verify_private_list,
)

EXIT_ACCEPTED = 0
EXIT_DETECTION = 2
EXIT_CONTROL_ERROR = 3
EXIT_AUTH_ERROR = 4

# Codigo propio para hallazgos: Gitleaks usa 1 tambien para sus errores internos.
GITLEAKS_LEAKS_EXIT = 42

VALID_MODES = ("pre-commit", "pre-push", "publish-check", "ci")

KNOWN_LIMITATIONS = [
    "Los nombres propios desconocidos ausentes de la lista privada requieren revision humana.",
    "Las imagenes y binarios no se analizan semanticamente; requieren procedencia y SHA-256 aprobados.",
    "El texto ambiguo libre de patrones o marcadores conocidos requiere revision privada del cambio.",
]

# Extensiones rechazadas por defecto salvo autorizacion por ruta + SHA-256 en procedencia.json
DISALLOWED_EXTENSIONS = {
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".crt", ".der",
    ".sql", ".dump", ".bak", ".backup", ".sqlite", ".sqlite3", ".db",
    ".parquet", ".feather", ".arrow", ".orc", ".avro", ".hdf5", ".h5",
    ".csv", ".tsv", ".xls", ".xlsx", ".ods", ".doc", ".docx", ".pdf",
    ".xml", ".pkl", ".pickle", ".joblib", ".npy", ".npz", ".onnx", ".pt", ".bin",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tiff", ".svgz",
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".age", ".gpg",
    ".log", ".har", ".pcap", ".pcapng",
}

_ENV_FILE_RE = re.compile(r"(^|/)\.env(\..+)?$", re.IGNORECASE)

FORBIDDEN_PATH_PATTERNS = [
    re.compile(r"(^|/)docs/seguridad(/|$)", re.IGNORECASE),
    re.compile(r"(^|/)Backend/keys(/|$)", re.IGNORECASE),
    re.compile(r"(^|/)Backend/data/models(/|$)", re.IGNORECASE),
    re.compile(r"(^|/)Backend/data/diagnostico_.*\.csv$", re.IGNORECASE),
    re.compile(r"(^|/)AGENTS(\.[^/]+)?\.md$", re.IGNORECASE),
    re.compile(r"(^|/)CLAUDE\.md$", re.IGNORECASE),
    re.compile(r"(^|/)PROJECT_STATUS\.md$", re.IGNORECASE),
    re.compile(r"(^|/)(id_rsa|id_ed25519|id_ecdsa)(\.pub)?$", re.IGNORECASE),
    re.compile(r"(^|/)(backups|exports|dumps)(/|$)", re.IGNORECASE),
]

ALLOWED_ENV_EXAMPLES = {".env.example", ".env.demo.example"}

# Patrones genericos de secretos y datos financieros
_IBAN_RE = re.compile(r"\b([A-Z]{2}[0-9]{2}[A-Z0-9]{11,30})\b")
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_DNI_RE = re.compile(r"\b([0-9]{8})([A-HJ-NP-TV-Z])\b")
_NIE_RE = re.compile(r"\b([XYZ])([0-9]{7})([A-HJ-NP-TV-Z])\b")
_EMAIL_RE = re.compile(
    r"\b([A-Za-z0-9._%+-]+(?:\[bot\])?)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"
)

_SECRET_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("clave_privada", "private_key_pem", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("secreto_token", "github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("secreto_token", "github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("secreto_token", "aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("secreto_token", "stripe_live_key", re.compile(r"\bsk_live_[0-9a-zA-Z]{16,}\b")),
    ("secreto_token", "slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("secreto_token", "openai_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("secreto_token", "bearer_jwt_real", re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\b")),
    (
        "secreto_asignacion",
        "hardcoded_secret_assignment",
        re.compile(
            r"(?i)\b(?:jwt_secret_key|investments_encryption_key|tiingo_api_token|enable_banking_private_key)\s*[:=]"
            # Una variable vacia seguida de otra variable en la linea siguiente no es un secreto.
            r"(?![ \t]*\r?\n\s*(?-i:[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)[ \t]*=)"
            r"\s*['\"]?(?!change-me|put-a-long|your-|test-|demo-|lab-|dummy-|placeholder|example|\$\{)([A-Za-z0-9+/=_-]{24,})['\"]?"
        ),
    ),
]

_SHA256_RE = re.compile(r"[0-9a-f]{64}")

# Linea de firma de un commit: un nombre sencillo, el correo entre angulos y nada mas
_SIGNATURE_RE = re.compile(
    r"(?:Signed-off-by|Co-[Aa]uthored-[Bb]y): [A-Za-z0-9 .\[\]-]+ <([^<>\s]+)>"
)
# Apartados de procedencia.json con los archivos exactos en los que vale cada huella
_EXAMPLE_SECTIONS = ("ibans_ejemplo_tests", "tarjetas_ejemplo_tests")

_DNI_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"


@dataclass(frozen=True)
class Finding:
    clase: str
    regla: str
    alcance: str
    ref_opaca: str


@dataclass
class GuardReport:
    estado: str  # aceptado | deteccion | averia_control | rechazo_autorizacion
    modo: str
    codigo_salida: int
    archivos_revisados: int = 0
    commits_revisados: int = 0
    referencias_revisadas: int = 0
    hallazgos: list[Finding] = field(default_factory=list)
    errores_control: list[dict[str, str]] = field(default_factory=list)
    limitaciones_conocidas: list[str] = field(default_factory=lambda: list(KNOWN_LIMITATIONS))

    def to_dict(self) -> dict[str, Any]:
        return {
            "estado": self.estado,
            "modo": self.modo,
            "codigo_salida": self.codigo_salida,
            "archivos_revisados": self.archivos_revisados,
            "commits_revisados": self.commits_revisados,
            "referencias_revisadas": self.referencias_revisadas,
            "hallazgos": [asdict(h) for h in self.hallazgos],
            "errores_control": self.errores_control,
            "limitaciones_conocidas": self.limitaciones_conocidas,
        }


class ControlError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def opaque_ref(kind: str, raw: str) -> str:
    """Devuelve una referencia opaca determinista sin exponer el texto o ruta original."""
    digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"{kind}:{digest}"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _valid_iban_mod97(iban: str) -> bool:
    if len(iban) < 15 or len(iban) > 34:
        return False
    rearranged = iban[4:] + iban[:4]
    expanded = []
    for ch in rearranged:
        if ch.isdigit():
            expanded.append(ch)
        elif "A" <= ch <= "Z":
            expanded.append(str(ord(ch) - 55))
        else:
            return False
    return int("".join(expanded)) % 97 == 1


def _valid_luhn(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    if len(set(digits)) == 1:
        return False
    # Prefijos reales de tarjetas: Visa (4), Mastercard (51-55, 2221-2720), Amex (34, 37), Discover (6011, 65)
    valid_prefix = (
        digits.startswith("4")
        or digits[:2] in {"34", "37", "51", "52", "53", "54", "55", "65"}
        or digits.startswith("6011")
        or (2221 <= int(digits[:4]) <= 2720)
    )
    if not valid_prefix:
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _valid_spanish_dni(digits: str, letter: str) -> bool:
    return _DNI_LETTERS[int(digits) % 23] == letter


def _valid_spanish_nie(prefix: str, digits: str, letter: str) -> bool:
    mapping = {"X": "0", "Y": "1", "Z": "2"}
    return _DNI_LETTERS[int(mapping[prefix] + digits) % 23] == letter


def load_provenance(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ControlError("provenance_missing", "Falta el manifiesto de procedencia.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ControlError(
            "provenance_invalid", "Manifiesto de procedencia ilegible o invalido."
        ) from exc
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ControlError(
            "provenance_version", "Version invalida del manifiesto de procedencia."
        )
    approved = data.get("archivos_autorizados")
    if not isinstance(approved, dict):
        raise ControlError(
            "provenance_schema", "Falta archivos_autorizados en procedencia.json."
        )
    # Cada autorizacion cubre una version concreta ya revisada, nunca una ruta entera.
    accepted = data.get("avisos_historial_aceptados", [])
    if not isinstance(accepted, list) or not all(
        isinstance(entry, dict)
        and all(isinstance(entry.get(key), str) and entry[key] for key in ("regla", "ruta"))
        for entry in accepted
    ):
        raise ControlError(
            "provenance_schema",
            "avisos_historial_aceptados debe indicar la regla y la ruta exactas de cada aviso.",
        )
    authors = data.get("correos_autor_publicados") or {}
    fingerprints = [
        entry.get("sha256") if isinstance(entry, dict) and entry.get("revisado") is True else None
        for entry in [*approved.values(), *accepted]
    ] + (list(authors.get("huellas_sha256") or []) if isinstance(authors, dict) else [None])
    for section in _EXAMPLE_SECTIONS:
        cfg = data.get(section, {"rutas_por_huella": {}})
        by_fingerprint = cfg.get("rutas_por_huella") if isinstance(cfg, dict) else None
        if not isinstance(by_fingerprint, dict) or not all(
            isinstance(paths, list)
            and paths
            and all(isinstance(path, str) and path and not path.endswith("/") for path in paths)
            for paths in by_fingerprint.values()
        ):
            raise ControlError(
                "provenance_schema",
                f"{section} debe indicar los archivos exactos de cada huella.",
            )
        fingerprints += list(by_fingerprint)
    if not all(isinstance(fp, str) and _SHA256_RE.fullmatch(fp) for fp in fingerprints):
        raise ControlError(
            "provenance_schema",
            "Autorizacion sin huella SHA-256 valida o sin revisar en procedencia.json.",
        )
    service_emails = data.get("correos_servicio_metadatos")
    if service_emails is not None:
        if not isinstance(service_emails, list) or not all(
            isinstance(item, dict)
            and isinstance(item.get("local"), str)
            and isinstance(item.get("dominio"), str)
            and bool(item["local"])
            and "." in item["dominio"]
            and "@" not in item["local"]
            and "@" not in item["dominio"]
            and "*" not in item["local"]
            and "*" not in item["dominio"]
            and not any(ch.isspace() for ch in item["local"] + item["dominio"])
            for item in service_emails
        ):
            raise ControlError(
                "provenance_schema",
                "correos_servicio_metadatos debe contener pares exactos {local, dominio}.",
            )
    return data


def _allowed_service_emails(provenance: dict[str, Any]) -> set[str]:
    entries = provenance.get("correos_servicio_metadatos") or []
    return {
        f"{item['local']}@{item['dominio']}".strip().casefold()
        for item in entries
        if isinstance(item, dict)
        and isinstance(item.get("local"), str)
        and isinstance(item.get("dominio"), str)
    }


def _is_approved_email(email: str, provenance: dict[str, Any]) -> bool:
    """Direccion completa y exacta de servicio, o de autor ya publicado."""
    published = provenance.get("correos_autor_publicados") or {}
    return email in _allowed_service_emails(provenance) or sha256_bytes(
        email.encode("utf-8", errors="replace")
    ) in (published.get("huellas_sha256") or [])


def normalize_repo_path(rel_path: str) -> str:
    """Quita solo prefijos ``./`` completos: el punto de un archivo oculto es parte del nombre."""
    while rel_path.startswith("./"):
        rel_path = rel_path[2:].lstrip("/")
    return rel_path


def _comparable_path(rel_path: str) -> str:
    """Forma de la ruta para reglas de bloqueo, sin disfraces de separador ni invisibles."""
    folded = unicodedata.normalize("NFKC", normalize_repo_path(rel_path)).replace("\\", "/")
    visible = "".join(ch for ch in folded if unicodedata.category(ch) not in {"Cc", "Cf"})
    return "/".join(part.strip() for part in visible.split("/"))


def _path_extension(rel_path: str) -> str:
    """Extension en minusculas, incluida la de archivos ocultos como ``.pem``."""
    _, dot, ext = _comparable_path(rel_path).rsplit("/", 1)[-1].rpartition(".")
    return f".{ext.lower()}" if dot else ""


def _is_forbidden_path(rel_path: str) -> bool:
    path = _comparable_path(rel_path)
    if any(pat.search(path) for pat in FORBIDDEN_PATH_PATTERNS):
        return True
    return (
        _ENV_FILE_RE.search(path) is not None
        and path.rsplit("/", 1)[-1] not in ALLOWED_ENV_EXAMPLES
    )


def _allowed_example(
    section: str, rel_path: str, value: str, provenance: dict[str, Any]
) -> bool:
    """Numero de ejemplo autorizado por su valor exacto y solo en sus propios archivos."""
    by_fingerprint = (provenance.get(section) or {}).get("rutas_por_huella") or {}
    paths = by_fingerprint.get(sha256_bytes(value.encode("utf-8"))) or []
    return normalize_repo_path(rel_path) in paths


def _stands_alone(match: re.Match[str]) -> bool:
    """Lo mas cercano a cada lado de su linea, sin contar signos ni espacios, no es una cifra.

    Si lo es, podria ser parte de otro numero que el detector no reconoce por si solo.
    """
    before = match.string[: match.start()].rpartition("\n")[2]
    after = match.string[match.end() :].partition("\n")[0]
    return not (re.search(r"\d[\W_]*\Z", before) or re.match(r"[\W_]*\d", after))


def _has_personal_email(text: str, provenance: dict[str, Any]) -> bool:
    """Algun correo fuera de los dominios sinteticos. No conoce ninguna otra excepcion."""
    allowed_domains = {
        d.casefold() for d in (provenance.get("dominios_correo_sinteticos") or [])
    }
    domains = (match.group(2).casefold() for match in _EMAIL_RE.finditer(text))
    return any(
        domain not in allowed_domains and not domain.endswith(".example.com")
        for domain in domains
    )


def _without_accepted(
    findings: list[Finding], contents: dict[str, tuple[str, str]], provenance: dict[str, Any]
) -> list[Finding]:
    """Retira los avisos del historial ya aceptados: misma regla, ruta y contenido exactos.

    ``contents``: ruta y SHA-256 de cada archivo revisado, por su referencia opaca. Se aplica
    al terminar, asi que no cambia lo que se detecta. Otra version del archivo vuelve a avisar.
    """
    accepted = {
        (entry["regla"], entry["ruta"], entry["sha256"])
        for entry in provenance.get("avisos_historial_aceptados", [])
    }
    return [
        finding
        for finding in findings
        if (finding.regla, *contents.get(finding.ref_opaca, ())) not in accepted
    ]


def scan_text_generic(
    text: str,
    rel_path: str,
    alcance: str,
    ref: str,
    provenance: dict[str, Any],
    *,
    check_emails: bool = True,
) -> list[Finding]:
    """Ejecuta detectores genericos sobre texto completo sin reflejar marcadores."""
    findings: list[Finding] = []
    seen_rules: set[tuple[str, str]] = set()

    def add(clase: str, regla: str) -> None:
        key = (clase, regla)
        if key not in seen_rules:
            seen_rules.add(key)
            findings.append(Finding(clase=clase, regla=regla, alcance=alcance, ref_opaca=ref))

    # 1. Secretos
    for clase, regla, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            add(clase, regla)

    # 2. IBAN (mod-97 valido)
    for match in _IBAN_RE.finditer(text):
        iban = match.group(1)
        if _valid_iban_mod97(iban) and not _allowed_example(
            "ibans_ejemplo_tests", rel_path, iban, provenance
        ):
            add("iban", "iban_mod97")
            break

    # 3. Tarjetas (Luhn valido)
    for match in _CARD_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"[ -]", "", match.group(0))
        if _valid_luhn(digits) and not (
            _allowed_example("tarjetas_ejemplo_tests", rel_path, digits, provenance)
            and _stands_alone(match)
        ):
            add("tarjeta", "pan_luhn")
            break

    # 4. DNI / NIE espanol
    for match in _DNI_RE.finditer(text):
        if _valid_spanish_dni(match.group(1), match.group(2)):
            add("identificador_personal", "dni_es")
            break
    for match in _NIE_RE.finditer(text):
        if _valid_spanish_nie(match.group(1), match.group(2), match.group(3)):
            add("identificador_personal", "nie_es")
            break

    # 5. Correos no sinteticos
    if check_emails and _has_personal_email(text, provenance):
        add("correo_personal", "email_no_sintetico")

    return findings


def scan_private_list(
    text: str,
    alcance: str,
    ref: str,
    matcher: PrivateListMatcher | None,
) -> list[Finding]:
    if matcher is None:
        return []
    return [
        Finding(
            clase=f"lista_privada:{clase}",
            regla="hmac_lista_privada",
            alcance=alcance,
            ref_opaca=ref,
        )
        for clase in matcher.match_text(text)
    ]


def scan_blob(
    rel_path: str,
    content: bytes,
    provenance: dict[str, Any],
    matcher: PrivateListMatcher | None,
    *,
    ref_override: str | None = None,
) -> list[Finding]:
    """Analiza ruta y contenido completo de un objeto/archivo."""
    norm_path = normalize_repo_path(rel_path)
    path_ref = ref_override or opaque_ref("path", norm_path)
    obj_ref = ref_override or opaque_ref("obj", f"{norm_path}:{sha256_bytes(content)}")
    findings: list[Finding] = []

    # 1. Ruta prohibida
    if _is_forbidden_path(norm_path):
        findings.append(
            Finding(
                clase="ruta_prohibida",
                regla="patron_ruta_privada",
                alcance="ruta",
                ref_opaca=path_ref,
            )
        )

    if any("\udc80" <= ch <= "\udcff" for ch in norm_path):
        findings.append(
            Finding(
                clase="formato_sin_revisar",
                regla="ruta_no_utf8",
                alcance="ruta",
                ref_opaca=path_ref,
            )
        )

    # 2. Analizar nombre/ruta con detectores genericos y lista privada
    findings.extend(
        scan_text_generic(norm_path, norm_path, "ruta", path_ref, provenance)
    )
    findings.extend(scan_private_list(norm_path, "ruta", path_ref, matcher))

    # 3. Procedencia para extensiones restringidas o binarios
    ext = _path_extension(norm_path)
    is_binary = b"\x00" in content
    approved_map = provenance.get("archivos_autorizados") or {}
    approved_entry = approved_map.get(norm_path)
    actual_sha = sha256_bytes(content)

    if approved_entry is not None:
        expected_sha = approved_entry.get("sha256")
        if expected_sha != actual_sha:
            findings.append(
                Finding(
                    clase="procedencia_modificada",
                    regla="sha256_procedencia",
                    alcance="procedencia",
                    ref_opaca=obj_ref,
                )
            )
            return findings
        # Archivo binario con procedencia aprobada y huella exacta -> aceptado sin texto
        if is_binary:
            return findings
        # Si es texto (ej. statement.xml), sigue el analisis de texto, salvo datos
        # aplazados que esten congelados por huella exacta en procedencia.json
        if approved_entry.get("estado") == "aplazado_t3_3":
            return findings
    else:
        if ext in DISALLOWED_EXTENSIONS or is_binary:
            findings.append(
                Finding(
                    clase="binario_o_datos_no_autorizados",
                    regla="extension_o_binario_sin_procedencia",
                    alcance="procedencia",
                    ref_opaca=obj_ref,
                )
            )
            return findings

    # 4. Decodificar texto completo (falla en cerrado si no es UTF-8 valido)
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        findings.append(
            Finding(
                clase="formato_sin_revisar",
                regla="decodificacion_utf8",
                alcance="contenido",
                ref_opaca=obj_ref,
            )
        )
        return findings

    # No analizar ficheros lock de dependencias por correos/tokens falsos? No: los
    # analizamos completos por secretos y lista privada, excluyendo solo falsos correos de paquetes en lockfiles.
    is_lockfile = norm_path in {"frontend/package-lock.json", "Backend/constraints.txt"}
    findings.extend(
        scan_text_generic(
            text,
            norm_path,
            "contenido",
            obj_ref,
            provenance,
            check_emails=not is_lockfile,
        )
    )
    findings.extend(scan_private_list(text, "contenido", obj_ref, matcher))
    return findings


def scan_commit_metadata(
    commit_sha: str,
    author_name: str,
    author_email: str,
    committer_name: str,
    committer_email: str,
    message: str,
    provenance: dict[str, Any],
    matcher: PrivateListMatcher | None,
    *,
    require_anonymous_email: bool = False,
) -> list[Finding]:
    """Revisa metadatos de autor, confirmador y mensaje sin revelar sus valores."""
    meta_ref = opaque_ref("commit_meta", commit_sha)
    combined = "\n".join(
        [author_name, author_email, committer_name, committer_email, message]
    )
    findings = scan_text_generic(
        combined,
        "COMMIT_METADATA",
        "metadatos",
        meta_ref,
        provenance,
        check_emails=False,
    )
    # Un correo aprobado solo se perdona si es el campo entero de autor o confirmador, o en
    # su firma. Todo lo demas pasa por el detector tal cual, sin excepciones.
    unapproved = [author_name, committer_name]
    unapproved += [
        email
        for email in (author_email, committer_email)
        if not _is_approved_email(email, provenance)
    ]
    for line in message.split("\n"):
        signature = _SIGNATURE_RE.fullmatch(line)
        if signature is None or not _is_approved_email(signature.group(1), provenance):
            unapproved.append(line)
    if _has_personal_email("\n".join(unapproved), provenance):
        findings.append(
            Finding("correo_personal", "email_no_sintetico", "metadatos", meta_ref)
        )
    findings.extend(scan_private_list(combined, "metadatos", meta_ref, matcher))

    if require_anonymous_email:
        allowed_domains = {
            d.casefold() for d in (provenance.get("dominios_correo_sinteticos") or [])
        }
        allowed_service_emails = _allowed_service_emails(provenance)
        for email in (author_email, committer_email):
            norm_email = email.strip().casefold()
            domain = norm_email.rsplit("@", 1)[-1] if "@" in norm_email else ""
            if (
                norm_email not in allowed_service_emails
                and domain not in allowed_domains
                and not domain.endswith(".example.com")
            ):
                findings.append(
                    Finding(
                        clase="metadatos_autor",
                        regla="correo_anonimo_obligatorio",
                        alcance="metadatos",
                        ref_opaca=meta_ref,
                    )
                )
                break
    return findings


@dataclass(frozen=True)
class GitleaksRelease:
    version: str
    url: str
    archive_sha256: str
    binary_sha256: str


_GITLEAKS_PLATFORMS = {
    "x86_64": "linux_x64",
    "amd64": "linux_x64",
    "aarch64": "linux_arm64",
    "arm64": "linux_arm64",
}


def load_gitleaks_release(lock_path: Path) -> GitleaksRelease:
    """Lee version, origen y huellas fijadas para esta plataforma.

    El archivo de fijacion es la unica fuente: ni el entorno ni el propio binario
    descargado pueden aportar la huella con la que se comprueba.
    """
    platform_key = (
        _GITLEAKS_PLATFORMS.get(platform.machine().lower())
        if platform.system() == "Linux"
        else None
    )
    if platform_key is None:
        raise ControlError(
            "gitleaks_platform_unsupported", "No hay version de Gitleaks fijada para esta plataforma."
        )
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        entry = data["releases"][platform_key]
        release = GitleaksRelease(
            version=data["version"],
            url=entry["url"],
            archive_sha256=entry["archive_sha256"],
            binary_sha256=entry["binary_sha256"],
        )
        valid = (
            re.fullmatch(r"\d+\.\d+\.\d+", release.version)
            and release.url.startswith(
                "https://github.com/gitleaks/gitleaks/releases/download/"
                f"v{release.version}/gitleaks_{release.version}_{platform_key}."
            )
            and _SHA256_RE.fullmatch(release.archive_sha256)
            and _SHA256_RE.fullmatch(release.binary_sha256)
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ControlError(
            "gitleaks_lock_invalid", "Archivo gitleaks.lock.json ausente o invalido."
        ) from exc
    if not valid:
        raise ControlError(
            "gitleaks_unpinned", "Falta version, origen o huella SHA-256 fijada de Gitleaks."
        )
    return release


def _gitleaks_env(home: Path) -> dict[str, str]:
    """Entorno minimo: sin configuracion ni exclusiones heredadas (GITLEAKS_*)."""
    return {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(home), "LC_ALL": "C"}


@contextmanager
def verified_gitleaks(lock_path: Path) -> Iterator[Path]:
    """Entrega una copia privada del binario cuya huella ya se ha comprobado.

    Se ejecuta la copia verificada, no la ruta original, para que un cambio posterior
    del archivo instalado no llegue a ejecutarse.
    """
    release = load_gitleaks_release(lock_path)
    found = os.environ.get("GUARDIA_GITLEAKS_BIN") or shutil.which("gitleaks")
    try:
        data = Path(found).read_bytes() if found else None
    except OSError:
        data = None
    if data is None:
        raise ControlError(
            "gitleaks_missing",
            "Detector Gitleaks no disponible. Instale la version fijada y verificada.",
        )
    if sha256_bytes(data) != release.binary_sha256:
        raise ControlError(
            "gitleaks_integrity_failed",
            "La huella SHA-256 del binario Gitleaks no coincide con la fijada.",
        )

    with tempfile.TemporaryDirectory(prefix="guardia_bin_") as tmp:
        bin_path = Path(tmp) / "gitleaks"
        bin_path.write_bytes(data)
        bin_path.chmod(0o500)
        try:
            proc = subprocess.run(
                [str(bin_path), "version"],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
                cwd=tmp,
                env=_gitleaks_env(Path(tmp)),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ControlError(
                "gitleaks_exec_error", "No se pudo consultar la version de Gitleaks."
            ) from exc
        if proc.returncode != 0 or proc.stdout.strip().removeprefix("v") != release.version:
            raise ControlError(
                "gitleaks_version_mismatch",
                "La version instalada de Gitleaks no coincide con la fijada.",
            )
        yield bin_path


def run_gitleaks_on_items(
    items: list[tuple[str, bytes, str]],
    bin_path: Path,
) -> list[Finding]:
    """Ejecuta Gitleaks en modo sin git sobre los objetos exactos materializados.

    ``items``: lista de (rel_path, content_bytes, ref_opaca).
    ``bin_path``: copia ya comprobada que entrega ``verified_gitleaks``.
    Nunca refleja rutas, secretos ni salida cruda de Gitleaks. Lo revisado no puede
    traer su propia configuracion, exclusiones ni comentarios ``gitleaks:allow``.
    """
    if not items:
        return []

    findings: list[Finding] = []
    with tempfile.TemporaryDirectory(prefix="guardia_gl_") as tmp:
        src_dir = Path(tmp) / "src"
        src_dir.mkdir(mode=0o700)
        home_dir = Path(tmp) / "home"
        home_dir.mkdir(mode=0o700)
        report_path = Path(tmp) / "report.json"

        # Guardar cada objeto bajo un nombre opaco para que el informe tampoco contenga rutas reales
        opaque_to_ref: dict[str, str] = {}
        for idx, (_rel_path, data, ref) in enumerate(items):
            if b"\x00" in data:
                continue
            fname = f"item_{idx:06d}.txt"
            (src_dir / fname).write_bytes(data)
            opaque_to_ref[fname] = ref

        if not opaque_to_ref:
            return []

        try:
            proc = subprocess.run(
                [
                    str(bin_path),
                    "detect",
                    "--no-git",
                    "--source",
                    str(src_dir),
                    "--redact=100",
                    "--ignore-gitleaks-allow",
                    "--gitleaks-ignore-path",
                    str(home_dir),
                    "--exit-code",
                    str(GITLEAKS_LEAKS_EXIT),
                    "--report-format",
                    "json",
                    "--report-path",
                    str(report_path),
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=300,
                cwd=home_dir,
                env=_gitleaks_env(home_dir),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ControlError(
                "gitleaks_failed", "Fallo de ejecucion del detector Gitleaks."
            ) from exc

        if proc.returncode == 0:
            return []
        if proc.returncode != GITLEAKS_LEAKS_EXIT:
            raise ControlError(
                "gitleaks_runtime_error",
                f"Gitleaks termino con error de control (codigo {proc.returncode}).",
            )

        if not report_path.exists():
            raise ControlError(
                "gitleaks_report_missing",
                "Gitleaks indico hallazgo pero no genero informe JSON valido.",
            )
        try:
            raw_findings = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ControlError(
                "gitleaks_report_invalid",
                "Informe JSON de Gitleaks ilegible.",
            ) from exc

        if not isinstance(raw_findings, list) or not raw_findings:
            raise ControlError(
                "gitleaks_report_empty",
                "Informe de Gitleaks vacio tras codigo de deteccion.",
            )

        seen: set[tuple[str, str]] = set()
        for entry in raw_findings:
            rule_id = str(entry.get("RuleID") or "") if isinstance(entry, dict) else ""
            ref = opaque_to_ref.get(Path(str(entry.get("File") or "")).name) if rule_id else None
            if ref is None:
                raise ControlError(
                    "gitleaks_report_invalid", "Informe de Gitleaks con entradas no reconocidas."
                )
            key = (rule_id, ref)
            if key not in seen:
                seen.add(key)
                findings.append(
                    Finding(
                        clase="gitleaks",
                        regla=rule_id,
                        alcance="contenido",
                        ref_opaca=ref,
                    )
                )
    return findings


# Fijado en cada llamada para que la configuracion del repositorio revisado no altere la lectura.
_PINNED_GIT_CONFIG = (
    "core.hooksPath=/dev/null",
    "core.fsmonitor=false",
    "core.commitGraph=false",
    "log.showSignature=false",
)


def git_env() -> dict[str, str]:
    """Entorno de lectura: historial real, sin sustituciones ni descargas implicitas.

    Descarta las variables GIT_* heredadas que redirigen a otro repositorio, almacen o
    configuracion. Conserva el indice que Git prepara para ``pre-commit``.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if index := os.environ.get("GIT_INDEX_FILE"):
        env["GIT_INDEX_FILE"] = index
    env.update(
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_GRAFT_FILE=os.devnull,
        GIT_NO_LAZY_FETCH="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        LC_ALL="C",
    )
    return env


def run_git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    pinned = [part for item in _PINNED_GIT_CONFIG for part in ("-c", item)]
    proc = subprocess.run(
        ["git", *pinned, "-C", str(repo), *args],
        capture_output=True,
        input=stdin,
        stdin=subprocess.DEVNULL if stdin is None else None,
        env=git_env(),
        check=False,
    )
    if proc.returncode != 0:
        raise ControlError(
            "git_command_failed",
            f"Error al consultar Git ({args[0] if args else 'git'}).",
        )
    return proc.stdout


def _is_zero_oid(oid: str) -> bool:
    return bool(oid) and not oid.strip("0")


def _check_not_shallow(repo: Path) -> None:
    out = run_git(repo, "rev-parse", "--is-shallow-repository").decode("ascii").strip()
    if out != "false":
        raise ControlError(
            "incomplete_history",
            "Repositorio superficial (shallow): el historial esta incompleto.",
        )


def resolve_commit(repo: Path, rev: str) -> str:
    return (
        run_git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
        .decode("ascii")
        .strip()
    )


def _read_commit_meta(repo: Path, commit_sha: str) -> tuple[str, str, str, str, str]:
    raw = run_git(
        repo,
        "show",
        "-s",
        "--encoding=UTF-8",
        "--format=%an%x00%ae%x00%cn%x00%ce%x00%B",
        commit_sha,
    ).decode("utf-8", errors="replace")
    parts = raw.split("\x00", 4)
    if len(parts) != 5:
        raise ControlError("commit_meta_unreadable", "No se pudieron leer metadatos del commit.")
    return parts[0], parts[1], parts[2], parts[3], parts[4]


@dataclass(frozen=True)
class TreeEntry:
    path: str
    mode: str
    oid: str

    @property
    def is_gitlink(self) -> bool:
        return self.mode == "160000"


def _decode_path(raw: bytes) -> str:
    return raw.decode("utf-8", errors="surrogateescape")


def _parse_raw_diff(raw: bytes) -> list[TreeEntry]:
    """Interpreta ``--raw -z --no-renames``: cada cambio son dos campos, sin ambiguedad."""
    fields = raw.split(b"\x00")
    if fields.pop() != b"" or len(fields) % 2:
        raise ControlError("git_output_invalid", "Salida de Git incompleta al listar cambios.")
    entries: list[TreeEntry] = []
    for header_b, path_b in zip(fields[::2], fields[1::2], strict=True):
        header = header_b.decode("ascii", errors="replace").lstrip(":").split()
        if not header_b.startswith(b":") or len(header) != 5:
            raise ControlError("git_output_invalid", "Salida de Git no reconocida al listar cambios.")
        _old_mode, new_mode, _old_oid, new_oid, status = header
        if status == "D":
            continue
        if _is_zero_oid(new_oid):
            raise ControlError("git_output_invalid", "Cambio sin objeto asociado en Git.")
        entries.append(TreeEntry(_decode_path(path_b), new_mode, new_oid))
    return entries


def _staged_entries(repo: Path) -> list[TreeEntry]:
    return _parse_raw_diff(
        run_git(
            repo, "diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev",
            "--no-ext-diff", "--ignore-submodules=none",
        )
    )


def _commit_entries(repo: Path, commit_sha: str) -> list[TreeEntry]:
    """Archivos anadidos o cambiados en un commit, comparado con cada uno de sus padres.

    Sin ``-m``, Git no muestra nada para una fusion y un archivo introducido en ella y
    retirado despues pasaria sin revisar.
    """
    return _parse_raw_diff(
        run_git(
            repo, "diff-tree", "-m", "-r", "--root", "--no-commit-id", "--raw", "-z",
            "--no-renames", "--no-abbrev", commit_sha,
        )
    )


def _tree_entries(repo: Path, commit_sha: str) -> list[TreeEntry]:
    """Todos los archivos del arbol final de un commit."""
    entries: list[TreeEntry] = []
    for item in run_git(repo, "ls-tree", "-r", "-z", "--full-tree", commit_sha).split(b"\x00"):
        if not item:
            continue
        meta_b, tab, path_b = item.partition(b"\t")
        meta = meta_b.decode("ascii", errors="replace").split()
        if not tab or len(meta) != 3:
            raise ControlError("git_output_invalid", "Salida de Git no reconocida al listar el arbol.")
        entries.append(TreeEntry(_decode_path(path_b), meta[0], meta[2]))
    return entries


def _rev_range(candidates: list[str], base: str | None) -> list[str]:
    return [*candidates, *([f"^{base}"] if base else [])]


def _commits_in_range(repo: Path, candidates: list[str], base: str | None) -> list[str]:
    out = run_git(
        repo, "rev-list", "--topo-order", "--stdin",
        stdin="\n".join(_rev_range(candidates, base)).encode("ascii") + b"\n",
    )
    return out.decode("ascii").split()


def _check_all_blobs_reviewed(
    repo: Path, candidates: list[str], base: str | None, reviewed: set[str]
) -> None:
    """Contrasta lo revisado con todos los objetos que Git incluiria en el envio."""
    listed = run_git(
        repo, "rev-list", "--objects", "--no-object-names", "--stdin",
        stdin="\n".join(_rev_range(candidates, base)).encode("ascii") + b"\n",
    )
    typed = run_git(
        repo, "cat-file", "--batch-check=%(objecttype) %(objectname)", stdin=listed
    )
    blobs = {
        line[5:] for line in typed.decode("ascii").splitlines() if line.startswith("blob ")
    }
    if blobs - reviewed:
        raise ControlError(
            "incomplete_blob_review", "Hay contenidos del historial que no se han podido revisar."
        )


@dataclass(frozen=True)
class RefTip:
    name: str
    oid: str
    is_tag_object: bool


def _list_refs(repo: Path, prefixes: list[str]) -> list[RefTip]:
    refs: list[RefTip] = []
    raw = run_git(
        repo, "for-each-ref", "--format=%(objecttype) %(objectname) %(refname)", *prefixes
    )
    for line in raw.splitlines():
        kind, oid, name = line.split(b" ", 2)
        refs.append(RefTip(_decode_path(name), oid.decode("ascii"), kind == b"tag"))
    if not refs:
        raise ControlError("no_refs_found", "No hay referencias que revisar.")
    return refs


def _read_tag_texts(repo: Path, oid: str) -> list[str]:
    """Texto de una etiqueta anotada y de las que anide (autor y mensaje)."""
    texts: list[str] = []
    while True:
        header, _, message = run_git(repo, "cat-file", "tag", oid).partition(b"\n\n")
        fields = dict(
            line.split(b" ", 1) for line in header.splitlines() if b" " in line
        )
        texts.append(
            b"\n".join([fields.get(b"tag", b""), fields.get(b"tagger", b""), message]).decode(
                "utf-8", errors="replace"
            )
        )
        if fields.get(b"type") != b"tag":
            return texts
        oid = fields[b"object"].decode("ascii")


def run_guard(
    *,
    mode: str,
    repo: Path,
    provenance_path: Path,
    gitleaks_lock_path: Path,
    private_list_path: Path | None = None,
    private_key_path: Path | None = None,
    candidate: str = "HEAD",
    base: str | None = None,
    require_anonymous_email: bool = False,
    scan_final_tree: bool = False,
    allow_without_private_list: bool = False,
    ref_prefixes: list[str] | None = None,
) -> GuardReport:
    """Ejecuta el analisis completo segun el modo indicado.

    Con ``ref_prefixes`` se revisan de una vez todas las referencias bajo esos prefijos,
    con su historial completo, en lugar de ``candidate``.
    """
    if mode not in VALID_MODES:
        return GuardReport(
            estado="averia_control",
            modo=mode,
            codigo_salida=EXIT_CONTROL_ERROR,
            errores_control=[
                {"code": "unknown_mode", "message": "Modo de ejecucion desconocido."}
            ],
        )

    if ref_prefixes is not None and (mode == "pre-commit" or base or not ref_prefixes):
        return GuardReport(
            estado="averia_control",
            modo=mode,
            codigo_salida=EXIT_CONTROL_ERROR,
            errores_control=[
                {
                    "code": "invalid_ref_scope",
                    "message": "La revision de todas las referencias no admite base ni pre-commit.",
                }
            ],
        )

    # En publish-check nunca se admite modo reducido sin lista privada
    if mode == "publish-check" and allow_without_private_list:
        return GuardReport(
            estado="averia_control",
            modo=mode,
            codigo_salida=EXIT_CONTROL_ERROR,
            errores_control=[
                {
                    "code": "private_list_mandatory",
                    "message": "El modo publish-check exige lista privada verificada.",
                }
            ],
        )

    try:
        provenance = load_provenance(provenance_path)
        matcher: PrivateListMatcher | None = None
        if mode == "ci" or (mode == "pre-commit" and allow_without_private_list and private_list_path is None):
            matcher = None
        else:
            if private_list_path is None or private_key_path is None:
                raise ControlError(
                    "private_list_missing",
                    "Falta configurar la lista privada y su clave HMAC.",
                )
            matcher = load_and_verify_private_list(private_list_path, private_key_path)

        findings: list[Finding] = []
        gitleaks_items: list[tuple[str, bytes, str]] = []
        contents: dict[str, tuple[str, str]] = {}
        seen: set[tuple[str, str]] = set()
        reviewed_blobs: set[str] = set()
        files_checked = 0
        commits_checked = 0
        refs_checked = 0

        def review(entries: list[TreeEntry], ref_kind: str, origin: str) -> None:
            nonlocal files_checked
            for entry in entries:
                if (entry.path, entry.oid) in seen:
                    continue
                seen.add((entry.path, entry.oid))
                files_checked += 1
                ref = opaque_ref(ref_kind, f"{origin}:{entry.path}:{entry.oid}")
                if entry.is_gitlink:
                    # El contenido de un submodulo vive en otro repositorio y no se revisa aqui.
                    findings.append(
                        Finding("formato_sin_revisar", "submodulo", "contenido", ref)
                    )
                    continue
                content = run_git(repo, "cat-file", "blob", entry.oid)
                reviewed_blobs.add(entry.oid)
                contents[ref] = (entry.path, sha256_bytes(content))
                findings.extend(
                    scan_blob(entry.path, content, provenance, matcher, ref_override=ref)
                )
                gitleaks_items.append((entry.path, content, ref))

        def review_metadata_text(text: str, alcance: str, ref: str) -> None:
            findings.extend(scan_text_generic(text, "GIT_METADATA", alcance, ref, provenance))
            findings.extend(scan_private_list(text, alcance, ref, matcher))
            gitleaks_items.append(("git_metadata", text.encode("utf-8", errors="replace"), ref))

        # Verificar Gitleaks antes de aceptar cualquier entrada (fail-closed si falta)
        with verified_gitleaks(gitleaks_lock_path) as gitleaks_bin:
            if mode == "pre-commit":
                review(_staged_entries(repo), "staged", "index")

                # Comprobar metadatos de autor configurados en el repositorio
                author_name, author_email = (
                    subprocess.run(
                        ["git", "-C", str(repo), "config", key],
                        capture_output=True,
                        text=True,
                        check=False,
                    ).stdout.strip()
                    for key in ("user.name", "user.email")
                )
                if author_name or author_email:
                    findings.extend(
                        scan_commit_metadata(
                            "STAGED",
                            author_name,
                            author_email,
                            author_name,
                            author_email,
                            "",
                            provenance,
                            matcher,
                            require_anonymous_email=require_anonymous_email,
                        )
                    )
            else:
                _check_not_shallow(repo)
                if ref_prefixes is not None:
                    refs = _list_refs(repo, ref_prefixes)
                    refs_checked = len(refs)
                    for tip in refs:
                        ref = opaque_ref("ref", tip.name)
                        review_metadata_text(tip.name, "referencia", ref)
                        if tip.is_tag_object:
                            for text in _read_tag_texts(repo, tip.oid):
                                review_metadata_text(text, "metadatos", ref)
                    tips = sorted({resolve_commit(repo, tip.oid) for tip in refs})
                    base_sha = None
                else:
                    tips = [resolve_commit(repo, candidate)]
                    base_sha = (
                        resolve_commit(repo, base) if base and not _is_zero_oid(base) else None
                    )

                commits = _commits_in_range(repo, tips, base_sha)
                commits_checked = len(commits)
                for sha in commits:
                    an, ae, cn, ce, msg = _read_commit_meta(repo, sha)
                    findings.extend(
                        scan_commit_metadata(
                            sha,
                            an,
                            ae,
                            cn,
                            ce,
                            msg,
                            provenance,
                            matcher,
                            require_anonymous_email=require_anonymous_email,
                        )
                    )
                    # Escanear tambien el mensaje del commit con gitleaks
                    if msg.strip():
                        gitleaks_items.append(
                            (
                                "commit_msg",
                                msg.encode("utf-8", errors="replace"),
                                opaque_ref("commit_msg", sha),
                            )
                        )
                    review(_commit_entries(repo, sha), "commit_obj", sha)
                _check_all_blobs_reviewed(repo, tips, base_sha, reviewed_blobs)

                if scan_final_tree:
                    for tip_sha in tips:
                        review(_tree_entries(repo, tip_sha), "tree_obj", tip_sha)

            findings.extend(run_gitleaks_on_items(gitleaks_items, gitleaks_bin))
            findings = _without_accepted(findings, contents, provenance)

        if findings:
            return GuardReport(
                estado="deteccion",
                modo=mode,
                codigo_salida=EXIT_DETECTION,
                archivos_revisados=files_checked,
                commits_revisados=commits_checked,
                referencias_revisadas=refs_checked,
                hallazgos=findings,
            )

        return GuardReport(
            estado="aceptado",
            modo=mode,
            codigo_salida=EXIT_ACCEPTED,
            archivos_revisados=files_checked,
            commits_revisados=commits_checked,
            referencias_revisadas=refs_checked,
        )

    except (ControlError, PrivateListError) as exc:
        return GuardReport(
            estado="averia_control",
            modo=mode,
            codigo_salida=EXIT_CONTROL_ERROR,
            errores_control=[{"code": exc.code, "message": str(exc)}],
        )
    except Exception as exc:
        return GuardReport(
            estado="averia_control",
            modo=mode,
            codigo_salida=EXIT_CONTROL_ERROR,
            errores_control=[
                {"code": "unexpected_control_error", "message": type(exc).__name__}
            ],
        )


def main(argv: list[str] | None = None) -> int:
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Guardia de privacidad y secretos de Wallo (T1.2/T1.8)."
    )
    parser.add_argument("--mode", required=True, help="pre-commit | pre-push | publish-check | ci")
    parser.add_argument("--repo", default=".", help="Ruta del repositorio Git.")
    parser.add_argument("--candidate", default="HEAD", help="Commit candidato a revisar.")
    parser.add_argument("--base", default=None, help="Commit base existente en el destino.")
    parser.add_argument(
        "--provenance",
        default=str(base_dir / "procedencia.json"),
        help="Ruta a procedencia.json.",
    )
    parser.add_argument(
        "--gitleaks-lock",
        default=str(base_dir / "gitleaks.lock.json"),
        help="Ruta a gitleaks.lock.json.",
    )
    parser.add_argument(
        "--private-list",
        default=os.environ.get("GUARDIA_PRIVATE_LIST"),
        help="Ruta a la lista privada de huellas HMAC.",
    )
    parser.add_argument(
        "--private-key",
        default=os.environ.get("GUARDIA_PRIVATE_KEY"),
        help="Ruta a la clave HMAC separada.",
    )
    parser.add_argument(
        "--all-refs",
        action="append",
        metavar="PREFIJO",
        help="Revisa todas las referencias bajo este prefijo. Se puede repetir.",
    )
    parser.add_argument("--require-anonymous-email", action="store_true")
    parser.add_argument("--scan-final-tree", action="store_true")
    parser.add_argument("--allow-without-private-list", action="store_true")
    args = parser.parse_args(argv)

    report = run_guard(
        mode=args.mode,
        repo=Path(args.repo).resolve(),
        provenance_path=Path(args.provenance).resolve(),
        gitleaks_lock_path=Path(args.gitleaks_lock).resolve(),
        private_list_path=Path(args.private_list).resolve() if args.private_list else None,
        private_key_path=Path(args.private_key).resolve() if args.private_key else None,
        candidate=args.candidate,
        base=args.base,
        require_anonymous_email=args.require_anonymous_email,
        scan_final_tree=args.scan_final_tree,
        allow_without_private_list=args.allow_without_private_list,
        ref_prefixes=args.all_refs,
    )
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=True))
    return report.codigo_salida


if __name__ == "__main__":
    raise SystemExit(main())
