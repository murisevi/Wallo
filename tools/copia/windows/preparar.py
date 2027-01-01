"""Empaqueta el instalador de Windows con la clave pública del servidor, fuera de Git."""

import argparse
import base64
import json
from pathlib import Path

from tools.copia.servidor.instalar import ed25519, tailscale

HERE = Path(__file__).resolve().parent


def prepare(config, output):
    if output.resolve().is_relative_to(HERE.parents[2]):
        raise ValueError("Guarda el instalador preparado fuera del repositorio")
    script = (HERE / "instalar.ps1").read_text(encoding="ascii")
    payload = base64.b64encode((HERE / "recoger.ps1").read_bytes()).decode()
    script = (
        script.replace("@SERVER@", tailscale(config["servidor"]))
        .replace("@HOSTKEY@", ed25519(config["clave_servidor"]))
        .replace("@PAYLOAD@", payload)
    )
    with output.open("x", encoding="ascii", newline="\r\n") as f:
        f.write(script)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ajustes", type=Path)
    parser.add_argument("salida", type=Path)
    args = parser.parse_args()
    prepare(json.loads(args.ajustes.read_bytes()), args.salida)
