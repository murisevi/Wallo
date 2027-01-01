"""The script with the real backend, from the workbook to the undo.

Run on the host, with a container that has the code of Backend/ as its working folder
and DATABASE_URL pointing to an empty, disposable PostgreSQL database:

    WALLO_TEST_CONTAINER=name python3 -m unittest tools.extracto.test_recovery
"""

import csv
import hashlib
import io
import json
import os
import re
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tools.extracto.test_santander import SCRIPT, sheet

CONTAINER = os.environ.get("WALLO_TEST_CONTAINER")
WORLD = ["python", "-m", "tests.banking.recovery_support"]


@unittest.skipUnless(CONTAINER, "Set WALLO_TEST_CONTAINER to a disposable backend")
class FromStartToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        made = subprocess.run(
            ["docker", "exec", CONTAINER, *WORLD], check=True, capture_output=True
        )
        world = json.loads(made.stdout)
        cls.options = world["options"]
        [cls.closing] = (o[9:] for o in cls.options if o.startswith("--cierre="))
        flat = cls.root / "statement.fods"
        flat.write_text(sheet(*csv.reader(io.StringIO(world["csv"], newline=""))))
        subprocess.run(
            ["unshare", "-rn", "soffice"]
            + [f"-env:UserInstallation={(cls.root / 'lo').as_uri()}", "--headless"]
            + ["--infilter=OpenDocument Spreadsheet Flat XML"]
            + ["--convert-to", "xls:MS Excel 97", str(flat)],
            cwd=cls.root,
            check=True,
            capture_output=True,
            timeout=60,
        )
        cls.source = cls.root / "statement.xls"
        # The ids depend on the file, and nothing else does.
        digest = hashlib.sha256(cls.source.read_bytes()).hexdigest()
        cls.data = cls.root / "data"
        cls.data.write_text("\n".join([digest, *cls.options]) + "\n")
        cls.began = int(time.time())

    def start(self, action, *options):
        self.html = self.root / f"{time.monotonic_ns()}.html"
        return subprocess.Popen(
            [SCRIPT, CONTAINER, self.source, self.data, self.html, action, *options],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    def check(self, expected, text, action, *options):
        process = self.start(action, *options)
        output, _ = process.communicate(timeout=60)
        self.assertEqual(process.returncode, expected, output)
        self.assertIn(text, output)
        # The code can have any digits.
        shown = re.sub("[0-9a-f]{64}", "", output)
        for private in ("Kiosk", "Farmacia", "500", "1.264"):
            self.assertNotIn(private, shown)
        self.assertEqual(self.html.stat().st_mode & 0o777, 0o600)
        return output

    def test_all_of_it(self):
        self.check(0, "no está aplicado", "status")
        output = self.check(0, "created 6\n", "preview")
        self.assertIn("Kiosk Inventado", self.html.read_text())
        code = re.search("^Código ([0-9a-f]{64})$", output, re.M)[1]

        self.check(3, "Repite la vista previa", "apply", "--codigo=" + "0" * 64)
        self.check(3, "por revisar", "preview", "--revisados=1")
        applied = self.check(0, "está aplicado", "apply", "--codigo=" + code)
        self.assertEqual(applied.splitlines()[:8], output.splitlines()[:8])
        self.check(0, "Ya estaba así", "apply", "--codigo=" + code)
        self.check(0, "está deshecho", "undo")
        self.check(0, "está deshecho", "status")

        # Interrupted while it waits: it goes on, and status says how it ended.
        code = self.check(0, "Código", "preview").split()[-1]
        with subprocess.Popen(
            ["docker", "exec", CONTAINER, *WORLD, "6"], stdout=subprocess.PIPE
        ) as holder:
            holder.stdout.readline()
            process = self.start("apply", "--codigo=" + code)
            self.wait_until_it_runs()
            self.check_nothing_is_shown()
            process.send_signal(signal.SIGINT)
            output, _ = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 4, output)
            self.assertIn("No se sabe si se ha guardado", output)
            self.assertFalse(self.html.exists())
        for _ in range(20):
            output = self.check(0, "", "status")
            if "en curso" not in output:
                break
            time.sleep(1)
        self.assertEqual(output, "El extracto está aplicado.\n")

        # The bank sends one of them again, and somebody says what it is.
        self.check(0, "doubts 0\n", "doubts")
        subprocess.run(["docker", "exec", CONTAINER, *WORLD, "send"], check=True)
        self.check(0, "doubts 1\n", "status")
        code = self.check(0, "doubts 1\n", "doubts").split()[-1]
        self.assertIn("misma fecha valor", self.html.read_text())
        self.check(3, "no es de la lista", "decide", "--codigo=" + code, "--copias=2")
        output = self.check(
            0, "decisión está guardada", "decide", "--codigo=" + code, "--copias=1"
        )
        self.assertIn("doubts 0\ncopies 1\n", output)
        self.check(3, "Repite", "decide", "--codigo=" + code, "--copias=1")
        self.assertEqual(
            self.check(0, "", "status"), "El extracto está aplicado.\n"
        )
        self.check_nothing_is_kept()

    def assert_nothing_private(self, text):
        """Not even the ids of the accounts, which are also in the file of data."""
        measured = [o.split("=")[-1] for o in self.options if "-" in o[2:]]
        private = [each for each in measured if len(each) > 30]
        self.assertGreater(len(private), 3)
        for each in (*private, self.closing, "--cierre", "Kiosk", "ES9121"):
            self.assertNotIn(each, text)

    def check_nothing_is_shown(self):
        """What any user of the server can see of the processes, while it runs."""
        for where in ([], ["docker", "exec", CONTAINER]):
            seen = subprocess.run(
                [*where, "sh", "-c", "cat /proc/[0-9]*/cmdline /proc/[0-9]*/environ"],
                capture_output=True,
            ).stdout.decode(errors="replace")
            self.assertIn("app.banking.recovery", seen)
            self.assert_nothing_private(seen)

    def check_nothing_is_kept(self):
        events = subprocess.run(
            ["docker", "events", f"--since={self.began}", f"--until={int(time.time())}"]
            + [f"--filter=container={CONTAINER}", "--format={{json .}}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertGreater(events.count("exec_create: python -m app.banking.rec"), 8)
        self.assert_nothing_private(events)
        for command in ("inspect", "logs"):
            kept = subprocess.run(
                ["docker", command, CONTAINER], capture_output=True, check=True
            )
            self.assert_nothing_private((kept.stdout + kept.stderr).decode())

    def wait_until_it_runs(self):
        for _ in range(100):
            found = subprocess.run(
                ["docker", "exec", CONTAINER, "python", "-c"]
                + [
                    "from app.banking.recovery import is_another_running as r;"
                    "raise SystemExit(not r())"
                ]
            )
            if found.returncode == 0:
                return
        self.fail("apply")


if __name__ == "__main__":
    unittest.main()
