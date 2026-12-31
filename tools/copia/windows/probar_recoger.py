"""Prueba con PowerShell 7 en Linux, sin red ni perfil real."""

import hashlib
import json
import os
import subprocess
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory


class Pickup(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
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

    def local(self, day):
        path = self.folder / f"wallo-202501{day:02d}-000000.zip"
        data = str(day).encode()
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
            archive.writestr("manifiesto.json", json.dumps({"sha256": hashes}))
        return path.name, hashlib.sha256(path.read_bytes()).hexdigest()

    def test_newer_local(self):
        name, checksum = self.local(1)
        self.local(2)
        self.ssh.write_text(f"#!/bin/sh\necho {name} {checksum}\n")
        for _ in range(3):
            result = self.invoke()
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(list(self.folder.iterdir())), 2)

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
