"""Instalar y publicar la primera copia ya comprobada, sin sesión interactiva."""

import argparse
import json
import os
import pwd
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.copia.director.primera import PRIVATE
from tools.copia.portatil import locked
from tools.copia.servidor.entregar import BASE, read_zip
from tools.copia.servidor.instalar import ed25519, tailscale


def activate(client, key, password):
    os.umask(0o077)
    marker = json.loads((PRIVATE / "primera.json").read_bytes())
    source = PRIVATE / "primera" / marker["nombre"]
    data, digest, _ = read_zip(source)
    if digest != marker["sha256"]:
        raise ValueError("Ha cambiado la primera copia")
    settings = {
        "contenedor": marker["contenedor"],
        "usuario": pwd.getpwuid(os.getuid()).pw_name,
        "portatil": tailscale(client),
        "clave_portatil": ed25519(key),
    }
    with TemporaryDirectory(dir=PRIVATE) as tmp:
        config = Path(tmp) / "ajustes.json"
        config.write_text(json.dumps(settings))
        config = config.replace(PRIVATE / config.name)
    with password.open("rb") as stream:
        subprocess.run(
            [
                "sudo",
                "-S",
                "-p",
                "",
                "python3",
                "-I",
                "tools/copia/servidor/instalar.py",
                "--ajustes",
                config,
            ],
            stdin=stream,
            check=True,
        )
    folder = BASE / "copias"
    target = folder / source.name
    # Al activar el temporizador, systemd puede lanzar en el acto la copia atrasada,
    # que como mucho dura cinco minutos.
    with locked(folder, wait=330) as fd:
        if target.exists():
            if target.read_bytes() != data:
                raise ValueError("Ya existe otra copia con ese nombre")
            return
        with TemporaryDirectory(dir=folder, prefix=".primera-") as tmp:
            path = Path(tmp) / source.name
            path.write_bytes(data)
            if path.read_bytes() != data:
                raise ValueError("No se pudo copiar el ZIP íntegro")
            path.chmod(0o640)
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
            os.link(path, target)
            os.fsync(fd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("portatil")
    parser.add_argument("clave_publica")
    parser.add_argument("archivo_sudo", type=Path)
    args = parser.parse_args()
    activate(args.portatil, args.clave_publica, args.archivo_sudo)
