#!/usr/bin/env python3
"""T2.5 — Herramienta de copia cifrada en origen y restauracion verificada (H-06, H-13).

- Cifra con AES-256-GCM y una clave derivada con Scrypt (formato `WLO1`). El volcado no
  toca el disco sin cifrar: pasa por la memoria de `pg_dump` a la copia, y de la copia a
  `psql`. Una clave incorrecta o un solo byte alterado hacen fallar la restauracion.
- Nunca sobrescribe una clave ni una copia. Cada archivo aparece completo o no aparece.
- Las URL de las bases solo se leen del entorno. No pasan por argumentos, ni de esta
  herramienta ni de `pg_dump` o `psql`, y no se muestran:

    BACKUP_DB_URL   base que se copia
    RESTORE_DB_URL  base vacia en la que `restore --apply` restaura

Uso:

    python -m tools.copia.copia keygen  --key RUTA
    python -m tools.copia.copia backup  --output RUTA --key RUTA
    python -m tools.copia.copia restore --backup RUTA --key RUTA [--apply]

Sin `--apply`, `restore` solo comprueba la copia. La copia entera debe caber en memoria y,
comprimida, ocupar menos de 2 GiB.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import parse_qsl, unquote, urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"WLO1"
SALT_LEN = 16
NONCE_LEN = 12
KEY_LEN = 32
MAX_PLAINTEXT_BYTES = 2**31 - 1  # Limite de AESGCM en `cryptography`.

BACKUP_URL_VARIABLE = "BACKUP_DB_URL"
RESTORE_URL_VARIABLE = "RESTORE_DB_URL"

RETENTION_DAYS = {
    "db_snapshot": 30,
    "monthly_archive": 180,
    "recovery_metadata": 90,
}

SQL_MEMBER = "database.sql"
MANIFEST_MEMBER = "manifest.json"
EXTRA_PREFIX = "extra/"


class BackupError(Exception):
    """Su mensaje es fijo: no incluye rutas, URL ni la salida de otros programas."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


# ── Archivos ──


