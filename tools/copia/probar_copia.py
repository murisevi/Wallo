#!/usr/bin/env python3
"""Ensayo de T2.5: cifrado, archivos, conexion y restauracion en PostgreSQL desechable.

La primera parte no necesita PostgreSQL. La segunda exige indicar un cluster de prueba:

    WALLO_BACKUP_TEST_PG_URL=postgresql://... python -m tools.copia.probar_copia

No hay un cluster por defecto. Cada ejecucion crea sus bases con un nombre aleatorio y solo
borra las que ha creado. Los datos y los secretos son inventados.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote, urlsplit

from cryptography.fernet import Fernet

from tools.copia import copia
from tools.copia.copia import (
    BackupError,
    PgConnection,
    encrypt_bytes_aead,
    generate_recovery_key,
    load_recovery_key,
    verify_and_restore_backup,
)

TEST_URL_VARIABLE = "WALLO_BACKUP_TEST_PG_URL"
REPOSITORY = Path(__file__).resolve().parents[2]
# Lo que escribe pg_dump 17 al copiar un servidor 16, con una fila igual a su cabecera.
SQL_FALSO = b"""--
-- PostgreSQL database dump
--

-- Dumped from database version 16.4
-- Dumped by pg_dump version 17.2

SET statement_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';

COPY public.notas (texto) FROM stdin;
SET transaction_timeout = 0;
\\.
"""


@contextmanager
def _rechazo(code: str) -> Iterator[None]:
    try:
        yield
    except BackupError as exc:
        assert exc.code == code, f"se esperaba {code} y llego {exc.code}"
    else:
        raise AssertionError(f"Se esperaba el rechazo {code}")


def _archivos(directory: Path) -> set[str]:
    return {path.name for path in directory.iterdir()}


def _cli(*args: str, **variables: str) -> subprocess.CompletedProcess[str]:
    names = ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT")
    environment = {name: os.environ[name] for name in names if name in os.environ}
    return subprocess.run(
        [sys.executable, "-m", "tools.copia.copia", *args],
        cwd=REPOSITORY,
        env={**environment, "PYTHONDONTWRITEBYTECODE": "1", **variables},
        capture_output=True,
        text=True,
        check=False,
    )


# ── Sin PostgreSQL ──


def _programa_falso(directory: Path, name: str, body: str) -> None:
    program = directory / name
    program.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    program.chmod(0o700)


def probar_claves(tmp: Path) -> None:
    key = tmp / "claves" / "recuperacion.txt"
    created = generate_recovery_key(key)
    before = key.read_bytes()
    assert load_recovery_key(key) == created
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    with _rechazo("key_exists"):
        generate_recovery_key(key)
    assert key.read_bytes() == before
    assert _cli("keygen", "--key", str(key)).returncode == 2
    assert key.read_bytes() == before
    # Tampoco se sigue un enlace para crear la clave en otro sitio.
    link = tmp / "enlace"
    link.symlink_to(tmp / "ausente")
    with _rechazo("key_exists"):
        generate_recovery_key(link)
    assert not (tmp / "ausente").exists()

    bad = tmp / "mala"
    for content, code in ((b"\xff\xfe", "key_invalid"), (b"zz", "key_invalid"), (b"ab", "key_weak")):
        bad.write_bytes(content)
        with _rechazo(code):
            load_recovery_key(bad)


def probar_escritura(tmp: Path) -> None:
    target = tmp / "copia"
    # Varios procesos a la vez: gana uno, y su archivo esta completo.
    contents = [bytes([i]) * 300_000 for i in range(8)]
    barrier = threading.Barrier(len(contents))
    outcomes: list[str] = []

    def write(data: bytes) -> None:
        barrier.wait()
        try:
            copia._write_new_file(target, data, exists_code="output_exists")
            outcomes.append("ok")
        except BackupError as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=write, args=(data,)) for data in contents]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["ok"] + ["output_exists"] * 7
    assert target.read_bytes() in contents
    assert _archivos(tmp) == {"copia"}

    # En un disco sin enlaces tampoco se sobrescribe nada.
    with patch.object(os, "link", side_effect=OSError(errno.EPERM, "sin enlaces")):
        before = target.read_bytes()
        with _rechazo("output_exists"):
            copia._write_new_file(target, b"otra", exists_code="output_exists")
        assert target.read_bytes() == before
        copia._write_new_file(tmp / "nueva", b"datos", exists_code="output_exists")
        assert (tmp / "nueva").read_bytes() == b"datos"
        with patch.object(os, "replace", side_effect=OSError(errno.EIO, "averia")):
            _espera_oserror(lambda: copia._write_new_file(tmp / "x", b"1", exists_code="x"))

    # Si se llena el disco, no queda una copia a medias.
    with patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "lleno")):
        _espera_oserror(lambda: copia._write_new_file(tmp / "x", b"1", exists_code="x"))
    assert _archivos(tmp) == {"copia", "nueva"}


def _espera_oserror(action: Callable[[], None]) -> None:
    try:
        action()
    except OSError:
        return
    raise AssertionError("Se esperaba un error de escritura")


def probar_conexion_sin_secretos(tmp: Path) -> None:
    """La contraseña no aparece en argumentos, salidas ni variables con la URL."""
    programs = tmp / "bin"
    programs.mkdir()
    trace, dump = tmp / "traza", tmp / "volcado.sql"
    dump.write_bytes(SQL_FALSO)
    _programa_falso(
        programs, "pg_dump", f"{{ echo \"$0 $*\"; env; }} > '{trace}'\ncat '{dump}'"
    )
    path = f"{programs}{os.pathsep}{os.environ['PATH']}"
    password = f"p@ss:/%&'{secrets.token_hex(8)}"
    url = f"postgresql+asyncpg://usuario:{quote(password, safe='')}@db.example:6543/wallo?ssl=require"
    key, output = tmp / "clave", tmp / "copia"
    generate_recovery_key(key)
    arguments = ("backup", "--output", str(output), "--key", str(key))

    def assert_silent(proc: subprocess.CompletedProcess[str]) -> None:
        for private in (password, quote(password, safe=""), "db.example", "://"):
            assert private not in proc.stdout + proc.stderr

    proc = _cli(*arguments, PATH=path, BACKUP_DB_URL=url)
    assert proc.returncode == 0, proc.stderr
    assert_silent(proc)
    command, *environment = trace.read_text(encoding="utf-8").splitlines()
    for private in (password, quote(password, safe=""), "usuario", "db.example", "://"):
        assert private not in command
    variables = dict(line.split("=", 1) for line in environment if "=" in line)
    assert variables["PGPASSWORD"] == password
    assert variables["PGHOST"] == "db.example"
    assert variables["PGPORT"] == "6543"
    assert variables["PGUSER"] == "usuario"
    assert variables["PGDATABASE"] == "wallo"
    assert variables["PGSSLMODE"] == "require"
    assert "BACKUP_DB_URL" not in variables
    assert not any("://" in value for value in variables.values())

    # Solo se retira el ajuste de la cabecera, no la fila que dice lo mismo.
    _, sql, _ = copia._unpack(copia.decrypt_bytes_aead(output.read_bytes(), load_recovery_key(key)))
    assert sql == SQL_FALSO.replace(b"SET transaction_timeout = 0;\nSET client", b"SET client")
    assert b"stdin;\nSET transaction_timeout = 0;\n" in sql
    assert stat.S_IMODE(output.stat().st_mode) == 0o600

    # Una segunda copia no pisa la primera, y ni siquiera consulta la base.
    before = output.read_bytes()
    trace.unlink()
    proc = _cli(*arguments, PATH=path, BACKUP_DB_URL=url)
    assert proc.returncode == 2 and json.loads(proc.stderr)["code"] == "output_exists"
    assert output.read_bytes() == before and not trace.exists()
    output.unlink()

    # La URL no se admite como argumento, y el rechazo no la repite.
    for extra in (("--db-url", url), (f"--db-url={url}",), (url,), ("--type", url)):
        proc = _cli(*arguments, *extra, PATH=path, BACKUP_DB_URL=url)
        assert proc.returncode == 2
        assert_silent(proc)
    proc = _cli(*arguments, PATH=path)
    assert json.loads(proc.stderr)["code"] == "db_url_missing"
    proc = _cli("restore", "--backup", str(output), "--key", str(key), "--apply", PATH=path)
    assert json.loads(proc.stderr)["code"] == "db_url_missing"

    # Si pg_dump falla, su mensaje no sale y no queda ningun archivo.
    _programa_falso(programs, "pg_dump", f"echo '{url.replace(chr(39), '')}' >&2\nexit 1")
    proc = _cli(*arguments, PATH=path, BACKUP_DB_URL=url)
    assert json.loads(proc.stderr)["code"] == "pg_dump_failed"
    assert_silent(proc)
    assert _archivos(tmp) == {"bin", "clave", "volcado.sql"}

    for bad in (
        "",
        "texto",
        "mysql://u@h/db",
        "postgresql://u@h",
        "postgresql://u@h/",
        "postgresql://u@h/a/b",
        "postgresql://u:x@h:no-es-un-puerto/db",
        "postgresql://u@h/db?service=otro",
        "postgresql://u@h/db?sslmode=quizas",
        "postgresql://u@h/db%00",
        "postgresql://[mal/db",
    ):
        try:
            PgConnection.from_url(bad)
        except BackupError as exc:
            assert exc.code == "db_url_invalid" and exc.__context__ is None
        else:
            raise AssertionError("Se admitio una URL no valida")
    assert password not in repr(PgConnection.from_url(url))


def _empaquetar(members: list[tuple[tarfile.TarInfo, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for info, data in members:
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _miembro(name: str, data: bytes = b"", kind: bytes = tarfile.REGTYPE) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.type = kind
    if kind in {tarfile.SYMTYPE, tarfile.LNKTYPE}:
        info.linkname = "database.sql"
    return info, data


def _manifiesto(**changes: Any) -> bytes:
    manifest = {
        "version": 1,
        "database_sql_sha256": hashlib.sha256(SQL_FALSO).hexdigest(),
        "extra_files": [],
    }
    return json.dumps({**manifest, **changes}).encode()


def probar_contenido(tmp: Path) -> None:
    key_path, backup = tmp / "clave", tmp / "copia"
    key = generate_recovery_key(key_path)
    out = tmp / "extraido"
    sql, manifest = _miembro("database.sql", SQL_FALSO), _miembro("manifest.json", _manifiesto())

    def verify(bundle: bytes) -> dict[str, Any]:
        backup.write_bytes(encrypt_bytes_aead(bundle, key))
        return verify_and_restore_backup(
            backup_path=backup, key_path=key_path, extract_extra_to=out
        )

    assert verify(_empaquetar([sql, manifest]))["verified"]
    unsafe = [
        _miembro("extra/../../fuera", b"x"),
        _miembro("../fuera", b"x"),
        _miembro("/tmp/fuera", b"x"),
        _miembro("extra/a/b", b"x"),
        _miembro("extra/..", b"x"),
        _miembro("extra/", b""),
        _miembro("extra/a\\b", b"x"),
        _miembro("otro.txt", b"x"),
        _miembro("extra", kind=tarfile.DIRTYPE),
        _miembro("extra/enlace", kind=tarfile.SYMTYPE),
        _miembro("extra/duro", kind=tarfile.LNKTYPE),
        _miembro("extra/tuberia", kind=tarfile.FIFOTYPE),
        _miembro("extra/disco", kind=tarfile.BLKTYPE),
        _miembro("database.sql", b"DROP TABLE users;"),
    ]
    for member in unsafe:
        with _rechazo("unsafe_tar_member"):
            verify(_empaquetar([sql, manifest, member]))
    cases: list[tuple[str, bytes]] = [
        ("bundle_incomplete", _empaquetar([sql])),
        ("bundle_incomplete", _empaquetar([manifest])),
        ("bundle_corrupted", b"no es un tar"),
        ("bundle_corrupted", _empaquetar([sql, manifest])[:100]),
        ("manifest_invalid", _empaquetar([sql, _miembro("manifest.json", b"[]")])),
        ("manifest_invalid", _empaquetar([sql, _miembro("manifest.json", b"{")])),
        ("manifest_invalid", _empaquetar([sql, manifest, _miembro("extra/no-declarado", b"x")])),
        ("sql_hash_mismatch", _empaquetar([_miembro("database.sql", b"x"), manifest])),
    ]
    for code, bundle in cases:
        with _rechazo(code):
            verify(bundle)
    assert not out.exists()

    declared = _miembro("manifest.json", _manifiesto(extra_files=["a.txt"]))
    good = _empaquetar([sql, declared, _miembro("extra/a.txt", b"original")])
    verify(good)
    assert (out / "a.txt").read_bytes() == b"original"
    assert stat.S_IMODE((out / "a.txt").stat().st_mode) == 0o600
    (out / "a.txt").write_bytes(b"cambiado")
    with _rechazo("extra_file_exists"):
        verify(good)
    assert (out / "a.txt").read_bytes() == b"cambiado"

    source = tmp / "origen"
    (source / "b").mkdir(parents=True)
    (source / "a.txt").write_bytes(b"1")
    (source / "b" / "a.txt").write_bytes(b"2")
    (source / "enlace").symlink_to(source / "a.txt")
    assert copia._read_extra_files([source / "a.txt"]) == {"a.txt": b"1"}
    for paths, code in (
        ([source / "enlace"], "extra_file_invalid"),
        ([source / "b"], "extra_file_invalid"),
        ([source / "a.txt", source / "b" / "a.txt"], "extra_file_duplicated"),
    ):
        with _rechazo(code):
            copia._read_extra_files(paths)


def probar_autenticacion(tmp: Path) -> None:
    key_path, backup = tmp / "clave", tmp / "copia"
    key = generate_recovery_key(key_path)
    bundle = _empaquetar(
        [_miembro("database.sql", SQL_FALSO), _miembro("manifest.json", _manifiesto())]
    )
    blob = encrypt_bytes_aead(bundle, key)
    assert b"transaction_timeout" not in blob
    assert encrypt_bytes_aead(bundle, key) != blob
    # Un byte de la sal, del nonce, del contenido y de la etiqueta.
    for position in (4, 20, 40, len(blob) - 1):
        altered = bytearray(blob)
        altered[position] ^= 1
        backup.write_bytes(altered)
        with _rechazo("decryption_or_integrity_failed"):
            verify_and_restore_backup(backup_path=backup, key_path=key_path)
    backup.write_bytes(blob[:-1])
    with _rechazo("decryption_or_integrity_failed"):
        verify_and_restore_backup(backup_path=backup, key_path=key_path)
    for truncated in (b"", b"XXXX" + blob[4:], blob[:32]):
        backup.write_bytes(truncated)
        with _rechazo("invalid_format"):
            verify_and_restore_backup(backup_path=backup, key_path=key_path)
    other = tmp / "otra"
    generate_recovery_key(other)
    backup.write_bytes(blob)
    with _rechazo("decryption_or_integrity_failed"):
        verify_and_restore_backup(backup_path=backup, key_path=other)


PRUEBAS_LOCALES: dict[str, Callable[[Path], None]] = {
    "claves_sin_sobrescribir": probar_claves,
    "escritura_atomica": probar_escritura,
    "conexion_sin_secretos": probar_conexion_sin_secretos,
    "contenido_previsto": probar_contenido,
    "autenticacion": probar_autenticacion,
}


def run_local_checks() -> dict[str, str]:
    results = {}
    for name, test in PRUEBAS_LOCALES.items():
        with tempfile.TemporaryDirectory(prefix="wallo_copia_test_") as tmp:
            test(Path(tmp))
        results[name] = "PASS"
    return results


# ── Con PostgreSQL ──


class Cluster:
    """Cluster de prueba. Solo borra las bases que ha creado este objeto."""

    def __init__(self, admin_url: str) -> None:
        self.admin_url = admin_url
        self.run_id = secrets.token_hex(8)
        self._created: list[str] = []

    def url(self, database: str) -> str:
        return urlsplit(self.admin_url)._replace(path=f"/{database}").geturl()

    def sql(self, statement: str, database: str | None = None) -> str:
        url = self.admin_url if database is None else self.url(database)
        command = ("psql", "-X", "-w", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1", "-f", "-")
        proc = PgConnection.from_url(url).run(*command, stdin=statement.encode())
        if proc.returncode != 0:
            raise RuntimeError("Fallo una consulta en el cluster de prueba.")
        return proc.stdout.decode().strip()

    def databases(self) -> set[str]:
        return set(self.sql("SELECT oid::text || ' ' || datname::text FROM pg_database;").splitlines())

    def create(self, suffix: str) -> str:
        name = f"wallo_copia_{self.run_id}_{suffix}"
        # Si el nombre existiera, CREATE falla y la base ajena no entra en la lista.
        self.sql(f"CREATE DATABASE {name};")
        self._created.append(name)
        return name

    def drop_created(self) -> None:
        while self._created:
            self.sql(f"DROP DATABASE {self._created.pop()};")


def _contenido(url: str) -> list[bytes]:
    """Esquema y filas. \\restrict lleva un valor distinto en cada volcado."""
    dump = copia._dump(PgConnection.from_url(url))
    return [
        line for line in dump.splitlines() if not line.startswith((b"\\restrict", b"\\unrestrict"))
    ]


def run_backup_roundtrip(admin_pg_url: str) -> dict[str, object]:
    cluster = Cluster(admin_pg_url)
    before = cluster.databases()
    try:
        result = _ensayar(cluster)
    finally:
        cluster.drop_created()
    after = cluster.databases()
    assert before <= after, "El ensayo borro o sustituyo una base ajena"
    assert not any(cluster.run_id in name for name in after), "El ensayo dejo bases propias"
    return result


def _ensayar(cluster: Cluster) -> dict[str, object]:
    src, dst = cluster.create("src"), cluster.create("dst")
    fernet_key = Fernet.generate_key()
    synthetic_secret = f"secreto-inventado-{secrets.token_hex(8)}"
    encrypted_token = Fernet(fernet_key).encrypt(synthetic_secret.encode()).decode()
    cluster.sql(
        f"""
        CREATE TABLE users_lab (id INT PRIMARY KEY, email TEXT UNIQUE NOT NULL);
        CREATE TABLE movements_lab (
            id INT PRIMARY KEY,
            user_id INT NOT NULL REFERENCES users_lab(id) ON DELETE CASCADE,
            amount NUMERIC(12, 2) NOT NULL,
            currency VARCHAR(3) NOT NULL,
            note TEXT
        );
        CREATE TABLE secrets_lab (
            id INT PRIMARY KEY,
            user_id INT NOT NULL REFERENCES users_lab(id) ON DELETE CASCADE,
            token_encrypted TEXT NOT NULL
        );
        INSERT INTO users_lab VALUES (1, 'titular-a@example.com'), (2, 'titular-b@example.com');
        INSERT INTO movements_lab VALUES
            (10, 1, -45.67, 'EUR', 'SET transaction_timeout = 0;'),
            (11, 1, 1200.00, 'EUR', E'ñandú\\n\\\\.\\nfin'),
            (12, 2, -19.99, 'USD', NULL);
        INSERT INTO secrets_lab VALUES (1, 1, '{encrypted_token}');
        """,
        src,
    )
    source_content = _contenido(cluster.url(src))

    with tempfile.TemporaryDirectory(prefix="wallo_copia_test_") as tmp_str:
        tmp = Path(tmp_str)
        key_path, backup = tmp / "clave", tmp / "copia"
        key = generate_recovery_key(key_path)

        # Por la linea de comandos, igual que `make copia`.
        t0 = time.monotonic()
        arguments = ("backup", "--output", str(backup), "--key", str(key_path))
        proc = _cli(*arguments, BACKUP_DB_URL=cluster.url(src))
        backup_ms = round((time.monotonic() - t0) * 1000, 1)
        assert proc.returncode == 0, proc.stderr
        info = json.loads(proc.stdout)
        assert synthetic_secret.encode() not in backup.read_bytes()

        # Una restauracion que falla a mitad deja el destino vacio.
        broken_sql = b"CREATE TABLE a_medias (id INT);\nSELECT 1 / 0;\n"
        digest = hashlib.sha256(broken_sql).hexdigest()
        broken = tmp / "rota"
        broken.write_bytes(
            encrypt_bytes_aead(
                _empaquetar(
                    [
                        _miembro("database.sql", broken_sql),
                        _miembro("manifest.json", _manifiesto(database_sql_sha256=digest)),
                    ]
                ),
                key,
            )
        )
        with _rechazo("psql_restore_failed"):
            verify_and_restore_backup(
                backup_path=broken, key_path=key_path, target_db_url=cluster.url(dst)
            )
        assert cluster.sql("SELECT to_regclass('a_medias') IS NULL;", dst) == "t"

        restore = ("restore", "--backup", str(backup), "--key", str(key_path), "--apply")
        t1 = time.monotonic()
        proc = _cli(*restore, RESTORE_DB_URL=cluster.url(dst))
        restore_ms = round((time.monotonic() - t1) * 1000, 1)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["restored"] is True

        # Repetirla sobre una base con datos se rechaza y no cambia nada.
        proc = _cli(*restore, RESTORE_DB_URL=cluster.url(dst))
        assert json.loads(proc.stderr)["code"] == "target_not_empty"

        # La base de origen no cambia, y la de destino es identica.
        assert _contenido(cluster.url(src)) == source_content
        assert _contenido(cluster.url(dst)) == source_content
        assert cluster.sql("SELECT count(*) FROM users_lab;", dst) == "2"
        total = cluster.sql("SELECT sum(amount) FROM movements_lab WHERE user_id = 1;", dst)
        assert Decimal(total) == Decimal("1154.33")
        token = cluster.sql("SELECT token_encrypted FROM secrets_lab WHERE id = 1;", dst)
        assert Fernet(fernet_key).decrypt(token.encode()).decode() == synthetic_secret
        try:
            cluster.sql("INSERT INTO secrets_lab VALUES (2, 99, 'x');", dst)
        except RuntimeError:
            pass
        else:
            raise AssertionError("La restauracion perdio una clave ajena")

        # Una base con el nombre de otra ejecucion no se puede tocar.
        other = Cluster(cluster.admin_url)
        other.run_id = cluster.run_id
        try:
            other.create("dst")
        except RuntimeError:
            other.drop_created()
        else:
            raise AssertionError("Se reutilizo una base que ya existia")
        assert cluster.sql("SELECT count(*) FROM users_lab;", dst) == "2"

    return {
        "backup_ms": backup_ms,
        "restore_ms": restore_ms,
        "ciphertext_bytes": info["ciphertext_bytes"],
        "created_at": info["created_at"],
    }


def main() -> int:
    report: dict[str, object] = {"pruebas_locales": run_local_checks()}
    admin_url = os.environ.get(TEST_URL_VARIABLE, "").strip()
    if not admin_url:
        report |= {"estado": "INCOMPLETO", "motivo": f"Falta {TEST_URL_VARIABLE}."}
        print(json.dumps(report, indent=2, ensure_ascii=True))
        return 2
    report |= {"restauracion": run_backup_roundtrip(admin_url), "estado": "PASS"}
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
