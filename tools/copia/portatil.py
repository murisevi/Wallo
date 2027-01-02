"""Copia diaria sin accesos. Desde la raíz: python3 -m tools.copia.portatil -h."""

import argparse
import csv
import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from Backend.app.core.csv_utils import sanitize_csv_cell
from tools.copia.servidor.entregar import NAME, published

# Únicos tipos que pasan sin revisar. Una columna de cualquier otro, conocido o
# no, tiene que figurar en columnas.json.
HARMLESS_TYPES = {
    "boolean",
    "date",
    "numeric",
    "double precision",
    "timestamp with time zone",
    "timestamp without time zone",
}
REVIEWED_COLUMNS = json.loads(Path(__file__).with_name("columnas.json").read_bytes())

SSD = Path("/mnt/data")
ROOT = Path(__file__).resolve().parents[2]
IMAGE = "postgres:16-alpine"
CRITICAL = {"users", "bank_accounts", "transactions"}
EMPTY = {
    "user_sessions",
    "email_change_requests",
    "bank_oauth_states",
    "bank_session_closures",
}
# De un movimiento en estado final Wallo solo cambia esto: la categoría, lo que
# decide el usuario y lo que se calcula. Cualquier otra columna se vigila, también
# las que se añadan después.
EDITABLE = {
    "category",
    "category_id",
    "categorization_method",
    "confidence_score",
    "is_manually_corrected",
    "suggested_category_id",
    "suggested_confidence_score",
    "suggested_categorization_method",
    "merchant_key",
    "updated_at",
}
FINAL = {"BOOK", "RJCT", "CNCL"}
# Hash bcrypt generado una vez con 256 bits al azar, descartados.
DISABLED = "$2b$12$WYHjmULtme1uEpBisW62WuxoZ5hD7J7IQyhVGLInEF440/Id6pjLe"
MESSAGE = "Copia restaurada. Actualiza el token de Interactive Brokers."
CLEAN = f"""
BEGIN;
DELETE FROM bank_oauth_states;
DELETE FROM bank_session_closures;
DELETE FROM email_change_requests;
DELETE FROM user_sessions;
UPDATE users SET hashed_password='{DISABLED}';
UPDATE app_bootstrap_state SET bootstrap_token_hash=NULL, bootstrap_token_expires_at=NULL;
UPDATE broker_connections SET token_encrypted='', status='error', sync_status='idle',
    sync_claim_id=NULL, sync_started_at=NULL, last_error_code=NULL,
    last_error_message='{MESSAGE}';
UPDATE bank_connections SET session_id=NULL, authorization_id=NULL,
    status=CASE status WHEN 'active' THEN 'expired' WHEN 'pending' THEN 'disconnected'
                       ELSE status END;
COMMIT;
"""
# Metadatos de caducidad e identificación que no permiten iniciar sesión.
REVIEWED = {
    "users.hashed_password",
    "bank_accounts.identification_hash",
    "bank_connections.session_valid_until",
    "bank_connections.session_id",
    "bank_connections.authorization_id",
    "broker_connections.token_encrypted",
    "broker_connections.token_expires_at",
    "app_bootstrap_state.bootstrap_token_hash",
    "app_bootstrap_state.bootstrap_token_expires_at",
    "user_sessions.jti",
    "email_change_requests.token_hash",
    "bank_oauth_states.state_hash",
    "bank_oauth_states.session_jti",
    "bank_session_closures.session_id_ref",
}
SENSITIVE = re.compile(
    r"password|passwd|secret|token|credential|session|authorization|jti|hash|encrypted|"
    r"api_?key|private_?key|access_?key|oauth|auth_?code|cookie|passphrase|otp_?seed",
    re.IGNORECASE,
)
VIEW = """
CREATE VIEW movimientos AS
SELECT t.date AS fecha, b.bank_name AS banco, coalesce(a.name,a.iban,a.external_uid) AS cuenta,
       t.description AS concepto,
       CASE WHEN t.credit_debit_indicator='DBIT' THEN t.creditor_name
            ELSE t.debtor_name END AS contraparte,
       t.amount AS importe, t.currency AS moneda, coalesce(c.name,t.category) AS categoria,
       t.status AS estado, b.status <> 'disconnected' AS visible_en_wallo
FROM transactions t JOIN bank_accounts a ON a.id=t.account_id
JOIN bank_connections b ON b.id=a.connection_id LEFT JOIN categories c ON c.id=t.category_id
"""
README = """Wallo · copia sin cifrar. Guárdala en privado y fuera de la nube.
Contiene nombres, correos, IBAN, identificadores bancarios y del bróker, cartera,
saldos y movimientos, incluidos los ocultos y posibles duplicados. No sumes monedas
distintas. visible_en_wallo vale 0 para conexiones desconectadas tras restaurar.
movimientos.csv se abre en Excel (UTF-8, separador ; y coma decimal).
wallo.sqlite contiene las tablas y la vista movimientos. Los decimales exactos
son texto. Las categorías usan el nombre guardado, que puede diferir del rótulo.
manifiesto.json contiene el commit, la migración, recuentos, sumas y SHA-256.
Para verificar en el repositorio usa python3 -m tools.copia.portatil comprobar ARCHIVO
con Docker y PostgreSQL 16 Alpine disponible. Usa únicamente copias de confianza.
Si migracion_conocida no es true, ese commit no sirve para restaurar Wallo: hace
falta uno que contenga la migración indicada.
Para recuperar, consigue el código del commit indicado, prepara .env, la clave
.pem y TLS por separado y arranca db en un proyecto nuevo y vacío. Extrae
restaurar.dump y usa PostgreSQL 16 contra esa base vacía, nunca sobre la original:
pg_restore --exit-on-error --no-owner --no-privileges -d BASE restaurar.dump
Prepara roles y migraciones de Wallo. No se conservan sesiones, contraseñas ni
tokens de acceso. Antes de arrancar la app hay que asignar una contraseña nueva
(la herramienta de recuperación de acceso queda pendiente). Después de arrancar,
renueva los bancos y actualiza el token del bróker.
"""
UNKNOWN_MIGRATION = (
    "la migración de la base no figura en la versión del código. Esta copia guarda "
    "los datos, pero ese código no sirve para restaurar Wallo"
)
FILES = {"LEEME.txt", "restaurar.dump", "wallo.sqlite", "movimientos.csv"}


