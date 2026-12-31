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

from Backend.app.banking.statement import (
    DoubtError,
    MeasurementError,
    ReviewRequired,
    StatementError,
    read_statement,
)

SCRIPT = Path(__file__).with_name("santander.sh").resolve()
SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM)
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
readlink /proc/self/ns/net >"$(dirname "$0")/network"
cp statement.xls statement.fods
""",
        )

    def program(self, name, body):
        path = self.root / name
        path.write_text("#!/bin/sh\nset -eu\n" + body)
        path.chmod(0o700)

    def start(self, digest=None, action="preview", options=("--limit", "3")):
        digest = digest or hashlib.sha256(self.source.read_bytes()).hexdigest()
        return subprocess.Popen(
            [
                SCRIPT,
                "xls-test",
                self.source,
                digest,
                self.output,
                action,
                *options,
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

    def test_office_has_no_network_of_the_host(self):
        self.check_exit(self.start(), 0)
        network = (self.root / "network").read_text().strip()
        self.assertRegex(network, r"^net:\[\d+\]$")
        self.assertNotEqual(network, os.readlink("/proc/self/ns/net"))

    def test_unavailable_destination_stops_before_backend(self):
        self.output = self.root / "absent" / "report.html"
        self.check_exit(self.start())
        self.assertFalse((self.root / "received").exists())

    def test_hash_cannot_be_given_twice_even_abbreviated(self):
        for option in ("--sha256", "--sha256=" + "a" * 64, "--sha", "--s=a"):
            self.check_exit(self.start(options=(option,)))
            self.assertFalse((self.root / "profile").exists())

    def test_no_overwrite(self):
        self.output.write_text("before")
        process = self.start()
        process.communicate(timeout=10)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(self.output.read_text(), "before")
        self.assertFalse((self.root / "received").exists())

    def test_destination_taken_during_the_conversion_stops_before_backend(self):
        self.program(
            "soffice",
            'cp statement.xls statement.fods\necho before >"$(dirname "$0")/result.html"\n',
        )
        process = self.start(action="apply")
        output, _ = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 1, output)
        self.assertEqual(self.output.read_text(), "before\n")
        self.assertFalse((self.root / "received").exists())

    def test_bad_hash(self):
        self.check_exit(self.start("a" * 64))
        self.assertFalse((self.root / "profile").exists())

    def test_invalid_input_never_reaches_backend(self):
        good = sheet(HEADERS, VALUES)
        start, end = "<table:table ", "</table:table>"
        table = good[good.index(start) : good.index(end) + len(end)]
        for xml in (
            PRIVATE,
            sheet(HEADERS[:-1], VALUES),
            sheet(HEADERS, VALUES[:-1]),
            sheet(HEADERS + ["Saldo"], VALUES),
            good.replace("<table:table-cell", '<table:table-cell table:formula="1"'),
            good.replace(
                "<table:table-row><table:table-cell office:value-type="
                f'"string"><text:p>{VALUES[0]}',
                '<table:table-row table:number-rows-repeated="2">'
                '<table:table-cell office:value-type="string">'
                f"<text:p>{VALUES[0]}",
            ),
            good.replace(table, table + table),
        ):
            self.assertNotEqual(xml, good)
            self.source.write_text(xml)
            self.check_exit(self.start())
            self.assertFalse((self.root / "received").exists())

    def test_private_errors(self):
        self.program("docker", f'echo "{PRIVATE}" >&2\necho "{PRIVATE}"\nexit 1')
        self.check_exit(self.start())
        self.program("docker", """echo '{"counts":{"secreto":1},"html":"hidden"}'""")
        self.check_exit(self.start())

    def wait_for(self, name):
        for _ in range(500):
            if (self.root / name).exists():
                return
            time.sleep(0.01)
        self.fail(name)

    def test_unknown_result_once_apply_or_undo_has_started(self):
        bodies = (
            "exit 1",
            "echo not json",
            """echo '{"counts":{"secreto":1},"html":"hidden"}'""",
            """echo '{"counts":{},"html":"hidden","code":"ABC"}'""",
        )
        for action in ("apply", "undo"):
            for body in bodies:
                self.program("docker", "cat >/dev/null\n" + body)
                output = self.check_exit(self.start(action=action), 4)
                self.assertIn("No se sabe si se ha guardado", output)

    def test_interrupted_apply_is_unknown(self):
        self.program("docker", "cat >/dev/null\ntouch ready\nexec sleep 20\n")
        with self.start(action="apply") as process:
            self.wait_for("ready")
            process.send_signal(signal.SIGINT)
            output = self.check_exit(process, 4)
        self.assertIn("No se sabe si se ha guardado", output)

    def test_stop_publishes_the_private_list_and_a_fixed_reason(self):
        errors = (StatementError, MeasurementError, DoubtError, ReviewRequired)
        for action in ("preview", "apply"):
            for code in {error.code for error in errors}:
                self.program(
                    "docker",
                    f"""cat >/dev/null
