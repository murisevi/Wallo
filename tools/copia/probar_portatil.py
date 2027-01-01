"""Prueba aislada con Docker. Ver instrucciones en tools/copia/PORTATIL.md."""

import csv
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import unittest
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools.copia import portatil as p
from tools.copia.director import primera
from tools.copia.servidor.entregar import read_zip

SEED = """
INSERT INTO users (email,name,hashed_password) VALUES ('prueba','María','CANARIO-password');
INSERT INTO app_bootstrap_state (id,initialized,bootstrap_token_hash,bootstrap_token_expires_at)
VALUES (1,true,'CANARIO-inicial',now()) ON CONFLICT (id) DO UPDATE SET
initialized=true,bootstrap_token_hash='CANARIO-inicial',bootstrap_token_expires_at=now();
INSERT INTO user_sessions (user_id,jti,expires_at) SELECT id,'CANARIO-jti',now() FROM users;
INSERT INTO email_change_requests (user_id,new_email,token_hash,expires_at)
SELECT id,'otro','CANARIO-email',now() FROM users;
INSERT INTO bank_connections (user_id,bank_name,bank_country,status,authorization_id,session_id)
SELECT id,'Banco '||s,'ES',s,'CANARIO-auth-'||s,'CANARIO-session-'||s
FROM users,unnest(ARRAY['active','pending','expired','disconnected']) s;
INSERT INTO bank_oauth_states (state_hash,user_id,session_jti,connection_id,bank_name,
bank_country,redirect_url,operation,expires_at)
SELECT 'CANARIO-estado',user_id,'CANARIO-oauth',id,bank_name,'ES','local','connect',now()
FROM bank_connections LIMIT 1;
INSERT INTO bank_session_closures (user_id,session_id_ref,next_retry_at,expires_at)
SELECT id,'CANARIO-cierre',now(),now() FROM users;
INSERT INTO broker_connections (user_id,broker,query_id,token_encrypted,sync_status,
sync_claim_id,sync_started_at,last_error_message)
SELECT id,'ibkr','1','CANARIO-broker','running',gen_random_uuid(),now(),'CANARIO-error' FROM users;
INSERT INTO bank_accounts (connection_id,user_id,external_uid,name,currency)
SELECT id,user_id,status,'+Cuenta',CASE WHEN status='active' THEN 'EUR' ELSE 'DKK' END
FROM bank_connections;
INSERT INTO transactions (account_id,user_id,amount,currency,date,description,creditor_name,
credit_debit_indicator)
SELECT id,user_id,-12.34,currency,current_date,E'  =SUM(1;2)\nCafé','@vecino','DBIT'
FROM bank_accounts;
INSERT INTO transactions (account_id,user_id,amount,currency,date,description,debtor_name,
credit_debit_indicator)
SELECT id,user_id,10.05,currency,current_date,E'\t-pago','José','CRDT'
FROM bank_accounts WHERE external_uid='active';
INSERT INTO category_backups (user_id,table_name,row_id,previous)
SELECT id,'categories',id,(SELECT to_jsonb(c) FROM categories c LIMIT 1) FROM users;
UPDATE broker_connections SET empty_sections='["Trades"]';
CREATE TABLE nueva ("un""dato" numeric(20,8), nada date);
INSERT INTO nueva VALUES (123456789012.12345678,NULL);
"""


@contextmanager
def source():
    image = os.environ.get("WALLO_TEST_IMAGE", "wcpr-deps")
    with p.temporary_pg() as pg:
        p.sql(
            pg,
            "postgres",
            "CREATE ROLE wallo LOGIN SUPERUSER; CREATE DATABASE wallo OWNER wallo;",
        )
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                "wcpr-migrate-" + pg[:12],
                "--pull=never",
                "--network=container:" + pg,
                "-e",
                "WALLO_DISABLE_DOTENV=1",
                "-e",
                "DATABASE_URL=postgresql+asyncpg://wallo@127.0.0.1/wallo",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-v",
                f"{p.ROOT}/Backend:/app:ro",
                "-w",
                "/app",
                "--entrypoint",
                "alembic",
                image,
                "upgrade",
                "head",
            ],
            check=True,
            timeout=60,
        )
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                pg,
                "psql",
                "-U",
                "wallo",
                "-d",
                "wallo",
                "-q",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            input=SEED.encode(),
            check=True,
        )
        yield pg


