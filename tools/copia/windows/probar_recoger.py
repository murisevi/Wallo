"""Prueba con PowerShell 7 en Linux, sin red ni perfil real."""

import hashlib
import json
import os
import subprocess
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory


class Pickup(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = self.home = Path(tmp.name)
        self.folder = home / "WalloCopias"
        self.folder.mkdir()
        self.script = home / "recoger.ps1"
        self.script.write_bytes(Path(__file__).with_name("recoger.ps1").read_bytes())
        self.result = home / "resultado.txt"
        self.env = dict(os.environ, USERPROFILE=str(home), SystemRoot=str(home))
        (home / ".wallo-ssh").mkdir()
        (home / ".wallo-ssh/servidor").write_text(".".join(map(str, [100, 64, 0, 1])))
        self.ssh = home / "System32/OpenSSH/ssh.exe"
        self.ssh.parent.mkdir(parents=True)
        self.ssh.write_text("#!/bin/sh\nexit 255\n")
        self.ssh.chmod(0o700)

    def invoke(self):
        return subprocess.run(
            ["pwsh", "-NoProfile", "-File", self.script],
            check=False,
            capture_output=True,
            env=self.env,
            timeout=15,
        )

    def local(self, day, folder=None, **manifest):
        """Un ZIP del día indicado, contado desde el 1 de enero."""
        date = datetime(2025, 1, 1, 7, 30, tzinfo=timezone.utc) + timedelta(day - 1)
        path = (folder or self.folder) / date.strftime("wallo-%Y%m%d-%H%M%S.zip")
        data = str(day).encode()
        manifest = {
            "fecha": date.isoformat(),
            "historial_cambiado": False,
            "migracion_conocida": True,
        } | manifest
        with zipfile.ZipFile(path, "w") as archive:
            hashes = {}
            for name in (
                "restaurar.dump",
                "LEEME.txt",
                "wallo.sqlite",
                "movimientos.csv",
            ):
                archive.writestr(name, data)
                hashes[name] = hashlib.sha256(data).hexdigest()
            manifest["sha256"] = hashes
            archive.writestr("manifiesto.json", json.dumps(manifest))
        return path.name, hashlib.sha256(path.read_bytes()).hexdigest()

    def test_newer_local(self):
        name, checksum = self.local(1)
        self.local(2)
        self.ssh.write_text(f"#!/bin/sh\necho {name} {checksum}\n")
        for _ in range(3):
            result = self.invoke()
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(list(self.folder.iterdir())), 2)

    def serve(self, name, checksum):
        """El servidor ofrece esta copia. cmd la deja donde la redirección."""
        self.ssh.write_text(f"#!/bin/sh\necho {name} {checksum}\n")
        cmd = self.home / "System32/cmd.exe"
        cmd.write_text(
            f"#!/bin/sh\ncp '{self.home}/{name}' '{self.folder}/wallo.zip.parcial'\n"
        )
        cmd.chmod(0o700)

    def test_warning(self):
        for day, warning, expected in (
            (1, {"migracion_conocida": False}, r" AVISO - .*2025-01-01 .*restaurar"),
            (2, {"historial_cambiado": True}, r" AVISO - .*2025-01-02 .*movimientos"),
            (
                3,
                {"historial_cambiado": True, "migracion_conocida": False},
                r" AVISO - copia del 2025-01-03 07:30 UTC .*movimientos.*restaurar",
            ),
            (4, {}, r" OK - copia del 2025-01-04 07:30 UTC comprobada$"),
        ):
            name, checksum = self.local(day, self.home, **warning)
            self.serve(name, checksum)
            # Primero la descarga. Después ya la tiene.
            for turn in range(2):
                with self.subTest(day, turn=turn):
                    self.result.unlink(missing_ok=True)
                    result = self.invoke()
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertRegex(self.result.read_text().strip(), expected)
            self.assertTrue((self.folder / name).exists())
        # La del servidor es anterior a la última local, que está sin aviso.
        name, checksum = self.local(3, historial_cambiado=True)
        self.serve(name, checksum)
        self.assertEqual(self.invoke().returncode, 0)
        self.assertRegex(self.result.read_text(), "AVISO - copia del 2025-01-03")

    def test_keep_last_good(self):
        names = {}
        for day in range(1, 42):
            marked = {
                "historial_cambiado": day > 3,
                # La 5 también, por un daño ocurrido durante el aviso.
                "referencias": [names[d] for d in (3, 5) if 3 < day and d < day],
            }
            folder = self.home if day == 41 else None
            names[day], checksum = self.local(day, folder, **marked)
        self.serve(names[41], checksum)
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        # Las 30 últimas, la primera de cada mes, la última buena y las referencias.
        kept = {names[day] for day in (1, 3, 5, *range(12, 42))}
        self.assertEqual({path.name for path in self.folder.iterdir()}, kept)

    def test_clipboard(self):
        body = Path(__file__).with_name("instalar.ps1").read_text()
        self.assertLess(
            body.index("Set-Clipboard"), body.index("New-ScheduledTaskAction")
        )

    def test_log(self):
        self.assertNotEqual(self.invoke().returncode, 0)
        self.assertRegex(
            self.result.read_text(), r"\d{4}-.*ERROR - No se pudo consultar"
        )
        name, checksum = self.local(1)
        self.ssh.write_text(f"#!/bin/sh\necho {name} {checksum}\n")
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(self.result.read_text(), r"\d{4}-.* OK ")


if __name__ == "__main__":
    unittest.main()
