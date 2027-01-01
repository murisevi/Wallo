"""Único comando de la clave SSH de recogida. No invoca shell ni Docker."""

import fcntl
import hashlib
import io
import json
import os
import re
import sys
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

DATA = Path("/mnt/data/wallo-copia")
NAME = r"wallo-[0-9]{8}-[0-9]{6}\.zip"
HASH = r"[0-9a-f]{64}"


def read_zip(path):
    data = path.read_bytes()
    # No ofrecer como buena una copia que se dañó desde su publicación.
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifiesto.json"))
        for name in ("restaurar.dump", "LEEME.txt", "movimientos.csv", "wallo.sqlite"):
            if (
                hashlib.sha256(archive.read(name)).hexdigest()
                != manifest["sha256"][name]
            ):
                raise ValueError("ZIP dañado")
    if not all(
        type(manifest["filas"][key]) is int and manifest["filas"][key] > 0
        for key in ("users", "bank_accounts", "transactions")
    ):
        raise ValueError("Recuentos incorrectos")
    return data, hashlib.sha256(data).hexdigest(), manifest


def published(directory, warn=False):
    now = datetime.now(timezone.utc).strftime("wallo-%Y%m%d-%H%M%S.zip")
    for path in sorted(directory.iterdir(), reverse=True):
        if not re.fullmatch(NAME, path.name) or path.is_symlink() or not path.is_file():
            continue
        try:
            datetime.strptime(path.name, "wallo-%Y%m%d-%H%M%S.zip")
            if path.name > now:
                raise ValueError("Fecha futura")
            _, digest, manifest = read_zip(path)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            zipfile.BadZipFile,
            zlib.error,
            RuntimeError,
            EOFError,
        ):
            if warn:
                print(
                    f"Aviso: se omite {path.name} por daños o fecha futura",
                    file=sys.stderr,
                )
            continue
        yield path, digest, manifest


def acknowledge(name, digest):
    folder = DATA / "estado"
    path = folder / "recibida.json"
    # La fecha corresponde a la copia, no al último sondeo. Así un creador
    # parado no se disimula repitiendo el mismo acuse cada hora.
    date = (
        datetime.strptime(name, "wallo-%Y%m%d-%H%M%S.zip")
        .replace(tzinfo=timezone.utc)
        .isoformat()
    )
    lock = os.open(folder, os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            previous = json.loads(path.read_bytes())
            if previous["fecha"] >= date and re.fullmatch(HASH, previous["sha256"]):
                return
        except (FileNotFoundError, ValueError, TypeError, KeyError):
            # Un acuse nuevo válido repara un estado ausente o ilegible.
            pass
        with NamedTemporaryFile(mode="w", dir=folder, delete=False) as tmp:
            try:
                json.dump({"fecha": date, "sha256": digest}, tmp)
                tmp.flush()
                os.fchmod(tmp.fileno(), 0o644)
                os.fsync(tmp.fileno())
                os.replace(tmp.name, path)
                os.fsync(lock)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    finally:
        os.close(lock)


def deliver(command):
    if not re.fullmatch(rf"(ultima (-|{HASH})|dame {NAME})", command):
        return 2
    action, value = command.split(" ")
    files = published(DATA / "copias")
    if action == "dame":
        for path, digest, manifest in files:
            if value == path.name:
                sys.stdout.buffer.write(read_zip(path)[0])
                return 0
        return 2
    latest = None
    for path, digest, manifest in files:
        if latest is None:
            latest = (path.name, digest)
        if value == "-":
            break
        if digest == value:
            acknowledge(path.name, value)
            break
    else:
        return 3 if latest else 2
    print(*latest)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(deliver(os.environ.get("SSH_ORIGINAL_COMMAND", "")))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        sys.exit(1)