def fix(commit, ssd, mounted=True, cwd=None):
    """fijar.sh con otra carpeta en lugar del SSD, para no tocar la de verdad."""
    script = (p.ROOT / "tools/copia/director/fijar.sh").read_text()
    script = script.replace("/mnt/data", str(ssd))
    if mounted:
        script = "mountpoint() { :; }\n" + script
    return subprocess.run(
        ["bash", "-c", script, "fijar.sh", commit],
        cwd=cwd,
        check=False,
        capture_output=True,
    )


class WithoutSsd(unittest.TestCase):
    def test_nothing_written(self):
        """La carpeta donde se monta existe, pero vacía: nadie escribe en ella."""
        with TemporaryDirectory() as tmp:
            ssd = Path(tmp).resolve()
            copies = ssd / "wallo-copia/copias"
            with (
                patch.object(p, "SSD", ssd),
                patch.object(primera, "PRIVATE", ssd / "wallo-portatil"),
                patch.object(p, "run", side_effect=AssertionError("Usa Docker")),
            ):
                for action in (
                    lambda: p.create("wcpr-test", copies),
                    lambda: primera.first("wcpr-test"),
                ):
                    with self.assertRaisesRegex(p.Invalid, "SSD no está montado"):
                        action()
            commit = p.run("git", "rev-parse", "HEAD").decode().strip()
            result = fix(commit, ssd, mounted=False)
            self.assertEqual(result.returncode, 1)
            self.assertIn("SSD no está montado", result.stderr.decode())
            self.assertEqual(list(ssd.iterdir()), [])

    def test_existing_folder(self):
        """Tampoco si alguien creó ahí la carpeta de las copias."""
        with TemporaryDirectory() as tmp, patch.object(p, "SSD", Path(tmp).resolve()):
            copies = Path(tmp) / "wallo-copia/copias"
            copies.mkdir(parents=True)
            with self.assertRaisesRegex(p.Invalid, "SSD no está montado"):
                p.create("wcpr-test", copies)
            self.assertEqual(list(copies.iterdir()), [])


