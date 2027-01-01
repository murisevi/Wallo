"""Prueba SSH real, solo dentro del contenedor desechable descrito en PORTATIL.md."""

import base64
import configparser
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import threading
import time
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools.copia.servidor import instalar as install
from tools.copia.windows import preparar


def execute(*args, check=True):
    return subprocess.run(args, capture_output=True, check=check, timeout=10)


def publish(stamp):
    path = install.DATA / "copias" / f"wallo-{stamp}-073000.zip"
    with zipfile.ZipFile(path, "x") as archive:
        manifest = {}
        for file in ("restaurar.dump", "LEEME.txt", "movimientos.csv", "wallo.sqlite"):
            data = bytes(range(256)) + stamp.encode()
            archive.writestr(file, data)
            manifest[file] = hashlib.sha256(data).hexdigest()
        archive.writestr(
            "manifiesto.json",
            json.dumps(
                {
                    "sha256": manifest,
                    "migracion_conocida": True,
                    "filas": dict.fromkeys(
                        ("users", "bank_accounts", "transactions"), 1
                    ),
                }
            ),
        )
    path.chmod(0o640)
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


class Delivery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not Path("/.dockerenv").exists() or os.environ.get("WCPR_TEST") != "1":
            raise RuntimeError("Solo en Docker de prueba")
        if not Path("/usr/bin/python3").exists():
            Path("/usr/bin/python3").symlink_to(shutil.which("python3"))
        for key in ("host", "client"):
            execute("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "/tmp/" + key)
        cls.key = Path("/tmp/client.pub").read_text()
        # Como en el servidor: el SSD es del usuario que hace las copias.
        owner = pwd.getpwnam("nobody")
        os.chown(install.SSD, owner.pw_uid, owner.pw_gid)
        install.SSD.chmod(0o755)
        cls.without_ssd(owner)
        install.setup(owner, install.authorized("127.0.0.1", cls.key))
        cls.state = install.DATA / "estado/recibida.json"
        cls.old, cls.old_hash = publish("20250101")
        cls.latest, cls.digest = publish("20250102")
        (install.DATA / "copias/wallo-20250103-073000.zip").symlink_to("/etc/passwd")
        Path("/tmp/known").write_text("127.0.0.1 " + Path("/tmp/host.pub").read_text())
        cls.server = subprocess.Popen(
            [
                "/usr/sbin/sshd",
                "-D",
                "-e",
                "-f",
                "/dev/null",
                "-o",
                "ListenAddress=127.0.0.1",
                "-o",
                "PasswordAuthentication=no",
                "-h",
                "/tmp/host",
            ]
        )
        cls.addClassCleanup(cls.server.wait, timeout=5)
        cls.addClassCleanup(cls.server.terminate)
        time.sleep(0.3)

    @classmethod
    def without_ssd(cls, owner):
        """Antes de instalar: sin el SSD no se crea la cuenta ni ninguna carpeta."""
        with TemporaryDirectory() as tmp:
            ssd = Path(tmp)
            with patch.multiple(install, SSD=ssd, DATA=ssd / "wallo-copia"):
                try:
                    install.setup(owner, install.authorized("127.0.0.1", cls.key))
                except SystemExit as exc:
                    assert "SSD no está montado" in str(exc)
                else:
                    raise AssertionError("Instala sin el SSD")
            assert not list(ssd.iterdir())
        assert not install.BASE.exists()
        assert install.ACCOUNT not in [user.pw_name for user in pwd.getpwall()]

    def ssh(self, *args, options=(), bind="127.0.0.1"):
        return execute(
            "ssh",
            "-F",
            "/dev/null",
            "-i",
            "/tmp/client",
            "-b",
            bind,
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ConnectTimeout=3",
            "-o",
            "UserKnownHostsFile=/tmp/known",
            "-o",
            "StrictHostKeyChecking=yes",
            *options,
            "wallo-copia@127.0.0.1",
            *args,
            check=False,
        )

    def test_user_links(self):
        """El usuario puede cambiar carpetas del SSD: root no sigue sus enlaces."""
        with TemporaryDirectory() as tmp:
            link = Path(tmp) / "enlace"
            link.symlink_to("/etc")
            before = Path("/etc").stat()
            with self.assertRaises(OSError):
                install.directory(link, 65534, 65534, 0o777)
            after = Path("/etc").stat()
        self.assertEqual((before.st_uid, before.st_mode), (after.st_uid, after.st_mode))

    def test_remove(self):
        """Quita la clave y las unidades y conserva las copias y el estado."""
        with (
            TemporaryDirectory() as tmp,
            patch.object(install, "UNITS", Path(tmp)),
            patch.object(install, "systemctl") as systemctl,
            patch("sys.argv", ["instalar", "--quitar"]),
        ):
            for name in (install.SERVICE, install.TIMER):
                (Path(tmp) / name).touch()
            key = install.KEYS.read_text()
            try:
                install.main()
                self.assertFalse(list(Path(tmp).iterdir()))
                self.assertEqual(self.ssh("ultima", "-").returncode, 255)
            finally:
                install.write(install.KEYS, key)
            systemctl.assert_any_call("disable", "--now", install.TIMER)
        self.assertTrue(self.latest.is_file())
        self.assertEqual(self.ssh("ultima", "-").returncode, 0)

    def test_retries(self):
        unit = configparser.ConfigParser()
        unit.read(install.HERE / install.SERVICE)
        self.assertEqual(unit["Service"]["Restart"], "on-failure")
        self.assertEqual(unit["Service"]["RestartSec"], "10min")
        self.assertEqual(unit["Unit"]["StartLimitBurst"], "3")
        self.assertEqual(unit["Unit"]["StartLimitIntervalSec"], "1h")

    def test_director(self):
        # Procesos independientes, sin terminal. La creación real se prueba en probar_portatil.
        home = Path("/tmp/director")
        home.mkdir()
        fake = home / "sudo"
        fake.write_text("#!/bin/sh\nexit 0\n")
        fake.chmod(0o700)
        env = dict(
            os.environ, HOME=str(home), PATH=str(home) + ":" + os.environ["PATH"]
        )
        address = str(install.ipaddress.IPv4Network("100.64.0.0/10")[1])
        for turn in range(2):
            for args in [
                [
                    "-c",
                    f"from tools.copia.director import primera as p; p.backup.create=lambda *args: p.Path('{self.old}'); p.first('wcpr-test')",
                ],
                ["-m", "tools.copia.director.preparar", address, "/tmp/host.pub"],
                ["-m", "tools.copia.director.activar", address, self.key, "/dev/null"],
            ]:
                if args[1].endswith("activar"):
                    folder = install.SSD / "wallo-portatil/primera"
                    shutil.copy(self.old, folder / self.old.name)
                    if turn == 0:
                        self.old.unlink()
                    # Como la copia diaria que systemd lanza al instalar.
                    fd = os.open(self.old.parent, os.O_DIRECTORY)
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    threading.Timer(2, os.close, [fd]).start()
                subprocess.run(
                    ["python", "-B", *args],
                    check=True,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                )
        self.assertFalse(list(self.old.parent.glob(".primera-*")))

    def test_windows_package(self):
        target = Path("/tmp/instalar.ps1")
        key = Path("/tmp/host.pub").read_text()
        config = {
            "servidor": str(install.ipaddress.IPv4Network("100.64.0.0/10")[1]),
            "clave_servidor": key,
        }
        preparar.prepare(config, target)
        body = target.read_text(encoding="ascii")
        self.assertIn(install.ed25519(key), body)
        self.assertNotIn(install.ed25519(self.key), body)
        self.assertNotIn("PRIVATE KEY", body)
        payload = re.search(r"\$payload = '([^']+)'", body)[1]
        self.assertEqual(
            base64.b64decode(payload), (preparar.HERE / "recoger.ps1").read_bytes()
        )
        with self.assertRaises(ValueError):
            preparar.prepare(config, preparar.HERE / "privado.ps1")

    def test_corruption(self):
        data = self.latest.read_bytes()
        future, _ = publish("29991231")
        try:
            for bad in (data[:-300], b""):
                self.latest.write_bytes(bad)
                result = self.ssh("ultima", "-")
                self.assertEqual(
                    result.stdout, f"{self.old.name} {self.old_hash}\n".encode()
                )
                for path in (self.latest, future):
                    result = self.ssh("dame", path.name)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(result.stdout)
        finally:
            self.latest.write_bytes(data)
            future.unlink()

    def test_delivery(self):
        self.state.write_text("{")
        self.state.chmod(0o644)
        for value in ("-", self.old_hash, self.digest, self.old_hash, self.digest):
            reply = self.ssh("ultima", value)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            self.assertEqual(
                reply.stdout, f"{self.latest.name} {self.digest}\n".encode()
            )
        self.assertEqual(
            json.loads(self.state.read_bytes()),
            {"fecha": "2025-01-02T07:30:00+00:00", "sha256": self.digest},
        )
        for path in (self.old, self.latest):
            reply = self.ssh("dame", path.name)
            self.assertEqual(reply.returncode, 0)
            self.assertEqual(reply.stdout, path.read_bytes())

    def test_reject(self):
        previous = self.state.read_bytes() if self.state.exists() else None
        for command in [
            "",
            "id",
            "dame ../estado/recibida.json",
            "dame /etc/passwd",
            "dame wallo-20250103-073000.zip",
            "dame wallo-19990101-073000.zip",
            "dame " + self.latest.name + "; id",
            "ultima -\nid",
            "ultima - extra",
            "ultima $(id)",
            "ultima " + "a" * 64,
            "dame " + self.latest.name + "\n",
        ]:
            result = self.ssh(command)
            self.assertNotEqual(result.returncode, 0, command)
            self.assertFalse(result.stdout)
        self.assertEqual(
            self.state.read_bytes() if self.state.exists() else None, previous
        )

    def test_restrictions(self):
        self.assertEqual(self.ssh("ultima", "-", bind="127.0.0.2").returncode, 255)
        self.assertNotEqual(self.ssh(options=("-tt",)).returncode, 0)
        tunnel = self.ssh(
            options=("-N", "-o", "ExitOnForwardFailure=yes", "-R", "0:127.0.0.1:22")
        )
        self.assertEqual(tunnel.returncode, 255)
        self.assertIn(b"forwarding failed", tunnel.stderr)
        self.assertNotEqual(self.ssh(options=("-W", "127.0.0.1:22")).returncode, 0)
        for folder in (
            install.DATA / "copias",
            install.DATA,
            install.SSD,
            install.KEYS.parent,
            install.BASE,
        ):
            self.assertNotEqual(
                execute(
                    "runuser",
                    "-u",
                    install.ACCOUNT,
                    "--",
                    "test",
                    "-w",
                    folder,
                    check=False,
                ).returncode,
                0,
            )
        with self.assertRaises(ValueError):
            install.tailscale("127.0.0.1")
        with self.assertRaises(ValueError):
            install.ed25519('command="id" ' + self.key)
        self.assertEqual(
            install.ed25519(self.key + "\nother"), " ".join(self.key.split()[:2])
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
