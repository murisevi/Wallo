#!/usr/bin/env python3
"""T1.3 — Generador y verificador de lista privada de huellas HMAC.

Reglas clave (H-01, H-24, N3, P4):
- Clave HMAC almacenada aparte, fuera del repositorio.
- Normalizacion NFKD (elimina tildes/diacriticos) + casefold + colapso de espacios.
- Clases explicitas: nombres_compuestos, localidades (incluidas de una palabra),
  correos e identificadores.
- Verificacion estricta de version, integridad HMAC global (detecta truncamiento o
  manipulacion), vigencia (expires_at), recuentos minimos por clase y muestras de control.
- Ninguna entrada queda fuera en silencio: si supera el limite de palabras se rechaza la
  lista, y las descartadas por formato se cuentan. Los minimos por clase son un suelo que
  la propia lista no puede rebajar, y cada clase obligatoria exige su muestra de control.
- Ningun error o salida revela entradas de la lista ni material de clave.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# v3: los identificadores se comparan por palabras y las muestras de control son obligatorias.
LIST_VERSION = 3
CLASSES = ("nombres_compuestos", "localidades", "correos", "identificadores")
DEFAULT_TTL_DAYS = 90
# Maximo de palabras por entrada. Lo comparten generacion, carga y busqueda.
MAX_NGRAM = 10
DEFAULT_MIN_COUNTS = {
    "nombres_compuestos": 1,
    "localidades": 1,
    "correos": 1,
    "identificadores": 0,
}

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class PrivateListError(Exception):
    """Error de control en la lista privada. Nunca incluye valores ni entradas."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def normalize_text(value: str) -> str:
    """Normaliza acentos, mayusculas, espacios y caracteres de control o invisibles."""
    decomposed = unicodedata.normalize("NFKD", value)
    kept: list[str] = []
    for ch in decomposed:
        category = unicodedata.category(ch)
        if category in {"Mn", "Me", "Cf"}:
            continue  # tildes y caracteres invisibles (ancho cero, guion blando, bidi)
        kept.append(" " if category == "Cc" else ch)
    folded = "".join(kept).casefold()
    return " ".join(folded.split())


def normalize_tokens(value: str) -> list[str]:
    """Devuelve tokens alfanumericos normalizados sin acentos."""
    norm = normalize_text(value)
    return _TOKEN_RE.findall(norm)


def normalize_email(value: str) -> str:
    """Normaliza una direccion de correo electronico."""
    return normalize_text(value).strip()


def canonical_entry(clase: str, value: str) -> str | None:
    """Forma comparable de una entrada, o None si no es representable en su clase."""
    if clase == "correos":
        norm = normalize_email(value)
        return norm if _EMAIL_RE.fullmatch(norm) else None
    tokens = normalize_tokens(value)
    if not tokens or (clase == "nombres_compuestos" and len(tokens) < 2):
        return None
    if len(tokens) > MAX_NGRAM:
        raise PrivateListError(
            "entry_too_long",
            f"Una entrada de la clase '{clase}' supera {MAX_NGRAM} palabras y no se podria detectar.",
        )
    return " ".join(tokens)


def effective_min_counts(declared: Any) -> dict[str, int]:
    """Minimos por clase: lo declarado solo puede elevar los valores por defecto."""
    result = dict(DEFAULT_MIN_COUNTS)
    if declared is None:
        return result
    if not isinstance(declared, dict):
        raise PrivateListError("schema_invalid", "Recuentos minimos invalidos.")
    for clase, minimum in declared.items():
        if clase not in CLASSES:
            raise PrivateListError("invalid_class", "Clase desconocida en min_counts.")
        if type(minimum) is not int:
            raise PrivateListError("schema_invalid", "Recuentos minimos invalidos.")
        result[clase] = max(result[clase], minimum)
    return result


def _require_controls(
    controls: dict[str, list[str]],
    entries: dict[str, Any],
    min_counts: dict[str, int],
) -> None:
    for clase in CLASSES:
        samples = controls.get(clase) or []
        if min_counts[clase] > 0 and not samples:
            raise PrivateListError(
                "control_sample_missing",
                f"Falta una muestra de control para la clase '{clase}'.",
            )
        if any(sample not in entries[clase] for sample in samples):
            raise PrivateListError(
                "control_sample_missing",
                f"Muestra de control ausente en la clase '{clase}'.",
            )