def _write_new_file(path: Path, data: bytes, *, exists_code: str) -> None:
    """Crea `path` con todo su contenido, o no lo crea. Nunca sustituye otro archivo."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        # os.write puede escribir solo una parte. Este objeto insiste hasta el final.
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        exists = not _publish(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    if exists:
        raise BackupError(exists_code, "El archivo ya existe y no se sobrescribe.")
    _sync_directory(path.parent)


def _publish(temporary: Path, path: Path) -> bool:
    """Da su nombre definitivo al archivo completo. False si el nombre esta ocupado."""
    try:
        os.link(temporary, path)
        return True
    except FileExistsError:
        return False
    except OSError as exc:
        # Algunos discos externos no admiten enlaces.
        unsupported = {errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK, errno.EINVAL}
        if exc.errno not in unsupported:
            raise
    try:
        # Reserva el nombre. Despues solo se sustituye esta reserva vacia.
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return False
    try:
        os.replace(temporary, path)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return True


def _sync_directory(directory: Path) -> None:
    if os.name != "posix":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as exc:
        # Hay sistemas de archivos que no permiten sincronizar un directorio.
        if exc.errno not in {errno.EINVAL, errno.EOPNOTSUPP}:
            raise
    finally:
        os.close(fd)


# ── Clave y cifrado ──


def generate_recovery_key(key_path: Path) -> bytes:
    key = secrets.token_bytes(KEY_LEN)
    _write_new_file(key_path, (key.hex() + "\n").encode("ascii"), exists_code="key_exists")
    return key


def load_recovery_key(key_path: Path) -> bytes:
    if not key_path.exists():
        raise BackupError("key_missing", "Clave de recuperacion no encontrada.")
    key: bytes | None
    try:
        key = bytes.fromhex(key_path.read_text(encoding="ascii").strip())
    except ValueError:
        key = None
    if key is None:
        raise BackupError("key_invalid", "Formato invalido de clave de recuperacion.")
    if len(key) < KEY_LEN:
        raise BackupError("key_weak", "Clave de recuperacion insuficiente.")
    return key


def _derive_aead_key(master_key: bytes, salt: bytes) -> bytes:
    kdf = Scrypt(salt=salt, length=KEY_LEN, n=2**14, r=8, p=1)
    return kdf.derive(master_key)


def encrypt_bytes_aead(plaintext: bytes, master_key: bytes, aad: bytes = b"wallo-backup-v1") -> bytes:
    if len(plaintext) > MAX_PLAINTEXT_BYTES:
        raise BackupError("backup_too_large", "La copia supera el maximo de 2 GiB.")
    salt = secrets.token_bytes(SALT_LEN)
    nonce = secrets.token_bytes(NONCE_LEN)
    key = _derive_aead_key(master_key, salt)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    return MAGIC + salt + nonce + ciphertext


def decrypt_bytes_aead(blob: bytes, master_key: bytes, aad: bytes = b"wallo-backup-v1") -> bytes:
    header_len = len(MAGIC) + SALT_LEN + NONCE_LEN
    if len(blob) <= header_len or blob[: len(MAGIC)] != MAGIC:
        raise BackupError("invalid_format", "Cabecera de copia cifrada invalida.")
    salt = blob[len(MAGIC) : len(MAGIC) + SALT_LEN]
    nonce = blob[len(MAGIC) + SALT_LEN : header_len]
    ciphertext = blob[header_len:]
    key = _derive_aead_key(master_key, salt)
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise BackupError(
            "decryption_or_integrity_failed",
            "Clave incorrecta o copia alterada: autenticacion AEAD fallida.",
        ) from exc


# ── PostgreSQL ──

_URL_SCHEMES = {
    "postgres",
    "postgresql",
    "postgresql+asyncpg",
    "postgresql+psycopg",
    "postgresql+psycopg2",
}
_SSL_MODES = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
_URL_OPTIONS = {
    "ssl": "PGSSLMODE",
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "sslcert": "PGSSLCERT",
    "sslkey": "PGSSLKEY",
}
# Lo unico que `pg_dump` y `psql` necesitan del entorno. No heredan las URL.
_INHERITED_VARIABLES = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")


@dataclass(frozen=True)
class PgConnection:
    # Sin repr: una traza no debe mostrar la contraseña.
    variables: dict[str, str] = field(repr=False)

    @classmethod
    def from_url(cls, url: str) -> PgConnection:
        variables: dict[str, str] | None
        try:
            variables = cls._parse(url)
        except ValueError:
            # Su texto puede citar trozos de la URL.
            variables = None
        if variables is None:
            raise BackupError("db_url_invalid", "La URL de la base no es valida.")
        return cls(variables)

    @staticmethod
    def _parse(url: str) -> dict[str, str]:
        if "\0" in url or "%00" in url:
            raise ValueError
        parts = urlsplit(url.strip())
        database = unquote(parts.path.removeprefix("/"))
        if parts.scheme not in _URL_SCHEMES or parts.fragment:
            raise ValueError
        if not parts.hostname or not database or "/" in database:
            raise ValueError
        variables = {
            "PGHOST": unquote(parts.hostname),
            "PGPORT": str(parts.port or 5432),
            "PGDATABASE": database,
        }
        if parts.username:
            variables["PGUSER"] = unquote(parts.username)
        if parts.password:
            variables["PGPASSWORD"] = unquote(parts.password)
        query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True) if parts.query else []
        for name, value in query:
            variable = _URL_OPTIONS.get(name)
            if variable is None or not value:
                raise ValueError
            if variable == "PGSSLMODE" and value not in _SSL_MODES:
                raise ValueError
            variables[variable] = value
        return variables

    def run(
        self, *command: str, stdin: bytes | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        """Ejecuta un cliente de PostgreSQL. La conexion va en su entorno, porque los
        argumentos de un proceso los puede leer cualquier usuario del equipo."""
        environment = {
            name: os.environ[name] for name in _INHERITED_VARIABLES if name in os.environ
        }
        return subprocess.run(
            command,
            input=stdin if stdin is not None else b"",
            capture_output=True,
            env={**environment, "PGCONNECT_TIMEOUT": "10", **self.variables},
            check=False,
        )


_USER_OBJECTS_QUERY = """
    SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
