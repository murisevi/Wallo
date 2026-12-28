#!/usr/bin/env python3
"""T1.2 y T1.7 — Descarga la version fijada de Gitleaks y comprueba sus dos huellas.

La version, el origen y las huellas del archivo y del ejecutable salen solo de
gitleaks.lock.json. Nada se extrae antes de comprobar el archivo, y el ejecutable no se
instala ni se ejecuta si su propia huella no coincide.
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from tools.guardia.guard import (
    EXIT_CONTROL_ERROR,
    ControlError,
    GitleaksRelease,
    load_gitleaks_release,
    sha256_bytes,
)

MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_BINARY_BYTES = 64 * 1024 * 1024


def _download(url: str) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - https fijado en el lock
            data: bytes = response.read(MAX_ARCHIVE_BYTES + 1)
    except OSError as exc:
        raise ControlError("gitleaks_download_failed", "No se pudo descargar Gitleaks.") from exc
    return data


def extract_verified(archive: bytes, release: GitleaksRelease) -> bytes:
    """Devuelve el ejecutable solo si el archivo y el propio ejecutable son los fijados."""
    if sha256_bytes(archive) != release.archive_sha256:
        raise ControlError(
            "gitleaks_archive_mismatch", "La huella del archivo de Gitleaks no coincide."
        )
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            member = tar.getmember("gitleaks")
            source = tar.extractfile(member) if member.isreg() else None
            binary = source.read(MAX_BINARY_BYTES + 1) if source else b""
    except (tarfile.TarError, KeyError, OSError, EOFError) as exc:
        raise ControlError("gitleaks_archive_invalid", "Archivo de Gitleaks no valido.") from exc
    if sha256_bytes(binary) != release.binary_sha256:
        raise ControlError(
            "gitleaks_integrity_failed", "La huella del ejecutable de Gitleaks no coincide."
        )
    return binary


def install(dest: Path, lock_path: Path, archive_path: Path | None = None) -> None:
    release = load_gitleaks_release(lock_path)
    archive = archive_path.read_bytes() if archive_path else _download(release.url)
    binary = extract_verified(archive, release)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(binary)
        os.chmod(tmp_name, 0o755)
        os.replace(tmp_name, dest)
    except BaseException:
        os.unlink(tmp_name)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Instala Gitleaks verificado (T1.2/T1.7).")
    parser.add_argument("--dest", required=True, help="Ruta del ejecutable que se instala.")
    parser.add_argument("--archive", default=None, help="Archivo ya descargado, en lugar de la red.")
    parser.add_argument(
        "--gitleaks-lock", default=str(Path(__file__).resolve().parent / "gitleaks.lock.json")
    )
    args = parser.parse_args(argv)
    try:
        install(
            Path(args.dest),
            Path(args.gitleaks_lock),
            Path(args.archive) if args.archive else None,
        )
    except (ControlError, OSError) as exc:
        code = exc.code if isinstance(exc, ControlError) else "gitleaks_install_failed"
        print(f"averia_control: {code}", file=sys.stderr)
        return EXIT_CONTROL_ERROR
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
