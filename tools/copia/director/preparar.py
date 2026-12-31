"""Empaquetar en privado el instalador, también al repetir el paso."""

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.copia.director.primera import PRIVATE
from tools.copia.windows.preparar import prepare


def package(server, public):
    os.umask(0o077)
    with TemporaryDirectory(dir=PRIVATE) as tmp:
        path = Path(tmp) / "instalar.ps1"
        prepare({"servidor": server, "clave_servidor": public.read_text()}, path)
        print(path.replace(PRIVATE / path.name))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("servidor")
    parser.add_argument("clave_publica", type=Path)
    args = parser.parse_args()
    package(args.servidor, args.clave_publica)