"""


def _require_program(name: str) -> None:
    if shutil.which(name) is None:
        raise BackupError(f"{name}_missing", f"{name} no disponible en el entorno.")


def _dump(connection: PgConnection) -> bytes:
    _require_program("pg_dump")
    proc = connection.run(
        "pg_dump", "--no-password", "--no-owner", "--no-privileges", "--format=plain"
    )
    if proc.returncode != 0 or not proc.stdout:
        raise BackupError("pg_dump_failed", "Fallo al exportar la base de datos.")
    # pg_dump 17 escribe un ajuste que PostgreSQL 16 no conoce. Se quita solo de la
    # cabecera: el mismo texto dentro de una fila es un dato.
    header, separator, body = proc.stdout.partition(b"\nSET client_encoding")
    if b"-- Dumped from database version 16." in header:
        header = header.replace(b"\nSET transaction_timeout = 0;", b"")
    return header + separator + body


def _restore(connection: PgConnection, sql: bytes) -> None:
    _require_program("psql")
    psql = ("psql", "--no-psqlrc", "--no-password", "--quiet", "-v", "ON_ERROR_STOP=1")
    proc = connection.run(*psql, "-t", "-A", "-c", _USER_OBJECTS_QUERY)
    if proc.returncode != 0:
        raise BackupError("target_unavailable", "No se pudo consultar la base de destino.")
    if proc.stdout.strip() != b"0":
        raise BackupError("target_not_empty", "La base de destino no esta vacia.")
    # En una sola transaccion: si algo falla, el destino queda vacio.
    proc = connection.run(*psql, "--single-transaction", "-f", "-", stdin=sql)
    if proc.returncode != 0:
        raise BackupError("psql_restore_failed", "Fallo al restaurar SQL en la base de destino.")


# ── Contenido de la copia ──


def _is_plain_name(name: Any) -> bool:
    """Un nombre de archivo, sin carpetas."""
    return (
        type(name) is str
        and name not in {"", ".", ".."}
        and re.search(r"[/\\\x00-\x1f]", name) is None
    )


def _read_extra_files(paths: list[Path]) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for path in paths:
        if path.is_symlink() or not path.is_file() or not _is_plain_name(path.name):
            raise BackupError("extra_file_invalid", "Un archivo adicional no es un archivo normal.")
        if path.name in files:
            raise BackupError("extra_file_duplicated", "Dos archivos adicionales se llaman igual.")
        files[path.name] = path.read_bytes()
    return files


def _pack(members: dict[str, bytes], created_at: datetime) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o600
            info.mtime = int(created_at.timestamp())
            bundle.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _unpack(bundle: bytes) -> tuple[dict[str, Any], bytes, dict[str, bytes]]:
    """Lee el manifiesto, el SQL y los archivos adicionales, sin extraer nada al disco.

    Solo admite archivos normales con un nombre previsto. Un enlace, un directorio, una ruta
    con carpetas o un nombre repetido invalidan la copia entera.
    """
    members: dict[str, bytes] = {}
    corrupted = False
    try:
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as tar:
            for member in tar:
                name = member.name
                expected = name in {SQL_MEMBER, MANIFEST_MEMBER} or (
                    name.startswith(EXTRA_PREFIX)
                    and _is_plain_name(name.removeprefix(EXTRA_PREFIX))
                )
                stream = tar.extractfile(member) if expected and member.isreg() else None
                if stream is None or name in members:
                    raise BackupError("unsafe_tar_member", "La copia contiene un elemento no previsto.")
                members[name] = stream.read()
    except (tarfile.TarError, zlib.error, EOFError, OSError):
        corrupted = True
    if corrupted:
        raise BackupError("bundle_corrupted", "Archivo tar.gz interno danado.")
    if SQL_MEMBER not in members or MANIFEST_MEMBER not in members:
        raise BackupError("bundle_incomplete", "La copia no contiene database.sql o manifest.json.")

    try:
        manifest = json.loads(members.pop(MANIFEST_MEMBER))
    except ValueError:
        manifest = None
    if type(manifest) is not dict or manifest.get("version") != 1:
        raise BackupError("manifest_invalid", "Manifiesto de la copia no valido.")
    sql = members.pop(SQL_MEMBER)
    if hashlib.sha256(sql).hexdigest() != manifest.get("database_sql_sha256"):
        raise BackupError("sql_hash_mismatch", "La huella interna de database.sql no coincide.")
    extra = {name.removeprefix(EXTRA_PREFIX): data for name, data in members.items()}
    if manifest.get("extra_files") != list(extra):
        raise BackupError("manifest_invalid", "Los archivos no coinciden con el manifiesto.")
    return manifest, sql, extra


# ── Operaciones ──


def create_encrypted_backup(
    *,
    db_url: str,
    output_path: Path,
    key_path: Path,
    extra_files: list[Path] | None = None,
    backup_type: str = "db_snapshot",
) -> dict[str, Any]:
    """Volcado logico de PostgreSQL + metadatos, cifrados antes de escribirse."""
    if backup_type not in RETENTION_DAYS:
        raise BackupError("invalid_type", "Tipo de copia no reconocido.")
    connection = PgConnection.from_url(db_url)
    master_key = load_recovery_key(key_path)
    # Evita un volcado inutil. La comprobacion que cuenta es la de _write_new_file.
    if os.path.lexists(output_path):
        raise BackupError("output_exists", "El archivo ya existe y no se sobrescribe.")
    extra = _read_extra_files(extra_files or [])

    now = datetime.now(timezone.utc)
    sql = _dump(connection)
    sql_sha = hashlib.sha256(sql).hexdigest()
    manifest = {
        "version": 1,
        "created_at": now.isoformat(),
        "backup_type": backup_type,
        "retention_days": RETENTION_DAYS[backup_type],
        "database_sql_sha256": sql_sha,
        "extra_files": list(extra),
        "excluded_by_policy": ["redis_cache", "raw_logs", "node_modules", ".venv"],
    }
    bundle = _pack(
        {
            SQL_MEMBER: sql,
            MANIFEST_MEMBER: json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"),
            **{EXTRA_PREFIX + name: data for name, data in extra.items()},
        },
        now,
    )
    encrypted = encrypt_bytes_aead(bundle, master_key)
    _write_new_file(output_path, encrypted, exists_code="output_exists")

    return {
        "status": "ok",
        "cipher": "aead-aes256gcm-scrypt",
        "backup_type": backup_type,
        "retention_days": RETENTION_DAYS[backup_type],
        "created_at": now.isoformat(),
        "ciphertext_bytes": len(encrypted),
        "database_sql_sha256": sql_sha,
    }


def verify_and_restore_backup(
    *,
    backup_path: Path,
    key_path: Path,
    target_db_url: str | None = None,
    extract_extra_to: Path | None = None,
) -> dict[str, Any]:
    """Descifra, valida autenticidad/integridad y opcionalmente restaura en una BD vacia."""
    if not backup_path.exists():
        raise BackupError("backup_missing", "Archivo de copia no encontrado.")
    connection = PgConnection.from_url(target_db_url) if target_db_url else None
    master_key = load_recovery_key(key_path)
    manifest, sql, extra = _unpack(decrypt_bytes_aead(backup_path.read_bytes(), master_key))

    if extract_extra_to is not None:
        for name, data in extra.items():
            _write_new_file(extract_extra_to / name, data, exists_code="extra_file_exists")
    if connection is not None:
        _restore(connection, sql)

    return {
        "status": "ok",
        "verified": True,
        "restored": connection is not None,
        "created_at": manifest.get("created_at"),
        "backup_type": manifest.get("backup_type"),
        "retention_days": manifest.get("retention_days"),
    }


# ── Linea de comandos ──


class _QuietParser(argparse.ArgumentParser):
    """argparse repite en su error los argumentos que no conoce, y ahi podria haber una URL."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, "Argumentos no validos. Las URL solo se leen del entorno.\n")