def hmac_digest(key: bytes, clase: str, normalized_value: str) -> str:
    """Calcula la huella HMAC-SHA256 con separacion de dominio por clase."""
    msg = f"v{LIST_VERSION}:{clase}:{normalized_value}".encode("utf-8")
    return hmac.digest(key, msg, "sha256").hex()


def _canonical_payload(data: dict[str, Any]) -> bytes:
    payload = {k: v for k, v in data.items() if k != "integrity_hmac"}
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")


def compute_integrity_hmac(key: bytes, data: dict[str, Any]) -> str:
    return hmac.new(key, _canonical_payload(data), hashlib.sha256).hexdigest()


def generate_key_bytes() -> bytes:
    return secrets.token_bytes(32)


def load_key_file(key_path: Path) -> bytes:
    if not key_path.exists():
        raise PrivateListError("key_missing", "Clave privada HMAC no encontrada.")
    try:
        raw = key_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise PrivateListError(
            "key_unreadable", "No se pudo leer la clave privada HMAC."
        ) from exc
    if not raw:
        raise PrivateListError("key_empty", "Clave privada HMAC vacia.")
    try:
        key = bytes.fromhex(raw)
    except ValueError as exc:
        raise PrivateListError(
            "key_invalid", "Formato invalido de clave privada HMAC."
        ) from exc
    if len(key) < 32:
        raise PrivateListError(
            "key_weak", "Clave privada HMAC demasiado corta (minimo 32 bytes)."
        )
    return key


def write_key_file(key_path: Path, key: bytes) -> None:
    key_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (key.hex() + "\n").encode("ascii"))
    finally:
        os.close(fd)