class Invalid(Exception):
    pass


def run(*args, data=b"", timeout=120):
    # Nunca enviar al diario errores de PostgreSQL que puedan contener filas.
    result = subprocess.run(
        args, check=False, input=data, capture_output=True, timeout=timeout
    )
    if result.returncode:
        raise Invalid(f"Falló {args[0]} {args[1]} (salida {result.returncode})")
    return result.stdout


@contextmanager
def temporary_pg():
    name = "wcpr-pg-" + secrets.token_hex(8)
    # Sin volumen anónimo persistente, sin logs del servidor ni red exterior.
    # El límite de vida cubre incluso SIGKILL del proceso de Python.
    container = (
        run(
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "-d",
            "--name",
            name,
            "--network=none",
            "--read-only",
            "--log-driver=none",
            "--tmpfs",
            "/var/lib/postgresql/data:size=512m",
            "--tmpfs",
            "/var/run/postgresql",
            "--tmpfs",
            "/tmp",
            "--memory=768m",
            "--memory-swap=768m",
            "--cpus=1",
            "--cpu-shares=128",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            IMAGE,
            "timeout",
            "600",
            "docker-entrypoint.sh",
            "postgres",
            "-c",
            "jit=off",
        )
        .decode()
        .strip()
    )
    try:
        # El servidor de inicialización no escucha en TCP.
        for _ in range(80):
            if (
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        container,
                        "pg_isready",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        "postgres",
                    ],
                    check=False,
                    capture_output=True,
                    timeout=10,
                ).returncode
                == 0
            ):
                yield container
                return
            time.sleep(0.25)
        raise Invalid("No arrancó PostgreSQL temporal")
    finally:
        run("docker", "rm", "-f", container)


def dump(container, user, db, snapshot=None):
    return run(
        "docker",
        "exec",
        "-e",
        "PGOPTIONS=-c default_transaction_read_only=on",
        container,
        "pg_dump",
        "-w",
        "-Fc",
        "-Z0",
        "--no-owner",
        "--no-privileges",
        "--lock-wait-timeout=10s",
        *([f"--snapshot={snapshot}"] if snapshot else []),
        "-U",
        user,
        "-d",
        db,
    )


