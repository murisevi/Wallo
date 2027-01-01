#!/bin/bash
# santander.sh CONTAINER XLS DATA NEW_HTML ACTION [OPTION...]
# ACTION and its options, each one only once:
#   preview [--revisados=N]             what would be done, and its code
#   apply --codigo=C [--revisados=N]    does exactly that
#   undo                                takes it back
#   status                              whether it is applied, and how many doubts
#   doubts                              later payments that were not added, and a code
#   decide --codigo=C [--altas=1,3] [--copias=2]
#                                       which ones are added and which ones are copies
# DATA is the private file of the measurement: the SHA256 of the XLS in the first line
# and then one recovery option per line. It has the closing balance, so none of it may
# be in a command line or in the environment: Docker keeps the ones of docker exec in
# its events. recovery gets it on stdin, as a JSON list in the first line. After it, the
# five UTF-8 CSV columns. Its only stdout is one JSON object with html, counts, state
# and (for an approved list) code. Never echo logs.
# If it stops on purpose, after rolling back, it still exits with 0 and adds one
# of the STOPPED codes: the private html then says which rows and why.
# apply, undo and decide must only answer once they have committed or rolled back.
# status changes nothing: it says whether the statement is applied, as after a 4.
# Exit codes: 0 done, 1 failed or 130 interrupted with nothing saved, 3 stopped
# with nothing saved, 4 when one of those three had started and nobody knows whether
# it was saved, and 5 when they finished but the html could not be written.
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
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from contextlib import contextmanager, suppress
from pathlib import Path

OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
HEADINGS = ("FECHA OPERACION", "FECHA VALOR", "CONCEPTO", "IMPORTE", "SALDO")
# StatementError.code in statement.py. Fixed texts: the detail is only in the html.
STOPPED = {
    "statement": "El extracto no se entiende o no cuadra.",
    "baseline": "Wallo no tiene lo mismo que al medir.",
    "doubt": "Hay filas o movimientos dudosos.",
    "review": "Hay movimientos posteriores a la medición por revisar.",
    # From here on, those of recovery.py.
    "accounts": "Las cuentas no son las medidas, o no están como entonces.",
    "holders": "Hay datos de otro usuario mezclados con los de estas cuentas.",
    "state": "El extracto está aplicado solo en parte.",
    "linked": "Un movimiento oculto ya está en un pago recurrente o en un traspaso.",
    "checks": "El resultado no supera una comprobación.",
    "code": "La lista ya no es la que se aprobó. Repite la vista previa.",
    "choice": "Algún número no es de la lista, se repite o no se puede añadir.",
    "busy": "Wallo está ocupado con otra operación. Espera un minuto.",
}
STATES = {
    "absent": "El extracto no está aplicado.",
    "applied": "El extracto está aplicado.",
    "undone": "El extracto está deshecho.",
    "decided": "La decisión está guardada.",
    "unchanged": "Ya estaba así. No se ha cambiado nada.",
    "running": "Hay una operación en curso. Espera un minuto y vuelve a consultarlo.",
}


NUMBERS = "[0-9]{1,4}(?:,[0-9]{1,4})*"
# What can be seen in the command line: nothing of it says anything of the bank.
OPTIONS = {"--codigo": "[0-9a-f]{64}", "--revisados": "[0-9]{1,4}",
           "--altas": NUMBERS, "--copias": NUMBERS}
ACTIONS = {"preview": {"--revisados"}, "apply": {"--codigo", "--revisados"},
           "undo": set(), "status": set(), "doubts": set(),
           "decide": {"--codigo", "--altas", "--copias"}}
WRITERS = ("apply", "undo", "decide")


class Interrupted(BaseException):
    """Unlike InterruptedError, this isn't retried by pipe polling."""


class NotStarted(Exception):
    """The command could not even be launched, so it has not done anything."""


SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM)


def ignore_signals():
    for sig in SIGNALS:
        signal.signal(sig, signal.SIG_IGN)


def interrupt(*_):
    # Only the first one interrupts. A second one must not cut the cleanup short.
    ignore_signals()
    raise Interrupted


def run(command, data=None, **kwargs):
    try:
        # If the program cannot be executed, this already fails here.
        started = subprocess.Popen(command, start_new_session=True, **kwargs)
    except OSError:
        raise NotStarted from None
    with started as process:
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


# The only place, apart from the html, that ever holds what the bank sent.
WORKSPACE = Path(f"/dev/shm/wallo-xls-{secrets.token_hex(8)}")


def clean():
    """Delete the workspace, also the folders that were left without permissions."""
    def unlock(folder):
        with suppress(OSError):
            if not os.path.islink(folder):
                os.chmod(folder, 0o700)

    unlock(WORKSPACE)
    # Each folder is unlocked before entering it. Links are not followed.
    for folder, names, _ in os.walk(WORKSPACE):
        for name in names:
            unlock(os.path.join(folder, name))
    shutil.rmtree(WORKSPACE, ignore_errors=True)


def convert(source, digest):
    root = WORKSPACE
    try:
        root.mkdir(mode=0o700)
        xls = root / "statement.xls"
        xls.write_bytes(source.read_bytes())
        if hashlib.sha256(xls.read_bytes()).hexdigest() != digest:
            raise ValueError
        run(["unshare", "-rn", "soffice", "-env:UserInstallation=" + (root / "profile").as_uri(),
             "--headless", "--convert-to", "fods", "--outdir", str(root), str(xls)],
            env={"PATH": os.environ["PATH"], "HOME": str(root), "TMPDIR": str(root)},
            cwd=root, stdout=subprocess.DEVNULL)
        data = extract(root / "statement.fods")
    finally:
        # A signal can interrupt the first pass, but then the second one ignores them.
        try:
            clean()
        finally:
            clean()
    if os.path.lexists(root):
        raise ValueError  # Said at the end, as after any other failure
    return data