def _url_from_environment(name: str) -> str:
    url = os.environ.get(name, "")
    if not url.strip():
        raise BackupError("db_url_missing", f"Falta la variable de entorno {name}.")
    return url


def _build_parser() -> argparse.ArgumentParser:
    parser = _QuietParser(
        description="Copia cifrada y restauracion de Wallo (T2.5).", allow_abbrev=False
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_key = sub.add_parser("keygen", help="Genera clave de recuperacion.", allow_abbrev=False)
    p_key.add_argument("--key", required=True)

    p_bkp = sub.add_parser(
        "backup", help=f"Copia la base de {BACKUP_URL_VARIABLE}.", allow_abbrev=False
    )
    p_bkp.add_argument("--output", required=True)
    p_bkp.add_argument("--key", required=True)
    p_bkp.add_argument("--type", default="db_snapshot", choices=sorted(RETENTION_DAYS))

    p_res = sub.add_parser("restore", help="Verifica una copia cifrada.", allow_abbrev=False)
    p_res.add_argument("--backup", required=True)
    p_res.add_argument("--key", required=True)
    p_res.add_argument(
        "--apply",
        action="store_true",
        help=f"Ademas la restaura en la base vacia de {RESTORE_URL_VARIABLE}.",
    )
    return parser


def _run(args: argparse.Namespace) -> dict[str, Any]:
    if args.cmd == "keygen":
        generate_recovery_key(Path(args.key))
        return {"status": "ok", "key_created": True}
    if args.cmd == "backup":
        return create_encrypted_backup(
            db_url=_url_from_environment(BACKUP_URL_VARIABLE),
            output_path=Path(args.output),
            key_path=Path(args.key),
            backup_type=args.type,
        )
    return verify_and_restore_backup(
        backup_path=Path(args.backup),
        key_path=Path(args.key),
        target_db_url=_url_from_environment(RESTORE_URL_VARIABLE) if args.apply else None,
    )


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        result = _run(args)
    except BackupError as exc:
        error = {"status": "error", "code": exc.code, "message": str(exc)}
    except OSError:
        error = {"status": "error", "code": "io_error", "message": "Fallo al leer o escribir."}
    else:
        print(json.dumps(result, ensure_ascii=True))
        return 0
    print(json.dumps(error), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