def sql(pg, db, statement, snapshot=None):
    if snapshot:
        statement = (
            f"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; "
            f"SET TRANSACTION SNAPSHOT '{snapshot}'; SET LOCAL lock_timeout='10s'; "
            + statement
            + "\nCOMMIT;"
        )

    return run(
        "docker",
        "exec",
        "-i",
        pg,
        "psql",
        "-XqAtw",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "wallo" if snapshot else "postgres",
        "-d",
        db,
        data=statement.encode(),
    )


def restore(pg, db, content):
    sql(pg, "postgres", f"CREATE DATABASE {db} TEMPLATE template0;")
    run(
        "docker",
        "exec",
        "-i",
        pg,
        "pg_restore",
        "-U",
        "postgres",
        "-d",
        db,
        "--exit-on-error",
        "--no-owner",
        "--no-privileges",
        data=content,
    )


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def schema(pg, db, snapshot=None):
    columns = {}
    rows = sql(
        pg,
        db,
        """
        SELECT json_build_array(c.table_schema,c.table_name,c.column_name,c.data_type)
        FROM information_schema.columns c JOIN information_schema.tables t
          USING (table_schema,table_name)
        WHERE t.table_type='BASE TABLE' AND c.table_schema NOT IN ('pg_catalog','information_schema')
        ORDER BY c.table_name,c.ordinal_position;
    """,
        snapshot,
    )
    for line in rows.splitlines():
        namespace, table, column, kind = json.loads(line)
        if namespace != "public":
            raise Invalid("Revisar el nuevo esquema antes de exportar")
        if (
            kind not in HARMLESS_TYPES
            and REVIEWED_COLUMNS.get(table, {}).get(column) != kind
        ) or (SENSITIVE.search(column) and f"{table}.{column}" not in REVIEWED):
            raise Invalid(f"Revisar posible secreto en {table}.{column}")
        columns.setdefault(table, {})[column] = kind
    return columns


def summary(pg, db, columns, snapshot=None):
    counts = "\n".join(f"SELECT count(*) FROM public.{quote(t)};" for t in columns)
    rows = sql(
        pg,
        db,
        counts
        + """
        SELECT version_num FROM alembic_version;
        SELECT json_build_array(account_id,currency,sum(amount)::text)
          FROM transactions GROUP BY account_id,currency ORDER BY account_id,currency;
    """,
        snapshot,
    ).splitlines()
    return {
        "filas": dict(zip(columns, map(int, rows[: len(columns)]), strict=True)),
        "migracion": rows[len(columns)].decode(),
        "sumas": [json.loads(row) for row in rows[len(columns) + 1 :]],
    }


def check_clean(pg, db, counts):
    dirty = sql(
        pg,
        db,
        f"""
        SELECT 1 FROM users WHERE hashed_password IS DISTINCT FROM '{DISABLED}'
        UNION ALL SELECT 1 FROM app_bootstrap_state WHERE bootstrap_token_hash IS NOT NULL
            OR bootstrap_token_expires_at IS NOT NULL
        UNION ALL SELECT 1 FROM bank_connections WHERE session_id IS NOT NULL
            OR authorization_id IS NOT NULL OR status NOT IN ('disconnected','expired')
        UNION ALL SELECT 1 FROM broker_connections WHERE token_encrypted IS DISTINCT FROM ''
            OR sync_claim_id IS NOT NULL OR sync_started_at IS NOT NULL
            OR status <> 'error' OR sync_status <> 'idle'
            OR last_error_message IS DISTINCT FROM '{MESSAGE}' LIMIT 1;
    """,
    )
    if dirty or any(counts[t] for t in EMPTY):
        raise Invalid("Quedan accesos en la copia")


def review_keys(known, pairs):
    # Wallo solo guarda en JSON listas de textos y filas de sus propias tablas.
    if any(key not in known or SENSITIVE.search(key) for key, _ in pairs):
        raise Invalid("Revisar posible secreto en JSON")