def same_file(a, b):
    try:
        return os.path.samestat(os.lstat(a), os.lstat(b))
    except FileNotFoundError:
        return False


def withdraw(private, destination):
    """Take the reservation back. False if somebody else has the name by now."""
    reserved, moved = private / "reserved", private / "moved"
    if not same_file(reserved, destination):
        return False
    os.rename(destination, moved)
    ours = same_file(reserved, moved)
    if not ours:
        # Replaced since the check. Return it without overwriting a third one: if
        # that is not possible, it stays in the private folder, which is then kept.
        os.link(moved, destination, follow_symlinks=False)
    os.unlink(moved)
    return ours


@contextmanager
def reserve(destination):
    """Take the name before anything is saved. Never follow or overwrite another.

    The reservation stays empty: somebody can have moved, linked or opened it
    meanwhile. The html is written in the private folder, next to it.
    """
    private = Path(tempfile.mkdtemp(prefix=".wallo-", dir=destination.parent))
    reserved = private / "reserved"
    try:
        os.close(os.open(reserved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        os.link(reserved, destination)
        yield private
    finally:
        with suppress(OSError):
            withdraw(private, destination)
        for name in ("report", "reserved"):
            with suppress(OSError):
                os.unlink(private / name)
        with suppress(OSError):
            os.rmdir(private)


def publish(html, private, destination):
    """Put the whole html in place of the reservation, or nothing anywhere."""
    report = private / "report"
    try:
        with open(os.open(report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            file.write(html)
        if not withdraw(private, destination):
            return False
        os.link(report, destination)
        return True
    except OSError:
        return False


def check(report):
    counts = report["counts"]
    code = report.get("code")
    stopped = report.get("stopped")
    allowed = {"originals", "booked", "pending", "created", "hidden", "later", "review", "shops",
               "doubts", "copies"}
    if not all(k in allowed and type(n) is int and n >= 0
               for k, n in counts.items()):
        raise ValueError
    if code is not None and not re.fullmatch("[0-9a-f]{64}", code):
        raise ValueError
    state = report.get("state")
    if stopped is not None and (stopped not in STOPPED or code is not None):
        raise ValueError
    if state is not None and (state not in STATES or stopped is not None):
        raise ValueError
    return report["html"].encode("utf-8"), counts, code, stopped, state


def are_right(action, options):
    """Each one at most once, and only those of the action: the last would win."""
    given = [option.partition("=") for option in options]
    names = [name for name, *_ in given]
    return (len(set(names)) == len(names) and set(names) <= ACTIONS[action]
            and all(re.fullmatch(OPTIONS[name], data) for name, _, data in given))


may_have_saved = False
# Asking changes nothing, but what was asked about may have: never say that it did not.
NOTHING = "" if sys.argv[5:6] == ["status"] else " No se ha guardado nada."


def main():
    global may_have_saved
    container, source, measured, output, action, *options = sys.argv[1:]
    destination = Path(output)
    digest, *measured = Path(measured).read_text(encoding="utf-8").splitlines()
    if (action not in ACTIONS
            or not re.fullmatch("[0-9a-f]{64}", digest)
            or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", container)
            or any("--sha256".startswith(arg.split("=")[0]) for arg in measured)
            # Nothing else: whatever is here can be seen by every user of the server.
            or not are_right(action, options)
            or os.path.lexists(destination)):
        raise ValueError
    header = json.dumps([f"--sha256={digest}", *measured, *options]).encode() + b"\n"
    data = header + convert(Path(source), digest)
    with reserve(destination) as private:
        # Killing docker exec does not stop what already runs in the container.
        # Before launching it: a signal can arrive as soon as it runs.
        may_have_saved = action in WRITERS
        try:
            response = run(["docker", "exec", "-i", container, "python", "-m",
                            "app.banking.recovery", action],
                           data=data, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        except NotStarted:
            may_have_saved = False
            raise
        # The answer is here: publish it whole.
        ignore_signals()
        html, counts, code, stopped, state = check(json.loads(response))
        if stopped:
            may_have_saved = False
        published = publish(html, private, destination)
    for key, n in counts.items():
        print(key, n)
    if state:
        print(STATES[state])
    if stopped:
        print(STOPPED[stopped] + NOTHING,
              "El detalle está en el HTML." if published else "No se pudo crear el HTML.")
        return 3 if published else 1
    if not published:
        # Without the list nobody can approve a code.
        if may_have_saved:
            print("La operación ha terminado, pero no se pudo crear el HTML. No la repitas.")
            return 5
        print("No se pudo crear el HTML." + NOTHING)
        return 1
    if code:
        print("Código", code)
    return 0


for sig in SIGNALS:
    signal.signal(sig, interrupt)
try:
    status = main()
    sys.stdout.flush()
    sys.exit(status)
except (Interrupted, Exception) as error:
    ignore_signals()
    if os.path.lexists(WORKSPACE):
        print("No se pudo borrar la copia temporal del extracto. "
              "Bórrala a mano: es la carpeta wallo-xls-* de /dev/shm.", flush=True)
    if may_have_saved:
        print("No se sabe si se ha guardado. Compruébalo antes de repetir.", flush=True)
        sys.exit(4)
    if isinstance(error, Interrupted):
        print("Interrumpido." + NOTHING, flush=True)
        sys.exit(130)
    print("No se pudo " + ("procesar el extracto." if NOTHING else "consultar el estado.")
          + NOTHING + " Se omite el detalle por privacidad.", flush=True)
    sys.exit(1)
PY
