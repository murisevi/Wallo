"""Instalación explícita de la entrega y del temporizador. Requiere root."""

import argparse
import base64
import grp
import ipaddress
import json
import os
import pwd
import re
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile

HERE = Path(__file__).resolve().parent
BASE = Path("/var/lib/wallo-copia")
ACCOUNT = "wallo-copia"
KEYS = BASE / ".ssh/authorized_keys"
UNITS = Path("/etc/systemd/system")
TIMER = "wallo-copia.timer"
SERVICE = "wallo-copia.service"


def ed25519(line):
    parts = line.split()
    if len(parts) < 2 or parts[0] != "ssh-ed25519":
        raise ValueError("Se requiere una clave pública Ed25519")
    raw = base64.b64decode(parts[1], validate=True)
    if len(raw) != 51 or not raw.startswith(
        b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 "
    ):
        raise ValueError("Clave Ed25519 inválida")
    return " ".join(parts[:2])


def tailscale(value):
    address = ipaddress.IPv4Address(value)
    if address not in ipaddress.IPv4Network("100.64.0.0/10"):
        raise ValueError("Se requiere una IPv4 de Tailscale")
    return str(address)


def authorized(ip, key):
    return (
        f'from="{ip}",restrict,command="/usr/bin/python3 -I {BASE}/entregar.py" '
        f"{ed25519(key)}\n"
    )


def write(path, data):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o644)
        os.replace(tmp.name, path)


def setup(owner, line):
    try:
        user = pwd.getpwnam(ACCOUNT)
    except KeyError:
        subprocess.run(
            [
                "useradd",
                "--system",
                "--user-group",
                "--no-create-home",
                "--home-dir",
                str(BASE),
                "--shell",
                "/bin/sh",
                "--password",
                "*",
                ACCOUNT,
            ],
            check=True,
        )
        user = pwd.getpwnam(ACCOUNT)
    group = grp.getgrnam(ACCOUNT)
    status = subprocess.run(
        ["passwd", "-S", ACCOUNT], capture_output=True, check=True, text=True
    ).stdout.split()

    if (
        status[1] != "L"
        or user.pw_dir != str(BASE)
        or user.pw_shell != "/bin/sh"
        or user.pw_gid != group.gr_gid
        or os.getgrouplist(ACCOUNT, user.pw_gid) != [user.pw_gid]
        or group.gr_mem
        or user.pw_uid == 0
    ):
        raise ValueError("Revisar la cuenta de entrega existente")
    for folder, uid, gid, mode in [
        (BASE, 0, 0, 0o755),
        (KEYS.parent, 0, 0, 0o755),
        (BASE / "copias", owner.pw_uid, user.pw_gid, 0o2750),
        (BASE / "estado", user.pw_uid, owner.pw_gid, 0o750),
    ]:
        if folder.is_symlink():
            raise ValueError("Directorio inesperado")
        folder.mkdir(exist_ok=True)
        os.chown(folder, uid, gid)
        folder.chmod(mode)
    write(BASE / "entregar.py", (HERE / "entregar.py").read_text())
    write(KEYS, line)


def service(owner, repo, db):
    if not (
        re.fullmatch(r"[a-z_][a-z0-9_-]*", owner)
        and re.fullmatch(r"/[A-Za-z0-9_./-]+", str(repo))
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", db)
    ):
        raise ValueError("Usuario, ruta o contenedor no admitidos")
    return (
        (HERE / SERVICE)
        .read_text()
        .replace("@OWNER@", owner)
        .replace("@REPO@", str(repo))
        .replace("@DB@", db)
    )


def systemctl(*args):
    subprocess.run(["systemctl", *args], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_mutually_exclusive_group(required=True)
    cmd.add_argument("--ajustes", type=Path)
    cmd.add_argument("--quitar", action="store_true")
    args = parser.parse_args()
    if os.getuid() != 0:
        raise SystemExit("Requiere permisos de administrador")
    if args.quitar:
        KEYS.unlink(missing_ok=True)
        if (UNITS / TIMER).exists():
            systemctl("disable", "--now", TIMER)
        if (UNITS / SERVICE).exists():
            systemctl("stop", SERVICE)
        for name in (TIMER, SERVICE):
            (UNITS / name).unlink(missing_ok=True)
        systemctl("daemon-reload")
        return
    if not (HERE.parents[2] / ".wallo-commit").is_file():
        raise SystemExit(
            "Ejecuta primero tools/copia/director/fijar.sh y usa la carpeta fija"
        )
    config = json.loads(args.ajustes.read_bytes())
    owner = pwd.getpwnam(config["usuario"])
    if owner.pw_uid == 0 or owner.pw_name == ACCOUNT:
        raise ValueError("Se necesita el usuario sin privilegios que ejecuta Wallo")
    unit = service(owner.pw_name, HERE.parents[2], config["contenedor"])
    setup(owner, authorized(tailscale(config["portatil"]), config["clave_portatil"]))
    write(UNITS / SERVICE, unit)
    write(UNITS / TIMER, (HERE / TIMER).read_text())
    systemctl("daemon-reload")
    systemctl("enable", "--now", TIMER)


if __name__ == "__main__":
    main()
