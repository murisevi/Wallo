"""Run on the host with python3 -m unittest tools.extracto.test_santander."""

import csv
import hashlib
import io
import os
import signal
import subprocess
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

from Backend.app.banking.statement import StatementError, read_statement

SCRIPT = Path(__file__).with_name("santander.sh").resolve()
PRIVATE = "Secreto, inventado"
HEADERS = ["Fecha operación", "Fecha valor", "Concepto", "Importe", "Saldo"]
VALUES = ["05/02/2034", "06/02/2034", PRIVATE, "-5,10", "15,80"]


def sheet(*rows):
    xml = ""
    for row in rows:
        cells = "".join(
            f'<table:table-cell office:value-type="string"><text:p>{v}</text:p>'
            "</table:table-cell>"
            for v in row
        )
        xml += f"<table:table-row>{cells}</table:table-row>"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
    <office:document
      xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
      xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
      xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
      office:mimetype="application/vnd.oasis.opendocument.spreadsheet">
      <office:body><office:spreadsheet><table:table table:name="Test">
      {xml}</table:table></office:spreadsheet></office:body></office:document>"""


class Conversion(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "test.xls"
        self.source.write_text(sheet(HEADERS, VALUES))
        self.output = self.root / "result.html"
        self.program(
            "docker",
            """cat >received
printf '%s\\n' "$@" >args
echo '{"counts":{"created":1},"html":"Secreto, inventado"}'
""",
        )
        self.program(
            "soffice",
            """echo "$HOME" >"$(dirname "$0")/profile"
cp statement.xls statement.fods
""",
        )

    def program(self, name, body):
        path = self.root / name
        path.write_text("#!/bin/sh\nset -eu\n" + body)
        path.chmod(0o700)

    def start(self, digest=None):
        digest = digest or hashlib.sha256(self.source.read_bytes()).hexdigest()
        return subprocess.Popen(
            [
                SCRIPT,
                "xls-test",
                self.source,
                digest,
                self.output,
                "preview",
                "--limit",
                "3",
            ],
            cwd=self.root,
            env={"PATH": f"{self.root}:{os.environ['PATH']}"},
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    def check_exit(self, process, expected=1):
        output, _ = process.communicate(timeout=30)
        self.assertEqual(process.returncode, expected, output)
        self.assertNotIn(PRIVATE, output)
        marker = self.root / "profile"
        if marker.exists():
            folder = Path(marker.read_text().strip())
            self.assertEqual(folder.parent, Path("/dev/shm"))
            self.assertFalse(folder.exists())
        if expected:
            self.assertFalse(self.output.exists())
        return output

    def test_real_xls_without_network(self):
        (self.root / "soffice").unlink()
        ods = self.root / "test.fods"
        ods.write_bytes(self.source.read_bytes())
        self.source.unlink()
        subprocess.run(
            [
                "unshare",
                "-rn",
                "soffice",
                "-env:UserInstallation=" + (self.root / "lo").as_uri(),
                "--headless",
                "--infilter=OpenDocument Spreadsheet Flat XML",
                "--convert-to",
                "xls:MS Excel 97",
                ods,
            ],
            cwd=self.root,
            check=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(self.check_exit(self.start(), 0), "created 1\n")
        data = (self.root / "received").read_text()
        self.assertEqual(list(csv.reader(io.StringIO(data))), [HEADERS, VALUES])
        parsed = read_statement(
            io.StringIO(data), currency="EUR", expected_rows=1, closing=Decimal("15.80")
        )
        self.assertEqual(parsed.opening, Decimal("20.90"))
        args = (self.root / "args").read_text().splitlines()
        self.assertEqual(
            args[-4:],
            [
                "--sha256",
                hashlib.sha256(self.source.read_bytes()).hexdigest(),
                "--limit",
                "3",
            ],
        )
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.output.read_text(), PRIVATE)

    def test_numeric_cell_preserves_its_currency_for_validation(self):
        xml = sheet(HEADERS, VALUES).replace(
            'office:value-type="string"><text:p>-5,10',
            'office:value-type="currency" office:currency="GBP" '
            'office:value="-5.10"><text:p>-5,10',
        )
        self.source.write_text(xml)
        self.check_exit(self.start(), 0)
        data = (self.root / "received").read_text()
        with self.assertRaises(StatementError):
            read_statement(
                io.StringIO(data),
                currency="EUR",
                expected_rows=1,
                closing=Decimal("15.80"),
            )

    def test_unavailable_destination_stops_before_backend(self):
        self.output = self.root / "absent" / "report.html"
        self.check_exit(self.start())
        self.assertFalse((self.root / "received").exists())

    def test_no_overwrite(self):
        self.output.write_text("before")
        process = self.start()
        process.communicate(timeout=10)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(self.output.read_text(), "before")
        self.assertFalse((self.root / "received").exists())

    def test_bad_hash(self):
        self.check_exit(self.start("a" * 64))
        self.assertFalse((self.root / "profile").exists())

    def test_invalid_input_never_reaches_backend(self):
        for xml in (
            PRIVATE,
            sheet(HEADERS[:-1], VALUES),
            sheet(HEADERS, VALUES[:-1]),
            sheet(HEADERS + ["Saldo"], VALUES),
        ):
            self.source.write_text(xml)
            self.check_exit(self.start())
            self.assertFalse((self.root / "received").exists())

    def test_private_errors(self):
        self.program("docker", f'echo "{PRIVATE}" >&2\necho "{PRIVATE}"\nexit 1')
        self.check_exit(self.start())
        self.program("docker", """echo '{"counts":{"secreto":1},"html":"hidden"}'""")
        self.check_exit(self.start())

    def test_interrupt_cleans_up(self):
        self.program(
            "soffice",
            """echo "$HOME" >"$(dirname "$0")/profile"
exec sleep 30
""",
        )
        with self.start() as process:
            for _ in range(200):
                if (self.root / "profile").exists():
                    break
                time.sleep(0.02)
            process.send_signal(signal.SIGTERM)
            self.check_exit(process, 130)
            self.assertTrue((self.root / "profile").exists())
            self.assertFalse((self.root / "received").exists())

    def test_interrupt_while_waiting_for_report(self):
        self.program("docker", "cat >/dev/null\ntouch ready\nexec sleep 20\n")
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            before = set(self.root.iterdir())
            ready = self.root / "ready"
            with self.start() as process:
                for _ in range(200):
                    if ready.exists():
                        break
                    time.sleep(0.02)
                process.send_signal(sig)
                self.check_exit(process, 130)
            ready.unlink()
            self.assertEqual(set(self.root.iterdir()), before | {self.root / "profile"})
