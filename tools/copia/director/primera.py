"""Primera copia. Solo con autorización, desde la raíz estable."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.copia import portatil as backup
from tools.copia.servidor.entregar import read_zip

PRIVATE = backup.SSD / "wallo-portatil"


def first(container):
    os.umask(0o077)
    backup.require_ssd(PRIVATE)
    folder = PRIVATE / "primera"
    folder.mkdir(parents=True, exist_ok=True)
    path = backup.create(container, folder)
    _, digest, manifest = read_zip(path)
    print(path, digest, manifest["filas"])
    if not manifest["migracion_conocida"]:
        # Sin primera.json, la sección 3 del guion no la puede instalar.
        sys.exit(f"No verificada para restaurar: {backup.UNKNOWN_MIGRATION}")
    with TemporaryDirectory(dir=PRIVATE) as tmp:
        marker = Path(tmp) / "primera.json"
        marker.write_text(
            json.dumps({"contenedor": container, "nombre": path.name, "sha256": digest})
        )
        marker.replace(PRIVATE / marker.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("contenedor")
    first(parser.parse_args().contenedor)
