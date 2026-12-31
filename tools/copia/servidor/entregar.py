"""Único comando de la clave SSH de recogida. No invoca shell ni Docker."""

import fcntl
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

BASE = Path("/var/lib/wallo-copia")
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
    return data, hashlib.sha256(data).hexdigest()


def acknowledge(name, digest):
    folder = BASE / "estado"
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
    files = sorted(
        (
            p
            for p in (BASE / "copias").iterdir()
            if re.fullmatch(NAME, p.name) and not p.is_symlink() and p.is_file()
        ),
        reverse=True,
    )
    if not files:
        return 2
    if action == "dame":
        for path in files:
            if value == path.name:
                sys.stdout.buffer.write(read_zip(path)[0])
                return 0
        return 2
    latest = read_zip(files[0])[1]
    if value != "-":
        for i, path in enumerate(files):
            # Una copia antigua dañada no debe bloquear las descargas nuevas.
            try:
                match = (latest if i == 0 else read_zip(path)[1]) == value
            except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                continue
            if match:
                acknowledge(path.name, value)
                break
        else:
            # Puede haber caducado después de siete días sin encender el portátil.
            return 3
    print(files[0].name, latest)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(deliver(os.environ.get("SSH_ORIGINAL_COMMAND", "")))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        sys.exit(1)