class Backup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = source()
        cls.pg = fixture.__enter__()
        cls.addClassCleanup(fixture.__exit__, None, None, None)
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        with patch("sys.stderr", new_callable=io.StringIO) as log:
            cls.good = p.create(cls.pg, cls.folder)
        cls.first_log = log.getvalue()
        cls.original = cls.good.read_bytes()

    def tearDown(self):
        self.assertEqual(list(self.folder.iterdir()), [self.good])
        self.assertEqual(self.good.read_bytes(), self.original)

    def test_roundtrip(self):
        with zipfile.ZipFile(self.good) as z:
            files = {k: z.read(k) for k in z.namelist()}
        for name, data in files.items():
            self.assertNotIn(b"CANARIO", data, name)
        manifest = json.loads(files["manifiesto.json"])
        columns = p.schema(self.pg, "wallo")
        before = p.summary(self.pg, "wallo", columns)
        self.assertTrue(all(before["filas"][t] == 1 for t in p.EMPTY))
        for t in p.EMPTY:
            before["filas"][t] = 0
        self.assertEqual(before["filas"], manifest["filas"])
        self.assertEqual(before["sumas"], manifest["sumas"])
        self.assertIn(["EUR", "-2.29"], [r[1:] for r in before["sumas"]])
        self.assertIn(
            b"CANARIO-password",
            p.sql(self.pg, "wallo", "SELECT hashed_password FROM users;"),
        )
        with TemporaryDirectory() as tmp, p.temporary_pg() as pg:
            work = Path(tmp)
            self.assertEqual(p.verify(pg, self.good, work), manifest)
            # Incluso dentro de bloques comprimidos de un dump personalizado.
            restored = p.run(
                "docker", "exec", pg, "pg_dump", "-U", "postgres", "-d", "prueba"
            )
            self.assertNotIn(b"CANARIO", restored)
            self.assertIn(p.DISABLED.encode(), restored)
            self.assertEqual(
                p.sql(pg, "prueba", "SELECT initialized FROM app_bootstrap_state;"),
                b"t\n",
            )
            with closing(sqlite3.connect(work / "prueba.sqlite")) as db:
                self.assertEqual(
                    dict(db.execute("SELECT bank_name,status FROM bank_connections")),
                    {
                        "Banco active": "expired",
                        "Banco pending": "disconnected",
                        "Banco expired": "expired",
                        "Banco disconnected": "disconnected",
                    },
                )
                self.assertEqual(
                    db.execute("SELECT * FROM nueva").fetchone(),
                    ("123456789012.12345678", None),
                )
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM movimientos WHERE visible_en_wallo=0"
                    ).fetchone(),
                    (2,),
                )
                self.assertEqual(
                    db.execute("SELECT hashed_password FROM users").fetchone(),
                    (p.DISABLED,),
                )
        data = files["movimientos.csv"]
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        rows = list(
            csv.DictReader(io.StringIO(data.decode("utf-8-sig")), delimiter=";")
        )
        self.assertEqual(len(rows), 5)
        self.assertEqual({r["importe"] for r in rows}, {"-12,34", "10,05"})
        self.assertEqual(
            {r["concepto"] for r in rows}, {"'  =SUM(1;2) Café", "'\t-pago"}
        )
        self.assertEqual({r["contraparte"] for r in rows}, {"'@vecino", "José"})
        self.assertTrue(all(r["cuenta"] == "'+Cuenta" for r in rows))

    def test_damaged_and_wrong_sum(self):
        with TemporaryDirectory() as tmp, p.temporary_pg() as pg:
            work = Path(tmp)
            with self.assertRaises(zipfile.BadZipFile):
                p.verify(pg, io.BytesIO(self.original[:-100]), work)
            with (
                zipfile.ZipFile(self.good) as z,
                zipfile.ZipFile(work / "bad", "w") as bad,
            ):
                for name in z.namelist():
                    data = z.read(name)
                    if name == "manifiesto.json":
                        m = json.loads(data)
                        m["sumas"][0][2] = "0"
                        data = json.dumps(m).encode()
                    bad.writestr(name, data)
            with self.assertRaisesRegex(p.Invalid, "manifiesto"):
                p.verify(pg, work / "bad", work)

    def test_source_down_and_no_docker(self):
        with patch.dict(os.environ, PATH=""), self.assertRaises(FileNotFoundError):
            p.create(self.pg, self.folder)
        with self.assertRaises(p.Invalid):
            p.create("wcpr-absent-" + self.pg[:12], self.folder)

    def test_history_and_cleanup(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            abandoned = directory / ".wallo-abcd1234"
            abandoned.mkdir()
            (abandoned / "copia").write_bytes(b"partial")
            (directory / "otra").mkdir()
            p.create(self.pg, directory)
            self.assertFalse(abandoned.exists())
            self.assertTrue((directory / "otra").exists())

    def compare(self, statement, before="SELECT 1", marked=()):
        """Avisos al aplicar una orden sobre una copia anterior preparada con otra."""
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            path = work / "wallo.sqlite"
            with zipfile.ZipFile(self.good) as z:
                path.write_bytes(z.read("wallo.sqlite"))
            previous = work / "wallo-20250101-000000.zip"
            for order in (before, statement):
                if order == statement:
                    with zipfile.ZipFile(previous, "w") as z:
                        z.write(path, "wallo.sqlite")
                with closing(sqlite3.connect(path)) as db:
                    db.executescript(order)
                    db.commit()
            manifest = {"referencias": list(marked)}
            with patch("sys.stderr", new_callable=io.StringIO) as log:
                changed = p.changed_history([(previous, "", manifest)], work)
            self.assertEqual(bool(changed), "Aviso" in log.getvalue())
            self.assertLessEqual(set(marked), set(changed))
            return bool(changed)

    def test_changed_fields(self):
        with zipfile.ZipFile(self.good) as z, TemporaryDirectory() as tmp:
            path = Path(z.extract("wallo.sqlite", tmp))
            with closing(sqlite3.connect(path)) as db:
                columns = [
                    row[1] for row in db.execute("PRAGMA table_info(transactions)")
                ]
        self.assertLessEqual(p.EDITABLE, set(columns))
        watched = set(columns) - p.EDITABLE
        for column in (
            "user_id",
            "value_date",
            "entry_reference",
            # Sin ellas no se puede deshacer una importación.
            "original_account_id",
            "original_status",
        ):
            self.assertIn(column, watched)
        # Una columna futura se vigila sin tocar la herramienta.
        add = "ALTER TABLE transactions ADD COLUMN futura TEXT;"
        for column in sorted(watched | {"futura"}):
            full = f"{add} UPDATE transactions SET {column}='BOOK'||rowid"
            if column == "status":
                full = add
            for value, expected in (("NULL", True), ("'Otro'", True), (column, False)):
                with self.subTest(column, value=value):
                    order = f"UPDATE transactions SET {column}={value}"
                    self.assertEqual(self.compare(order, full), expected)
        for column in sorted(watched - {"id", "status"}):
            for empty in ("NULL", "' '"):
                with self.subTest(column, before=empty):
                    before = f"UPDATE transactions SET {column}={empty}"
                    order = f"UPDATE transactions SET {column}='Nuevo'"
                    self.assertFalse(self.compare(order, before))
        for column in sorted(p.EDITABLE):
            with self.subTest(column):
                order = f"UPDATE transactions SET {column}='otra'"
                self.assertFalse(self.compare(order))
        self.assertFalse(self.compare("UPDATE categories SET name='Otra'"))
        self.assertTrue(self.compare("DELETE FROM transactions WHERE rowid=1"))
        self.assertTrue(self.compare("ALTER TABLE transactions DROP COLUMN user_id"))

    def test_reference_missing(self):
        # Sin la copia de referencia no hay con qué desmentir el aviso.
        self.assertTrue(self.compare("SELECT 1", marked=["wallo-20240101-000000.zip"]))

    def test_status_as_in_wallo(self):
        for status, expected in {
            " book ": True,
            "rjct": True,
            "Cncl\t": True,
            "PDNG": False,
            "HOLD": False,
        }.items():
            with self.subTest(status):
                before = f"UPDATE transactions SET status='{status}'"
                order = "UPDATE transactions SET amount='0.00'"
                self.assertEqual(self.compare(order, before), expected)

    def test_changed_history(self):
        def create(*args):
            with patch("sys.stderr", new_callable=io.StringIO) as log:
                path = p.create(pg, directory, *args)
            marked = read_zip(path)[2]["historial_cambiado"]
            return path, marked, log.getvalue().count("ya cerrados")

        with source() as pg, TemporaryDirectory() as tmp:
            directory = Path(tmp)
            p.sql(
                pg,
                "wallo",
                "UPDATE transactions SET status='PDNG' WHERE amount>0;",
            )
            first, *result = create()
            self.assertEqual(result, [False, 0])
            # El uso normal: reconectar el banco, corregir una categoría y un pago
            # pendiente que se liquida con otro importe y otra fecha.
            p.sql(
                pg,
                "wallo",
                """UPDATE bank_accounts SET external_uid='nuevo-'||external_uid,
                connection_id=(SELECT id FROM bank_connections WHERE status='active');
                UPDATE transactions SET is_manually_corrected=true,updated_at=now(),
                category_id=(SELECT id FROM categories LIMIT 1);""",
            )
            p.sql(
                pg,
                "wallo",
                """UPDATE transactions SET status='BOOK',amount=11.05,
                date=date+1,description='Liquidado' WHERE status='PDNG';""",
            )
            settled, *result = create()
            self.assertEqual(result, [False, 0])
            first.unlink()
            good = directory / "wallo-20250101-073000.zip"
            settled.rename(good)
            # Sin tocar los importes, también es un daño.
            p.sql(pg, "wallo", "UPDATE transactions SET description=NULL;")
            changed, *result = create()
            self.assertEqual(result, [True, 1])
            data = changed.read_bytes()
            changed.unlink()
            damaged = [directory / f"wallo-2025010{i}-073000.zip" for i in range(2, 9)]
            for path in damaged:
                path.write_bytes(data)
            # Una semana después sigue avisando y conserva la última buena.
            _, *result = create()
            self.assertEqual(result, [True, 1])
            self.assertTrue(good.exists())
            self.assertFalse(damaged[0].exists())
            self.assertEqual(len(list(directory.iterdir())), 8)
            # Quien lo revisa puede darlo por bueno. Después ya no avisa.
            self.assertEqual(create(True)[1:], (False, 1))
            self.assertFalse(good.exists())
            self.assertEqual(create()[1:], (False, 0))

    def test_damage_during_warning(self):
        """Lo que se daña con un aviso abierto no se oculta al reparar lo primero."""

        def create(day, order="", accept=False):
            p.sql(pg, "wallo", order)
            now = datetime(2025, 1, day, 7, 30, tzinfo=timezone.utc)
            with (
                patch.object(p, "datetime") as clock,
                patch("sys.stderr", new_callable=io.StringIO) as log,
            ):
                clock.now.return_value = now
                path = p.create(pg, directory, accept)
            manifest = read_zip(path)[2]
            days = [int(name[12:14]) for name in manifest["referencias"]]
            self.assertEqual(manifest["historial_cambiado"], bool(days))
            return days, re.findall(r"(\d+) movimientos .*-202501(\d+)", log.getvalue())

        first = "UPDATE transactions SET description='{}' WHERE id='{}';"
        with source() as pg, TemporaryDirectory() as tmp:
            directory = Path(tmp)
            damaged, other = (
                p.sql(pg, "wallo", "SELECT id FROM transactions WHERE amount<0;")
                .decode()
                .split()[:2]
            )
            pending = "UPDATE transactions SET status='PDNG' WHERE amount=10.05;"
            good = first.format("Bueno", damaged)
            self.assertEqual(create(1, pending + good), ([], []))
            # Durante el aviso entra un movimiento, se liquida un pendiente y a otro
            # le llega la referencia que no tenía.
            changes = f"""
                INSERT INTO transactions (account_id,user_id,amount,currency,date,
                description,credit_debit_indicator) SELECT account_id,user_id,33,
                currency,date,'Sexto','CRDT' FROM transactions WHERE id='{other}';
                UPDATE transactions SET status='BOOK',amount=11.05 WHERE amount=10.05;
                UPDATE transactions SET entry_reference='R1' WHERE id='{other}';
            """
            self.assertEqual(
                create(2, first.format("Malo", damaged) + changes), ([1], [("1", "01")])
            )
            # Se repara el primero y se dañan los tres que solo están en la segunda.
            damage = f"""
                UPDATE transactions SET amount=0,description=NULL WHERE amount=33;
                UPDATE transactions SET amount=1 WHERE amount=11.05;
                UPDATE transactions SET entry_reference=NULL WHERE id='{other}';
            """
            self.assertEqual(create(3, good + damage), ([1, 2], [("3", "02")]))
            # Ni una semana de copias marcadas borra las dos que hacen falta.
            data = (directory / "wallo-20250103-073000.zip").read_bytes()
            for day in range(4, 11):
                (directory / f"wallo-202501{day:02d}-073000.zip").write_bytes(data)
            self.assertEqual(create(11), ([1, 2], [("3", "02")]))
            names = {int(path.name[12:14]) for path in directory.iterdir()}
            self.assertEqual(names, {1, 2, *range(5, 12)})
            # Queda uno por reparar. Después el aviso se cierra solo.
            repair = f"""
                UPDATE transactions SET amount=33,description='Sexto' WHERE amount=0;
                UPDATE transactions SET entry_reference='R1' WHERE id='{other}';
            """
            self.assertEqual(create(12, repair), ([1, 2], [("1", "02")]))
            settled = "UPDATE transactions SET amount=11.05 WHERE amount=1;"
            self.assertEqual(create(13, settled), ([], []))
            self.assertEqual(create(14), ([], []))
            self.assertEqual(len(list(directory.iterdir())), 7)

    def test_sqlite_tamper(self):
        with TemporaryDirectory() as tmp, p.temporary_pg() as pg:
            work = Path(tmp)
            with zipfile.ZipFile(self.good) as z:
                files = {name: z.read(name) for name in p.FILES}
                manifest = json.loads(z.read("manifiesto.json"))
            path = work / "fake.sqlite"
            path.write_bytes(files["wallo.sqlite"])
            with closing(sqlite3.connect(path)) as db:
                db.execute("UPDATE transactions SET amount=printf('%.2f',amount*10)")
                db.execute("UPDATE users SET name='Otro'")
                db.commit()
                files["movimientos.csv"] = p.movements(db)
            files["wallo.sqlite"] = path.read_bytes()
            manifest["sha256"] = {k: p.digest(data) for k, data in files.items()}
            with zipfile.ZipFile(work / "fake", "w") as z:
                for k, data in files.items():
                    z.writestr(k, data)
                z.writestr("manifiesto.json", json.dumps(manifest))
            with self.assertRaisesRegex(p.Invalid, "sumas de SQLite"):
                p.verify(pg, work / "fake", work)

    def test_release(self):
        with TemporaryDirectory() as tmp:
            commit = p.run("git", "rev-parse", "HEAD").decode().strip()
            for _ in range(2):
                result = fix(commit, tmp)
                self.assertEqual(result.returncode, 0, result.stderr)
            folder = Path(result.stdout.decode().strip())
            with (
                patch.object(p, "ROOT", folder),
                patch("sys.stderr", new_callable=io.StringIO) as log,
            ):
                self.assertEqual(p.version("001"), (commit, True))
                self.assertFalse(log.getvalue())
                self.assertEqual(p.version("inexistente"), (commit, False))
                self.assertIn("migración", log.getvalue())

    def test_release_without_tool(self):
        with TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=x", "-c", "user.email=x"]
            p.run(*git, "init", "-q")
            p.run(*git, "commit", "-q", "--allow-empty", "-m", "x")
            commit = p.run(*git, "rev-parse", "HEAD").decode().strip()
            result = fix(commit, tmp, cwd=tmp)
            self.assertEqual(result.returncode, 1)
            self.assertIn("no contiene la herramienta", result.stderr.decode())
            self.assertFalse(result.stdout)
            self.assertFalse((Path(tmp) / "wallo-portatil").exists())

    def test_unknown_migration(self):
        """Con otro código la copia sale, pero nadie la da por verificada."""

        def check(path):
            with (
                patch("sys.argv", ["portatil", "comprobar", str(path)]),
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                try:
                    p.main()
                except p.Invalid as exc:
                    return output.getvalue(), str(exc)
            return output.getvalue(), None

        output, error = check(self.good)
        self.assertIn("Restauración comprobada", output)
        self.assertIsNone(error)
        with TemporaryDirectory() as tmp:
            # Un código sin la última migración, como 6f17bbd ante la de devoluciones.
            root = Path(tmp) / "codigo"
            versions = root / "Backend/alembic/versions"
            versions.mkdir(parents=True)
            (versions / "001_inicial.py").touch()
            (root / ".wallo-commit").write_text("0" * 40)
            private = Path(tmp) / "privado"
            with (
                patch.object(p, "ROOT", root),
                patch.object(primera, "PRIVATE", private),
                patch("sys.stdout", new_callable=io.StringIO),
                patch("sys.stderr", new_callable=io.StringIO) as log,
                self.assertRaisesRegex(SystemExit, "No verificada"),
            ):
                primera.first(self.pg)
            self.assertIn("Aviso: la migración", log.getvalue())
            self.assertFalse((private / "primera.json").exists())
            [path] = (private / "primera").iterdir()
            self.assertIs(read_zip(path)[2]["migracion_conocida"], False)
            output, error = check(path)
            self.assertNotIn("comprobada", output)
            self.assertIn("No verificada para restaurar", error)

    def test_empty(self):
        with source() as pg, TemporaryDirectory() as tmp:
            for table in ("transactions", "bank_accounts", "users"):
                p.sql(pg, "wallo", f"TRUNCATE {table} CASCADE;")
                with self.assertRaisesRegex(p.Invalid, "Origen vacío"):
                    p.create(pg, Path(tmp), True)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_snapshot(self):
        original_dump = p.dump

        def sync(*args):
            p.sql(self.pg, "wallo", "UPDATE transactions SET amount=amount+1;")
            return original_dump(*args)

        try:
            with patch.object(p, "dump", side_effect=sync):
                expected, data = p.source_copy(self.pg)
            with p.temporary_pg() as pg:
                p.restore(pg, "antes", data)
                self.assertEqual(
                    expected, p.summary(pg, "antes", p.schema(pg, "antes"))
                )
            # La misma copia completa, contrastada con una instantánea nueva, falla.
            with (
                patch.object(p, "dump", return_value=data),
                self.assertRaisesRegex(p.Invalid, "consulta al origen"),
            ):
                p.create(self.pg, self.folder)
        finally:
            p.sql(self.pg, "wallo", "UPDATE transactions SET amount=amount-1;")

    def test_interrupted_dump(self):
        data = p.dump(self.pg, "wallo", "wallo")
        with (
            patch.object(p, "dump", return_value=data[: len(data) // 2]),
            self.assertRaises(p.Invalid),
        ):
            p.create(self.pg, self.folder)

    def test_disk_full_and_interrupt(self):
        with (
            patch.object(p.os, "fsync", side_effect=OSError(28, "ENOSPC")),
            self.assertRaises(OSError),
        ):
            p.create(self.pg, self.folder)
        with (
            patch.object(p, "verify", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            p.create(self.pg, self.folder)

    def test_overlap_and_retention(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            old = [folder / f"wallo-2025010{i}-000000.zip" for i in range(1, 8)]
            for file in old:
                file.write_bytes(self.original)
            args = [
                sys.executable,
                "-m",
                "tools.copia.portatil",
                "crear",
                "--contenedor",
                self.pg,
                "--destino",
                tmp,
            ]
            with subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            ) as first:
                second = subprocess.run(
                    args, check=False, capture_output=True, timeout=60
                )
                errors = [first.communicate(timeout=60)[1], second.stderr]
                self.assertEqual(sorted([first.returncode, second.returncode]), [0, 1])
                self.assertIn(b"BlockingIOError", b"".join(errors))
            self.assertEqual(len(list(folder.iterdir())), 7)
            self.assertFalse(old[0].exists())
            for file in old[1:]:
                self.assertEqual(file.read_bytes(), self.original)

    def test_unreviewed(self):
        names = [
            "pin",
            "recovery_codes",
            "refresh",
            "signing_key",
            "webhook_url",
            "totp",
            "mfa_code",
            "clave",
            "cred",
            "jwt",
            "bearer",
            "private_pem",
            "verification_code",
            "magic_link",
            "salt",
            "api_credencial",
            "push_endpoint",
            "device_id",
            "valor",
        ]
        # Nombres que no delatan nada: solo los para el tipo.
        kinds = {
            "datos": "jsonb",
            "clave_binaria": "bytea",
            "enlace": "uuid",
            "codigo": "integer",
            "codigo_largo": "bigint",
            "codigo_corto": "smallint",
            "medida": "real",
            "origen": "inet",
            "equipo": "macaddr",
            "documento": "xml",
            "etiqueta": "name",
            "marcas": "bit varying",
            "duracion": "interval",
            "hora": "time",
            "lista": "text[]",
        }
        for name in names + list(kinds):
            kind = kinds.get(name, "text")
            p.sql(self.pg, "wallo", f"ALTER TABLE users ADD COLUMN {name} {kind};")
            try:
                with self.assertRaisesRegex(p.Invalid, "users." + name):
                    p.schema(self.pg, "wallo")
            finally:
                p.sql(self.pg, "wallo", f"ALTER TABLE users DROP COLUMN {name};")
        try:
            for key in ("access_token", "refresh"):
                p.sql(
                    self.pg,
                    "wallo",
                    f"""UPDATE broker_connections
                    SET empty_sections='[{{"{key}":"CANARIO"}}]';""",
                )
                with self.assertRaisesRegex(p.Invalid, "JSON"):
                    p.create(self.pg, self.folder)
        finally:
            p.sql(
                self.pg, "wallo", "UPDATE broker_connections SET empty_sections='[]';"
            )

    def test_previous_damage(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for i, data in enumerate((self.original, self.original[:-300], b""), 1):
                (directory / f"wallo-2025010{i}-073000.zip").write_bytes(data)
            (directory / "wallo-29990101-073000.zip").write_bytes(self.original)
            with (
                patch.object(p, "check_decrease", wraps=p.check_decrease) as compare,
                patch("sys.stderr", new_callable=io.StringIO) as log,
            ):
                self.assertTrue(p.create(self.pg, directory).is_file())
                compare.assert_called_once()
                self.assertEqual(log.getvalue().count("se omite"), 3)
                self.assertNotIn("No se puede comprobar", log.getvalue())

    def test_only_damaged_before(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "wallo-20250101-073000.zip").write_bytes(b"")
            with patch("sys.stderr", new_callable=io.StringIO) as log:
                p.create(self.pg, directory)
            self.assertIn("No se puede comprobar", log.getvalue())
        self.assertNotIn("No se puede comprobar", self.first_log)

    def test_secret_column(self):
        p.sql(self.pg, "wallo", "ALTER TABLE nueva ADD COLUMN api_key text;")
        try:
            with self.assertRaisesRegex(p.Invalid, "api_key"):
                p.create(self.pg, self.folder)
        finally:
            p.sql(self.pg, "wallo", "ALTER TABLE nueva DROP COLUMN api_key;")

    def test_fewer(self):
        for key in p.CRITICAL:
            with self.assertRaises(p.Invalid):
                p.check_decrease({key: 5}, {key: 4}, False)
        # Con su propia base: la de las demás pruebas no puede perder filas.
        with source() as pg, TemporaryDirectory() as tmp:
            folder = Path(tmp)
            first = folder / self.good.name
            first.write_bytes(self.original)
            p.sql(pg, "wallo", "DELETE FROM transactions WHERE amount>0;")
            with self.assertRaisesRegex(p.Invalid, "bajada"):
                p.create(pg, folder)
            self.assertEqual(list(folder.iterdir()), [first])
            self.assertTrue(p.create(pg, folder, True).is_file())
            self.assertEqual(first.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
