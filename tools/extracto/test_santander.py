"""Run on the host with python3 -m unittest tools.extracto.test_santander."""

import csv
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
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
MEASURED = ["--ocultas", "one", "--cierre=15.80"]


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

    def tearDown(self):
        # Neither the private folder of the report nor anything inside it.
        self.assertEqual(list(self.root.glob("**/.wallo-*")), [])

    def program(self, name, body):
        path = self.root / name
        path.write_text("#!/bin/sh\nset -eu\n" + body)
        path.chmod(0o700)

    def start(
        self, digest=None, action="preview", options=(), path=None, measured=MEASURED
    ):
        digest = digest or hashlib.sha256(self.source.read_bytes()).hexdigest()
        data = self.root / "data"
        data.write_text("\n".join([digest, *measured]) + "\n")
        return subprocess.Popen(
            [
                SCRIPT,
                "xls-test",
                self.source,
                data,
                self.output,
                action,
                *options,
            ],
            cwd=self.root,
            env={"PATH": path or f"{self.root}:{os.environ['PATH']}"},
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
        data = (self.root / "received").read_text().split("\n", 1)[1]
        self.assertEqual(list(csv.reader(io.StringIO(data))), [HEADERS, VALUES])
        parsed = read_statement(
            io.StringIO(data), currency="EUR", expected_rows=1, closing=Decimal("15.80")
        )
        self.assertEqual(parsed.opening, Decimal("20.90"))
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
        data = (self.root / "received").read_text().split("\n", 1)[1]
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
            self.check_exit(self.start(measured=(option,)))
            self.assertFalse((self.root / "profile").exists())

    def test_what_was_measured_only_goes_by_stdin(self):
        code = "--codigo=" + "a" * 64
        for action, options in (
            ("preview", ["--revisados=2"]),
            ("apply", [code, "--revisados=2"]),
            ("undo", []),
            ("status", []),
            ("doubts", []),
            ("decide", [code, "--altas=1,12", "--copias=3"]),
        ):
            self.program(
                "docker",
                """cat >received
printf '%s\\n' "$@" >args
env >environment
tr '\\0' '\\n' </proc/$PPID/cmdline >parent
echo '{"counts":{},"html":""}'
""",
            )
            self.check_exit(self.start(action=action, options=options), 0)
            self.output.unlink()
            self.assertEqual(
                (self.root / "args").read_text().split(),
                "exec -i xls-test python -m app.banking.recovery".split() + [action],
            )
            header, *_ = (self.root / "received").read_text().splitlines()
            digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
            self.assertEqual(
                json.loads(header), [f"--sha256={digest}", *MEASURED, *options]
            )
            for name in ("environment", "parent"):
                self.assertNotIn("15.80", (self.root / name).read_text())

    def test_nothing_else_is_accepted_in_the_command_line(self):
        for option in ("--cierre=15.80", "--revisados", "--codigo=a", "x"):
            self.check_exit(self.start(options=(option,)))
            self.assertFalse((self.root / "profile").exists())

    def test_an_option_of_another_action_or_twice_never_reaches_backend(self):
        code, reviewed = "--codigo=" + "a" * 64, "--revisados=1"
        for action, *options in (
            ("undo", reviewed),
            ("undo", code),
            ("status", code),
            ("doubts", code),
            ("preview", code),
            ("preview", "--altas=1"),
            ("apply", code, "--copias=1"),
            ("apply", code, reviewed, "--revisados=0"),
            ("apply", code, code),
            ("decide", code, reviewed),
            ("decide", code, "--altas=1", "--altas=2"),
            ("decide", code, "--altas="),
            ("decide", code, "--altas=1,"),
        ):
            output = self.check_exit(self.start(action=action, options=options))
            self.assertIn("No se pudo", output)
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
        for action in ("apply", "undo", "decide"):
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

    def test_status_says_it_and_never_claims_that_nothing_was_saved(self):
        # Somebody asks after a 4: a failure now says nothing about what happened then.
        def respond(body):
            self.program("docker", "cat >/dev/null\nprintf '%s\\n' \"$@\" >args\n" + body)

        states = {
            "absent": "no está aplicado",
            "applied": "está aplicado",
            "undone": "está deshecho",
            "running": "en curso",
        }
        for state, text in states.items():
            respond(f"""echo '{{"counts":{{}},"html":"{PRIVATE}","state":"{state}"}}'""")
            self.assertIn(text, self.check_exit(self.start(action="status"), 0))
            self.assertIn("status\n", (self.root / "args").read_text())
            self.output.unlink()

        respond(f"""echo '{{"counts":{{}},"html":"{PRIVATE}","stopped":"state"}}'""")
        output, _ = (process := self.start(action="status")).communicate(timeout=30)
        self.assertEqual(process.returncode, 3)
        self.assertIn("solo en parte", output)
        self.output.unlink()
        outputs = [output]
        for body in ("exit 1", "echo not json", "kill -INT $PPID; sleep 5"):
            respond(body)
            process = self.start(action="status")
            output, _ = process.communicate(timeout=30)
            self.assertIn(process.returncode, (1, 130))
            outputs.append(output)
        # It is known, even if the list cannot be written.
        respond(
            "mv result.html archived; echo other >result.html\n"
            f"""echo '{{"counts":{{}},"html":"{PRIVATE}","state":"applied"}}'"""
        )
        output, _ = (process := self.start(action="status")).communicate(timeout=30)
        self.assertEqual(process.returncode, 1)
        self.assertIn("está aplicado", output)
        for each in (*outputs, output):
            self.assertNotIn("No se ha guardado", each)
            self.assertNotIn(PRIVATE, each)

    def test_state_and_reason_must_be_known_and_never_together(self):
        for extra in (f'"state":"{PRIVATE}"', '"state":"applied","stopped":"busy"'):
            self.program(
                "docker",
                f"cat >/dev/null\necho '{{\"counts\":{{}},\"html\":\"\",{extra}}}'\n",
            )
            self.check_exit(self.start(action="status"))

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
        answer = f"""echo '{{"counts":{{"created":1}},"html":"{PRIVATE}"}}'"""
        stopped = f"""echo '{{"counts":{{}},"html":"{PRIVATE}","stopped":"doubt"}}'"""
        nothing, done = "No se ha guardado nada", "No la repitas"
        replacements = (
            "mv result.html archived; echo other >result.html",
            "echo other >new; ln result.html archived; mv -f new result.html",
            "mv result.html archived; echo other >new; ln -s new result.html",
        )
        for replace in replacements:
            for body, action, expected, message in (
                (answer, "apply", 5, done),
                (answer, "undo", 5, done),
                (answer, "preview", 1, nothing),
                # It did answer: nothing was saved, whatever happened to the list.
                (stopped, "apply", 1, nothing),
                ("exit 1", "preview", 1, nothing),
                ("exit 1", "apply", 4, "No se sabe"),
            ):
                with self.subTest(replace, body=body, action=action):
                    self.program("docker", f"cat >/dev/null\n{replace}\n{body}")
                    process = self.start(action=action)
                    output, _ = process.communicate(timeout=30)
                    self.assertEqual(process.returncode, expected, output)
                    self.assertIn(message, output)
                    self.assertNotIn(PRIVATE, output)
                    self.assertEqual(self.output.read_text(), "other\n")
                    # Whoever took the reservation away has an empty file.
                    self.assertEqual((self.root / "archived").read_text(), "")
                    for name in ("result.html", "archived", "new"):
                        (self.root / name).unlink(missing_ok=True)

    def test_removed_destination_is_not_written(self):
        self.program(
            "docker",
            f"""cat >/dev/null
rm result.html
echo '{{"counts":{{}},"html":"{PRIVATE}","code":"{"a" * 64}"}}'
""",
        )
        output = self.check_exit(self.start())
        # Nobody can approve a list that they have not seen.
        self.assertNotIn("Código", output)

    def test_opened_reservation_does_not_open_the_report(self):
        self.program(
            "docker",
            """cat >/dev/null
chmod 644 result.html
ln result.html archived
echo '{"counts":{},"html":"Secreto, inventado"}'
""",
        )
        self.check_exit(self.start(action="apply"), 0)
        self.assertEqual(self.output.read_text(), PRIVATE)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.output.stat().st_nlink, 1)
        self.assertEqual((self.root / "archived").read_text(), "")

    def test_backend_that_cannot_be_launched_saves_nothing(self):
        (self.root / "docker").write_text("#!/absent/interpreter\n")
        # The real one would be the next in the PATH.
        for name in ("sh", "python3", "unshare", "cp", "dirname", "readlink"):
            (self.root / name).symlink_to(shutil.which(name))
        output = self.check_exit(self.start(action="apply", path=str(self.root)))
        self.assertIn("No se ha guardado nada", output)

    def test_cleanup_recovers_permissions_without_following_links(self):
        outside = self.root / "outside"
        outside.mkdir(mode=0o500)
        self.program(
            "soffice",
            f"""echo "$HOME" >"$(dirname "$0")/profile"
cp statement.xls statement.fods
mkdir -p backup/inner
cp statement.xls backup/inner/book
ln -s {outside} backup/link
chmod 0 backup/inner
chmod 500 backup
""",
        )
        self.check_exit(self.start(), 0)
        self.assertEqual(outside.stat().st_mode & 0o777, 0o500)

    def test_incomplete_cleanup_stops_before_backend(self):
        # The program of the script, unable to delete anything.
        delete = "shutil.rmtree(WORKSPACE, ignore_errors=True)"
        self.assertIn(delete, SCRIPT.read_text())
        self.program(
            "python3",
            f"sed 's/{delete}/pass/' >patched\nexec {sys.executable} \"$@\" <patched\n",
        )
        wait = 'touch "$(dirname "$0")/ready"; exec sleep 20'
        for last, expected in (("cp statement.xls statement.fods", 1), (wait, 130)):
            self.program(
                "soffice", f'echo "$HOME" >"$(dirname "$0")/profile"\n{last}\n'
            )
            with self.start(action="apply") as process:
                if last == wait:
                    self.wait_for("ready")
                    process.send_signal(signal.SIGINT)
                output, _ = process.communicate(timeout=30)
            left = Path((self.root / "profile").read_text().strip())
            self.assertTrue((left / "statement.xls").exists())
            shutil.rmtree(left)
            self.assertEqual(process.returncode, expected, output)
            self.assertIn("No se pudo borrar la copia temporal", output)
            self.assertIn("No se ha guardado nada", output)
            self.assertFalse((self.root / "received").exists())
            self.assertFalse(self.output.exists())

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
            fakes = {self.root / name for name in ("profile", "network", "data")}
            self.assertEqual(set(self.root.iterdir()), before | fakes)