def build_private_list(
    key: bytes,
    raw_entries: dict[str, list[str]],
    *,
    ttl_days: int = DEFAULT_TTL_DAYS,
    min_counts: dict[str, int] | None = None,
    control_samples: dict[str, list[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Construye el manifiesto cifrado con huellas HMAC y comprobacion de integridad."""
    if len(key) < 32:
        raise PrivateListError("key_weak", "La clave HMAC debe tener al menos 32 bytes.")
    if ttl_days <= 0:
        raise PrivateListError("invalid_ttl", "La vigencia debe ser positiva.")

    for group in (raw_entries, control_samples or {}):
        if not isinstance(group, dict) or any(clase not in CLASSES for clase in group):
            raise PrivateListError("invalid_class", "Clase desconocida en la lista privada.")
        if not all(isinstance(values, list) for values in group.values()):
            raise PrivateListError("schema_invalid", "Cada clase debe ser una lista.")

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    expires_at = now_utc + timedelta(days=ttl_days)
    effective_min = effective_min_counts(min_counts)

    entries_by_class: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    discarded: dict[str, int] = {}
    ngram_lengths: set[int] = {1}

    for clase in CLASSES:
        seen: set[str] = set()
        discarded[clase] = 0
        for raw in raw_entries.get(clase, []):
            norm = canonical_entry(clase, raw) if isinstance(raw, str) else None
            if norm is None:
                discarded[clase] += 1
                continue
            if clase != "correos":
                ngram_lengths.add(len(norm.split(" ")))
            seen.add(hmac_digest(key, clase, norm))

        ordered = sorted(seen)
        entries_by_class[clase] = ordered
        counts[clase] = len(ordered)

    for clase, minimum in effective_min.items():
        if counts[clase] < minimum:
            raise PrivateListError(
                "min_count_not_met",
                f"Recuento insuficiente para la clase '{clase}'.",
            )

    controls: dict[str, list[str]] = {}
    for clase, samples in (control_samples or {}).items():
        hashed: set[str] = set()
        for sample in samples:
            norm = canonical_entry(clase, sample) if isinstance(sample, str) else None
            if norm is None:
                raise PrivateListError(
                    "controls_invalid", f"Muestra de control invalida en la clase '{clase}'."
                )
            hashed.add(hmac_digest(key, clase, norm))
        if hashed:
            controls[clase] = sorted(hashed)
    _require_controls(controls, entries_by_class, effective_min)

    manifest: dict[str, Any] = {
        "version": LIST_VERSION,
        "created_at": now_utc.isoformat(),
        "expires_at": expires_at.isoformat(),
        "min_counts": effective_min,
        "counts": counts,
        "discarded": discarded,
        "max_ngram": max(ngram_lengths),
        "entries": entries_by_class,
        "control_samples": controls,
    }
    manifest["integrity_hmac"] = compute_integrity_hmac(key, manifest)
    return manifest


def write_private_list(list_path: Path, manifest: dict[str, Any]) -> None:
    list_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    ).encode("utf-8")
    fd = os.open(list_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, encoded)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class PrivateListMatcher:
    """Comprobador en memoria de la lista privada verificada."""

    key: bytes
    entries: dict[str, frozenset[str]]
    counts: dict[str, int]
    max_ngram: int
    expires_at: datetime

    def match_text(self, text: str) -> list[str]:
        """Devuelve las clases coincidentes sin revelar el valor detectado."""
        matched_classes: set[str] = set()

        # 1. Correos
        email_hashes = self.entries.get("correos", frozenset())
        if email_hashes:
            for email_match in _EMAIL_RE.findall(text):
                digest = hmac_digest(self.key, "correos", normalize_email(email_match))
                if digest in email_hashes:
                    matched_classes.add("correos")
                    break

        # 2. Localidades (incluidas de una palabra), nombres compuestos e identificadores,
        #    por grupos de palabras hasta la entrada mas larga de la lista.
        pending = {
            clase: hashes
            for clase in ("localidades", "nombres_compuestos", "identificadores")
            if (hashes := self.entries.get(clase, frozenset()))
        }
        tokens = normalize_tokens(text)
        for n in range(1, self.max_ngram + 1):
            if not pending:
                break
            phrases = {
                " ".join(tokens[idx : idx + n]) for idx in range(len(tokens) - n + 1)
            }
            for clase in list(pending):
                if n == 1 and clase == "nombres_compuestos":
                    continue
                if any(hmac_digest(self.key, clase, p) in pending[clase] for p in phrases):
                    matched_classes.add(clase)
                    del pending[clase]

        return sorted(matched_classes)


def load_and_verify_private_list(
    list_path: Path,
    key_path: Path,
    *,
    now: datetime | None = None,
) -> PrivateListMatcher:
    """Carga y valida estrictamente lista + clave. Falla en cerrado ante cualquier anomalia."""
    key = load_key_file(key_path)

    if not list_path.exists():
        raise PrivateListError("list_missing", "Lista privada de huellas no encontrada.")
    try:
        raw_text = list_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PrivateListError(
            "list_unreadable", "No se pudo leer la lista privada de huellas."
        ) from exc
    if not raw_text.strip():
        raise PrivateListError("list_empty", "Lista privada de huellas vacia.")

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise PrivateListError(
            "list_corrupted", "Lista privada truncada o JSON invalido."
        ) from exc

    if not isinstance(data, dict):
        raise PrivateListError("list_invalid", "Estructura invalida en la lista privada.")

    version = data.get("version")
    if version != LIST_VERSION:
        raise PrivateListError(
            "version_mismatch",
            f"Version no compatible de lista privada (esperada {LIST_VERSION}).",
        )

    expected_hmac = data.get("integrity_hmac")
    if not isinstance(expected_hmac, str) or not expected_hmac:
        raise PrivateListError("integrity_missing", "Falta la huella de integridad.")
    actual_hmac = compute_integrity_hmac(key, data)
    if not hmac.compare_digest(expected_hmac, actual_hmac):
        raise PrivateListError(
            "integrity_failed",
            "Integridad HMAC invalida en la lista privada (alterada o clave incorrecta).",
        )

    expires_raw = data.get("expires_at")
    if not isinstance(expires_raw, str):
        raise PrivateListError("expiry_missing", "Falta la fecha de caducidad.")
    try:
        expires_at = datetime.fromisoformat(expires_raw)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise PrivateListError("expiry_invalid", "Fecha de caducidad invalida.") from exc

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if expires_at <= now_utc:
        raise PrivateListError("list_expired", "La lista privada de huellas ha caducado.")

    entries_raw = data.get("entries")
    counts_raw = data.get("counts")
    if (
        not isinstance(entries_raw, dict)
        or not isinstance(counts_raw, dict)
        or not isinstance(data.get("min_counts"), dict)
    ):
        raise PrivateListError("schema_invalid", "Campos requeridos ausentes o invalidos.")
    min_counts = effective_min_counts(data["min_counts"])

    entries: dict[str, frozenset[str]] = {}
    counts: dict[str, int] = {}
    for clase in CLASSES:
        items = entries_raw.get(clase)
        if not isinstance(items, list) or not all(
            isinstance(x, str) and len(x) == 64 for x in items
        ):
            raise PrivateListError(
                "class_invalid", f"Formato invalido en la clase '{clase}'."
            )
        unique = frozenset(items)
        if counts_raw.get(clase) != len(unique):
            raise PrivateListError(
                "count_mismatch",
                f"El recuento declarado no coincide para la clase '{clase}'.",
            )
        if len(unique) < min_counts[clase]:
            raise PrivateListError(
                "min_count_not_met",
                f"Recuento minimo no alcanzado para la clase '{clase}'.",
            )
        entries[clase] = unique
        counts[clase] = len(unique)

    controls_raw = data.get("control_samples")
    if not isinstance(controls_raw, dict) or any(
        clase not in CLASSES or not isinstance(samples, list)
        for clase, samples in controls_raw.items()
    ):
        raise PrivateListError("controls_invalid", "Muestras de control invalidas.")
    _require_controls(controls_raw, entries, min_counts)

    max_ngram = data.get("max_ngram")
    if type(max_ngram) is not int or not 1 <= max_ngram <= MAX_NGRAM:
        raise PrivateListError("schema_invalid", "max_ngram invalido.")

    return PrivateListMatcher(
        key=key,
        entries=entries,
        counts=counts,
        max_ngram=max_ngram,
        expires_at=expires_at,
    )


def _cmd_build(args: argparse.Namespace) -> int:
    source_path = Path(args.input)
    list_path = Path(args.output)
    key_path = Path(args.key)

    try:
        raw = json.loads(source_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise PrivateListError("input_invalid", "Archivo fuente ilegible o invalido.") from None
    if not isinstance(raw, dict):
        raise PrivateListError("input_invalid", "El archivo fuente debe ser un objeto JSON.")
    controls = raw.pop("_control_samples", None)

    new_key = args.generate_key or not key_path.exists()
    key = generate_key_bytes() if new_key else load_key_file(key_path)
    # La clave anterior solo se sustituye cuando la lista nueva ya es valida.
    manifest = build_private_list(
        key, raw, ttl_days=args.ttl_days, control_samples=controls
    )
    if new_key:
        write_key_file(key_path, key)
    write_private_list(list_path, manifest)
    summary = {
        "status": "ok",
        "version": manifest["version"],
        "counts": manifest["counts"],
        "discarded": manifest["discarded"],
        "expires_at": manifest["expires_at"],
    }
    print(json.dumps(summary, ensure_ascii=True))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    matcher = load_and_verify_private_list(Path(args.list), Path(args.key))
    summary = {
        "status": "ok",
        "counts": matcher.counts,
        "expires_at": matcher.expires_at.isoformat(),
    }
    print(json.dumps(summary, ensure_ascii=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Genera y verifica la lista privada de huellas HMAC (T1.3)."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Genera la lista HMAC desde una fuente privada.")
    p_build.add_argument("--input", required=True, help="JSON privado de entrada.")
    p_build.add_argument("--output", required=True, help="Destino del manifiesto HMAC.")
    p_build.add_argument("--key", required=True, help="Ruta de la clave HMAC separada.")
    p_build.add_argument("--ttl-days", type=int, default=DEFAULT_TTL_DAYS)
    p_build.add_argument("--generate-key", action="store_true")
    p_build.set_defaults(func=_cmd_build)

    p_verify = sub.add_parser("verify", help="Verifica integridad y vigencia de la lista.")
    p_verify.add_argument("--list", required=True, help="Ruta del manifiesto HMAC.")
    p_verify.add_argument("--key", required=True, help="Ruta de la clave HMAC.")
    p_verify.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PrivateListError as exc:
        print(
            json.dumps(
                {"status": "control_error", "code": exc.code, "message": str(exc)},
                ensure_ascii=True,
            ),
            file=sys.stderr,
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