echo '{{"counts":{{}},"html":"{PRIVATE}","stopped":"{code}"}}'
""",
                )
                process = self.start(action=action)
                output, _ = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 3, output)
                self.assertIn("No se ha guardado nada", output)
                self.assertNotIn(PRIVATE, output)
                self.assertEqual(self.output.read_text(), PRIVATE)
                self.output.unlink()

    def test_unknown_reason_is_not_shown(self):
        for extra in (f'"stopped":"{PRIVATE}"', f'"stopped":"doubt","code":"{"a" * 64}"'):
            self.program(
                "docker",
                f"cat >/dev/null\necho '{{\"counts\":{{}},\"html\":\"\",{extra}}}'\n",
            )
            self.check_exit(self.start())

    def test_failure_before_apply_starts_saves_nothing(self):
        self.source.write_text(PRIVATE)
        output = self.check_exit(self.start(action="apply"))
        self.assertIn("No se ha guardado nada", output)

    def test_destination_is_reserved_before_the_backend(self):
        # Another program cannot take the name while the backend works.
        self.program(
            "docker",
            """cat >/dev/null
if (set -C; echo other >result.html); then exit 1; fi
stat -c %a result.html >mode
echo '{"counts":{},"html":"Secreto, inventado"}'
""",
        )
        self.check_exit(self.start(action="apply"), 0)
        self.assertEqual(self.output.read_text(), PRIVATE)
        self.assertEqual((self.root / "mode").read_text(), "600\n")

    def test_replaced_destination_is_never_touched(self):
        for body, action, expected in (
            ("""echo '{"counts":{},"html":"hidden"}'""", "apply", 4),
            ("exit 1", "preview", 1),
        ):
            self.program(
                "docker",
                "cat >/dev/null\necho other >new\nmv -f new result.html\n" + body,
            )
            process = self.start(action=action)
            process.communicate(timeout=30)
            self.assertEqual(process.returncode, expected)
            self.assertEqual(self.output.read_text(), "other\n")
            self.output.unlink()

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

    def test_repeated_signals_never_cut_the_cleanup_short(self):
        # A big profile makes the cleanup long enough for the next signals.
        self.program(
            "soffice",
            """echo "$HOME" >"$(dirname "$0")/profile"
mkdir big && cd big && seq 15000 | xargs touch
touch "$(dirname "$0")/ready"
exec sleep 20
""",
        )
        for sig in (signal.SIGINT, signal.SIGQUIT):
            with self.start() as process:
                self.wait_for("ready")
                while process.poll() is None:
                    process.send_signal(sig)
                    time.sleep(0.005)
                self.check_exit(process, 130)
            (self.root / "ready").unlink()

    def test_signal_during_the_normal_cleanup(self):
        self.program(
            "soffice",
            """mkdir big && cd big
echo "$HOME" >"$(dirname "$0")/profile"
seq 15000 | xargs touch
cp ../statement.xls ../statement.fods
""",
        )
        self.program("docker", "cat >/dev/null\nexec sleep 20\n")
        with self.start() as process:
            self.wait_for("profile")
            big = Path((self.root / "profile").read_text().strip()) / "big"
            most = 0
            while (now := len(os.listdir(big))) >= most:
                most = now
            process.send_signal(signal.SIGINT)
            self.check_exit(process, 130)

    def test_interrupt_while_waiting_for_report(self):
        self.program("docker", "cat >/dev/null\ntouch ready\nexec sleep 20\n")
        for sig in SIGNALS:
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
            fakes = {self.root / "profile", self.root / "network"}
            self.assertEqual(set(self.root.iterdir()), before | fakes)