def export_sqlite(pg, path, columns, counts):
    # JSON por fila mantiene NULL, saltos y comillas. PostgreSQL convierte a
    # texto decimales, JSON, UUID, fechas, arrays y tipos desconocidos sin redondear.
    types = {
        "smallint": "INTEGER",
        "integer": "INTEGER",
        "bigint": "INTEGER",
        "boolean": "INTEGER",
        "real": "REAL",
        "double precision": "REAL",
    }
    queries = []
    with closing(sqlite3.connect(path)) as db:
        for i, (table, fields) in enumerate(columns.items()):
            defs = ", ".join(
                f"{quote(k)} {types.get(v, 'TEXT')}" for k, v in fields.items()
            )
            db.execute(f"CREATE TABLE {quote(table)} ({defs})")
            values = ", ".join(
                quote(k) + ("" if v in types else "::text") for k, v in fields.items()
            )
            queries.append(
                f"SELECT json_build_array({i}, {values}) FROM public.{quote(table)};"
            )
        inserts = [
            f"INSERT INTO {quote(t)} VALUES ({','.join('?' for _ in fields)})"
            for t, fields in columns.items()
        ]
        json_fields = [
            [j for j, kind in enumerate(fields.values()) if kind in {"json", "jsonb"}]
            for fields in columns.values()
        ]
        review = partial(
            review_keys, {k for fields in columns.values() for k in fields}
        )
        for line in sql(pg, "limpia", "\n".join(queries)).splitlines():
            i, *values = json.loads(line)
            for j in json_fields[i]:
                if values[j] is not None:
                    json.loads(values[j], object_pairs_hook=review)
            db.execute(inserts[i], values)
        db.execute(VIEW)
        db.commit()
        check_sqlite(db, counts)
        return movements(db)


def check_sqlite(db, counts):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise Invalid("SQLite dañado")
    for table, count in {**counts, "movimientos": counts["transactions"]}.items():
        if db.execute(f"SELECT count(*) FROM {quote(table)}").fetchone()[0] != count:
            raise Invalid("Faltan filas en SQLite")


def movements(db):
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    cursor = db.execute("SELECT * FROM movimientos ORDER BY fecha, banco, cuenta")
    writer.writerow([c[0] for c in cursor.description])
    for row in cursor:
        if not re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", row[5]):
            raise Invalid("Importe no decimal")
        writer.writerow(
            [
                value.replace(".", ",") if i == 5 else sanitize_csv_cell(value)
                for i, value in enumerate(row)
            ]
        )
    return output.getvalue().encode("utf-8-sig")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_copy(source):
    # -f - mantiene abierta la transacción hasta cerrar stdin. Tanto las
    # consultas independientes como pg_dump importan exactamente la misma foto.
    with subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            source,
            "timeout",
            "180",
            "psql",
            "-XqAtw",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "wallo",
            "-d",
            "wallo",
            "-c",
            "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();",
            "-f",
            "-",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as session:
        snapshot = session.stdout.readline().decode().strip()
        if not re.fullmatch(r"[0-9A-F]+-[0-9A-F]+-[0-9]+", snapshot):
            raise Invalid("No se pudo abrir la instantánea del origen")
        columns = schema(source, "wallo", snapshot)
        expected = summary(source, "wallo", columns, snapshot)
        for table in CRITICAL:
            if not expected["filas"].get(table):
                raise Invalid(f"Origen vacío en {table}")
        data = dump(source, "wallo", "wallo", snapshot)
        session.communicate(timeout=10)
        if session.returncode:
            raise Invalid("Falló la lectura del origen")
    return expected, data


def version(migration):
    """El commit de este código y si conoce la migración de la base."""
    marker = ROOT / ".wallo-commit"
    commit = (
        marker.read_text().strip()
        if marker.is_file()
        else run("git", "-C", ROOT, "rev-parse", "HEAD").decode().strip()
    )
    known = any(
        path.name.startswith(migration + "_")
        for path in (ROOT / "Backend/alembic/versions").glob("*.py")
    )
    if not known:
        print(f"Aviso: {UNKNOWN_MIGRATION}", file=sys.stderr)
    return commit, known


