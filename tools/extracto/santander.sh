#!/bin/bash
# santander.sh CONTAINER XLS SHA256 NEW_HTML {preview|apply|undo} [recovery options...]
# recovery reads five UTF-8 CSV columns on stdin. Its only stdout is one JSON
# object with html, counts and (for an approved preview) code. Never echo logs.
set -eu
umask 077
ulimit -c 0
exec python3 -I - "$@" 2>/dev/null <<'PY'
import csv
import hashlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
HEADINGS = ("FECHA OPERACION", "FECHA VALOR", "CONCEPTO", "IMPORTE", "SALDO")


class Interrupted(BaseException):
    """Unlike InterruptedError, this isn't retried by pipe polling."""


def interrupt(*_):
    raise Interrupted


def run(command, data=None, **kwargs):
    with subprocess.Popen(command, start_new_session=True, **kwargs) as process:
        try:
            output, _ = process.communicate(data, timeout=120)
            if process.returncode:
                raise ValueError
            return output
        except BaseException:
            # Also stop LibreOffice's children before removing their profile.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise


def value(cell):
    if TABLE + "formula" in cell.attrib:
        raise ValueError
    if OFFICE + "date-value" in cell.attrib:
        return cell.attrib[OFFICE + "date-value"]
    if OFFICE + "value" in cell.attrib:
        number = cell.attrib[OFFICE + "value"]
        currency = cell.get(OFFICE + "currency")
        return f"{number} {currency}" if currency else number
    for spaces in cell.iter(TEXT + "s"):
        spaces.text = " " * int(spaces.get(TEXT + "c", 1))
    return "\n".join("".join(p.itertext()) for p in cell.findall(TEXT + "p")).strip()


def cells(row):
    # Sparse indices keep LibreOffice's repeated empty columns cheap.
    result = {}
    index = 0
    for cell in row:
        if cell.tag not in (TABLE + "table-cell", TABLE + "covered-table-cell"):
            continue
        count = int(cell.get(TABLE + "number-columns-repeated", 1))
        if count < 1 or index + count > 16384:
            raise ValueError
        if data := value(cell):
            result.update(dict.fromkeys(range(index, index + count), data))
        index += count
    return result


def headings(data):
    found = {}
    for index, name in data.items():
        plain = unicodedata.normalize("NFKD", name.upper())
        plain = " ".join("".join(c for c in plain if not unicodedata.combining(c)).split())
        for heading in HEADINGS:
            if plain.startswith(heading):
                if heading in found:
                    raise ValueError
                found[heading] = index
    if len(found) == len(HEADINGS):
        return [found[key] for key in HEADINGS]


def extract(path):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    seen = False
    for sheet in ET.parse(path).iter(TABLE + "table"):
        columns = None
        for row in sheet.iter(TABLE + "table-row"):
            data = cells(row)
            if not data:
                continue
            if columns is None:
                columns = headings(data)
                if columns is None:
                    continue
                if seen:
                    raise ValueError
                seen = True
            if int(row.get(TABLE + "number-rows-repeated", 1)) != 1:
                raise ValueError
            values = [data.get(i, "") for i in columns]
            if not all(values):
                raise ValueError
            writer.writerow(values)
    if not seen:
        raise ValueError
    return stream.getvalue().encode("utf-8")


def convert(source, digest):
    with tempfile.TemporaryDirectory(dir="/dev/shm", prefix="wallo-xls-") as folder:
        root = Path(folder)
        xls = root / "statement.xls"
        xls.write_bytes(source.read_bytes())
        if hashlib.sha256(xls.read_bytes()).hexdigest() != digest:
            raise ValueError
        run(["unshare", "-rn", "soffice", "-env:UserInstallation=" + (root / "profile").as_uri(),
             "--headless", "--convert-to", "fods", "--outdir", folder, str(xls)],
            env={"PATH": os.environ["PATH"], "HOME": folder, "TMPDIR": folder},
            cwd=folder, stdout=subprocess.DEVNULL)
        return extract(root / "statement.fods")


def save(report, output, destination):
    counts = report["counts"]
    code = report.get("code")
    allowed = {"originals", "booked", "pending", "created", "hidden", "later", "review", "shops"}
    if not all(k in allowed and type(n) is int and n >= 0
               for k, n in counts.items()):
        raise ValueError
    if code is not None and not re.fullmatch("[0-9a-f]{64}", code):
        raise ValueError
    # Link only a complete private file. Never follow or overwrite an existing name.
    output.write(report["html"].encode("utf-8"))
    output.flush()
    os.link(output.name, destination)
    for key, n in counts.items():
        print(key, n)
    if code:
        print("Código", code)


def main():
    container, source, digest, output, action, *options = sys.argv[1:]
    destination = Path(output)
    if (action not in ("preview", "apply", "undo") or not re.fullmatch("[0-9a-f]{64}", digest)
            or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", container)
            or any(arg.split("=")[0] == "--sha256" for arg in options)
            or os.path.lexists(destination)):
        raise ValueError
    data = convert(Path(source), digest)
    # Check that the private report can be created before invoking apply or undo.
    with tempfile.NamedTemporaryFile(dir=destination.parent) as report:
        response = run(["docker", "exec", "-i", container, "python", "-m",
                        "app.banking.recovery", action, "--sha256", digest, *options],
                       data=data, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        save(json.loads(response), report, destination)


for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, interrupt)
try:
    main()
except Interrupted:
    print("Interrumpido.", flush=True)
    sys.exit(130)
except Exception:
    print("No se pudo procesar el extracto. Se omite el detalle por privacidad.", flush=True)
    sys.exit(1)
PY