def prepare(pg, source, work, now, old, accept):
    expected, data = source_copy(source)
    restore(pg, "limpia", data)
    columns = schema(pg, "limpia")
    if summary(pg, "limpia", columns) != expected:
        raise Invalid("El volcado no coincide con la consulta al origen")
    expected["filas"].update(dict.fromkeys(EMPTY, 0))
    sql(pg, "limpia", CLEAN)
    check_clean(pg, "limpia", summary(pg, "limpia", columns)["filas"])
    path = work / "wallo.sqlite"
    csv_data = export_sqlite(pg, path, columns, expected["filas"])
    files = {
        "LEEME.txt": README.encode(),
        "restaurar.dump": dump(pg, "postgres", "limpia"),
        "wallo.sqlite": path.read_bytes(),
        "movimientos.csv": csv_data,
    }
    changed = changed_history(old, work)
    # Sigue avisando si se acepta, pero entonces esta pasa a ser la buena.
    references = [] if accept else changed
    commit, known = version(expected["migracion"])
    manifest = dict(
        expected,
        fecha=now.isoformat(),
        commit=commit,
        migracion_conocida=known,
        historial_cambiado=bool(references),
        referencias=references,
        sha256={k: digest(v) for k, v in files.items()},
    )
    with zipfile.ZipFile(work / "copia", "x", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("manifiesto.json", json.dumps(manifest, indent=2))
    return manifest


def sqlite_totals(db):
    totals = {}
    for account, currency, amount in db.execute(
        "SELECT account_id,currency,amount FROM transactions"
    ):
        key = (account, currency)
        totals[key] = totals.get(key, 0) + Decimal(amount)
    return totals


def totals(manifest):
    return {
        (account, currency): Decimal(amount)
        for account, currency, amount in manifest["sumas"]
    }


def read_movements(path):
    """Los datos vigilados de cada movimiento, por identificador."""
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.row_factory = sqlite3.Row
        return {
            row["id"]: {k: v for k, v in dict(row).items() if k not in EDITABLE}
            for row in db.execute("SELECT * FROM transactions")
        }


def changed_history(old, work):
    """Nombres de las copias con las que hay que seguir comparando, o ninguna.

    Un dato de un movimiento en estado final vale lo que decía la primera copia que
    lo tenía, y desde entonces ni falta ni cambia. Si estaba vacío se puede completar.

    Sin aviso abierto basta con la copia anterior, que ya cumplía todo lo de antes.
    Si algo no coincide, esa copia pasa a ser referencia. Mientras dure el aviso se
    compara con las referencias, de la más antigua a la más nueva, y con la anterior,
    que solo cuenta para lo que ninguna referencia tenía. Así se ve también lo que se
    dañe entretanto, y el aviso se cierra solo cuando todo vuelve a estar bien.
    """
    if not old:
        return []
    copies = {path.name: path for path, *_ in old}
    references = old[0][2].get("referencias", [])
    current = read_movements(work / "wallo.sqlite")
    known, damaged = set(), set()
    for name in [*references, old[0][0].name]:
        if name not in copies:
            print(f"Aviso: falta {name}, con la que comparar", file=sys.stderr)
            damaged.add(name)
            continue
        path = work / "anterior.sqlite"
        with zipfile.ZipFile(copies[name]) as archive:
            path.write_bytes(archive.read("wallo.sqlite"))
        changed = set()
        for key, movement in read_movements(path).items():
            # Como la aplicación, que guarda estados antiguos escritos de otra forma.
            if movement["status"].strip().upper() not in FINAL:
                continue
            for column, value in movement.items():
                if value is None or not str(value).strip() or (key, column) in known:
                    continue
                known.add((key, column))
                if current.get(key, {}).get(column) != value:
                    changed.add(key)
        if changed:
            damaged.add(name)
            print(
                f"Aviso: {len(changed)} movimientos ya cerrados faltan o no son como "
                f"en {name}",
                file=sys.stderr,
            )
    if not damaged:
        return []
    return references + sorted(damaged - set(references))


def verify(pg, archive, work):
    with zipfile.ZipFile(archive) as z:
        if sorted(z.namelist()) != sorted(FILES | {"manifiesto.json"}):
            raise Invalid("Contenido del ZIP incorrecto")
        manifest = json.loads(z.read("manifiesto.json"))
        files = {k: z.read(k) for k in FILES}
    if manifest["sha256"] != {k: digest(v) for k, v in files.items()}:
        raise Invalid("Huella incorrecta")
    restore(pg, "prueba", files["restaurar.dump"])
    actual = summary(pg, "prueba", schema(pg, "prueba"))
    check_clean(pg, "prueba", actual["filas"])
    if any(manifest[k] != v for k, v in actual.items()):
        raise Invalid("La restauración no coincide con el manifiesto")
    path = work / "prueba.sqlite"
    path.write_bytes(files["wallo.sqlite"])
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        check_sqlite(db, actual["filas"])
        if sqlite_totals(db) != totals(actual):
            raise Invalid("Las sumas de SQLite no coinciden con el volcado")
        if movements(db) != files["movimientos.csv"]:
            raise Invalid("El CSV no coincide con SQLite")
    return manifest


def check_decrease(previous, current, accept):
    for table, old in previous.items():
        new = current.get(table, 0)
        if new < old:
            print(f"Bajada en {table}: {old} -> {new}", file=sys.stderr)
            if table in CRITICAL and not accept:
                raise Invalid("Revisa la bajada antes de usar --aceptar-menos")


@contextmanager
def locked(directory, wait=0):
    fd = os.open(directory, os.O_DIRECTORY)
    limit = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= limit:
                    raise
                time.sleep(0.5)
        yield fd
    finally:
        os.close(fd)


def require_ssd(path):
    if path.resolve().is_relative_to(SSD) and not os.path.ismount(SSD):
        raise Invalid(f"Falló la copia: el SSD no está montado en {SSD}")


def create(source, directory, accept=False):
    require_ssd(directory)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", source):
        raise Invalid("Contenedor incorrecto")
    with locked(directory) as lock:
        for abandoned in directory.iterdir():
            if (
                re.fullmatch(r"\.(?:wallo|primera)-[a-z0-9_]{8}", abandoned.name)
                and abandoned.is_dir()
                and not abandoned.is_symlink()
            ):
                shutil.rmtree(abandoned)
        now = datetime.now(timezone.utc)
        path = directory / now.strftime("wallo-%Y%m%d-%H%M%S.zip")
        old = list(published(directory, warn=True))
        if not old and any(re.fullmatch(NAME, p.name) for p in directory.iterdir()):
            print(
                "Aviso: ninguna copia anterior es válida. No se puede comprobar si "
                "han bajado o cambiado los movimientos",
                file=sys.stderr,
            )
        with TemporaryDirectory(dir=directory, prefix=".wallo-") as tmp:
            work = Path(tmp)
            archive = work / "copia"
            with temporary_pg() as pg:
                expected = prepare(pg, source, work, now, old, accept)
                if verify(pg, archive, work) != expected:
                    raise Invalid("Cambió el manifiesto")
            if old:
                previous = old[0][2]["filas"]
                check_decrease(previous, expected["filas"], accept)
            # Enlace exclusivo después de fsync. Ni un corte ni una colisión
            # permiten que el lector vea medio archivo o que se pise una copia.
            archive.chmod(0o640)
            with archive.open("rb") as stream:
                os.fsync(stream.fileno())
            os.link(archive, path)
            os.fsync(lock)
            for expired in old[6:]:
                if expired[0].name not in expected["referencias"]:
                    expired[0].unlink()
        return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    create_cmd = sub.add_parser("crear")
    create_cmd.add_argument("--contenedor", required=True)
    create_cmd.add_argument("--destino", type=Path, required=True)
    create_cmd.add_argument(
        "--aceptar-menos",
        action="store_true",
        help="dar por buenos, tras revisarlos, una bajada o un cambio del historial",
    )
    sub.add_parser("comprobar").add_argument("archivo", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "crear":
        print(create(args.contenedor, args.destino, args.aceptar_menos).name)
    else:
        with TemporaryDirectory() as tmp, temporary_pg() as pg:
            result = verify(pg, args.archivo, Path(tmp))
            print("Los datos se restauran y coinciden.", result["filas"])
            if not result.get("migracion_conocida"):
                raise Invalid(f"No verificada para restaurar: {UNKNOWN_MIGRATION}")
            print("Restauración comprobada.")


if __name__ == "__main__":
    try:
        main()
    except Invalid as exc:
        sys.exit(str(exc))
    except Exception as exc:  # noqa: BLE001 - no registrar filas en el diario
        sys.exit(
            f"Falló la copia ({type(exc).__name__}, errno={getattr(exc, 'errno', None)})"
        )
