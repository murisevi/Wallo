#!/usr/bin/env python3
"""Pruebas de Compose, make, nginx, la CI y las entradas de las imágenes (T1.4, T2.2, T2.7, T3.8).

Leen los archivos y simulan lo que haría cada herramienta, sin Docker, sin red y sin
arrancar nada. No sustituyen a los ensayos con contenedores: comprueban lo que se puede
romper al editar un archivo sin que nadie lo note.

    make infra-test          (necesita PyYAML, que viene con las dependencias del backend)
"""

from __future__ import annotations

import ast
import fnmatch
import ipaddress
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[1]
NGINX = REPO / "nginx"

DEV = "docker-compose.yml"
PROD = "docker-compose.prod.yml"
DEMO = "docker-compose.demo.yml"

DB_PASSWORDS = {"POSTGRES_PASSWORD", "MIGRATION_DB_PASSWORD", "APP_DB_PASSWORD"}
APP_SECRETS = {
    "JWT_SECRET_KEY",
    "ENABLE_BANKING_APP_ID",
    "INVESTMENTS_ENCRYPTION_KEY",
    "MERCHANT_MODEL_API_KEY",
    "TIINGO_API_TOKEN",
}
OTHER_SECRETS = {"DEV_POSTGRES_PASSWORD", "PGADMIN_DEFAULT_PASSWORD"}
PROD_REQUIRED = DB_PASSWORDS | {"WALLO_TLS_CERTS_DIR"}

# Ajustes de app/config.py que .env no puede cambiar en los contenedores: o los fija Compose
# con otro valor, o solo sirven para la demo y las pruebas, o debilitarían una protección.
FIXED_SETTINGS = {
    "DATABASE_URL",
    "REDIS_URL",
    "TRUSTED_PROXY_IPS",
    "ALLOW_REGISTRATION",
    "WALLO_ISOLATED_DEMO",
    "EXCHANGE_RATES_MODE",
    "ENFORCE_PASSWORD_POLICY",
    "AUTH_RATE_LIMIT_ENABLED",
    "AUTH_RATE_LIMIT_MAX_ATTEMPTS",
    "AUTH_RATE_LIMIT_WINDOW_SECONDS",
    "EMAIL_VERIFICATION_ENABLED",
    "NEXT_PUBLIC_API_URL",
}


# ── Lo que haría Compose ──────────────────────────────────────────────────────


class MissingVariable(Exception):
    pass


def interpolate(text: str, env: dict[str, str]) -> str:
    """Sustituye ${VAR}, ${VAR:-valor} y ${VAR:?error}, también unas dentro de otras."""
    out: list[str] = []
    i = 0
    while i < len(text):
        if text.startswith("$$", i):
            out.append("$")
            i += 2
        elif text.startswith("${", i):
            depth, end = 1, i + 2
            while depth:
                if text.startswith("${", end):
                    depth += 1
                    end += 1
                elif text[end] == "}":
                    depth -= 1
                end += 1
            name, operator, rest = re.fullmatch(
                r"(\w+)(?:(:-|:\?)(.*))?", text[i + 2 : end - 1], re.DOTALL
            ).groups()
            value = env.get(name, "")
            if not value and operator == ":?":
                raise MissingVariable(name)
            if not value and operator == ":-":
                value = interpolate(rest, env)
            out.append(value)
            i = end
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def load(name: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    env = env or {}

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [walk(value) for value in node]
        return interpolate(node, env) if isinstance(node, str) else node

    config = walk(yaml.safe_load((REPO / name).read_text(encoding="utf-8")))
    for service in config["services"].values():
        # Una variable sin valor se toma de .env y, si tampoco está ahí, no se pasa.
        service["environment"] = {
            key: env[key] if value is None else str(value)
            for key, value in (service.get("environment") or {}).items()
            if value is not None or key in env
        }
        networks = service.get("networks") or {}
        if isinstance(networks, list):
            networks = dict.fromkeys(networks)
        service["networks"] = networks
    return config


def markers() -> dict[str, str]:
    """Un valor reconocible para cada variable que alguien podría tener en su .env."""
    names = set(PROD_REQUIRED | APP_SECRETS | OTHER_SECRETS)
    names |= {"DATABASE_URL", "REDIS_URL", "TRUSTED_PROXY_IPS", "JWT_SECRET_KEY_FILE"}
    return {name: f"marker-{name}-end" for name in names}


def found_in(node: Any, env: dict[str, str]) -> set[str]:
    text = repr(node)
    return {name for name, value in env.items() if value in text}


def has_way_out(network: dict[str, Any] | None) -> bool:
    network = network or {}
    options = network.get("driver_opts") or {}
    masquerade = options.get("com.docker.network.bridge.enable_ip_masquerade", "true")
    return not network.get("internal") and str(masquerade).lower() != "false"


class ComposeTests(unittest.TestCase):
    def test_no_service_receives_a_whole_env_file(self) -> None:
        for name in (DEV, PROD, DEMO):
            for service, config in load(name, markers())["services"].items():
                self.assertNotIn("env_file", config, f"{name}: {service}")

    def test_development_starts_without_any_variable(self) -> None:
        # Compose rechaza el archivo entero si falta una sola variable obligatoria,
        # aunque sea la de un servicio opcional como pgAdmin.
        services = load(DEV)["services"]
        self.assertEqual(services["pgadmin"]["profiles"], ["tools"])
        self.assertEqual(
            services["pgadmin"]["environment"]["PGADMIN_DEFAULT_PASSWORD"], ""
        )

    def test_containers_never_use_the_addresses_of_the_host(self) -> None:
        env = markers()
        for name in (DEV, PROD, DEMO):
            services = load(name, env)["services"]
            for service in ("migrate", "backend"):
                url = services[service]["environment"]["DATABASE_URL"]
                self.assertIn("@db:5432/", url, f"{name}: {service}")
            self.assertEqual(
                services["backend"]["environment"]["REDIS_URL"], "redis://redis:6379/0"
            )

    def test_each_secret_reaches_only_its_services(self) -> None:
        env = markers()
        expected = {
            PROD: {
                "db": {"POSTGRES_PASSWORD"},
                "roles": DB_PASSWORDS,
                "migrate": {"MIGRATION_DB_PASSWORD"},
                "backend": {"APP_DB_PASSWORD", "JWT_SECRET_KEY_FILE", *APP_SECRETS},
                # Una ruta del equipo, no un secreto.
                "nginx": {"WALLO_TLS_CERTS_DIR"},
            },
            DEV: {
                "db": {"DEV_POSTGRES_PASSWORD"},
                "migrate": {"DEV_POSTGRES_PASSWORD"},
                "backend": {
                    "DEV_POSTGRES_PASSWORD",
                    "JWT_SECRET_KEY_FILE",
                    *APP_SECRETS,
                },
                "pgadmin": {"PGADMIN_DEFAULT_PASSWORD"},
            },
            DEMO: {},
        }
        for name, by_service in expected.items():
            for service, config in load(name, env)["services"].items():
                with self.subTest(file=name, service=service):
                    self.assertEqual(
                        found_in(config, env), by_service.get(service, set())
                    )
                    # Los argumentos los ve cualquier usuario del equipo.
                    visible = [config.get("command"), config.get("entrypoint")]
                    self.assertEqual(found_in(visible, env), set())

    def test_production_requires_its_own_variables(self) -> None:
        env = markers()
        load(PROD, env)
        for name in PROD_REQUIRED:
            for value in (None, ""):
                broken = {key: val for key, val in env.items() if key != name}
                if value is not None:
                    broken[name] = value
                with self.subTest(name=name, value=value):
                    with self.assertRaises(MissingVariable):
                        load(PROD, broken)

    def test_production_uses_a_different_role_for_each_step(self) -> None:
        services = load(PROD, markers())["services"]
        user = re.compile(r"postgresql\+asyncpg://(\w+):")
        roles = {
            name: user.match(services[name]["environment"]["DATABASE_URL"]).group(1)
            for name in ("migrate", "backend")
        }
        self.assertEqual(roles, {"migrate": "wallo_migrator", "backend": "wallo_app"})
        self.assertEqual(services["roles"]["environment"]["PGUSER"], "wallo")
        done = {"condition": "service_completed_successfully"}
        self.assertEqual(services["migrate"]["depends_on"]["roles"], done)
        self.assertEqual(services["backend"]["depends_on"]["migrate"], done)

    def test_only_the_backend_of_production_has_a_way_out(self) -> None:
        for name, allowed in ((DEMO, set()), (PROD, {"backend"})):
            config = load(name, markers())
            with_way_out = {
                service
                for service, values in config["services"].items()
                if any(
                    has_way_out(config["networks"][net]) for net in values["networks"]
                )
            }
            self.assertEqual(with_way_out, allowed, name)
            for service, values in config["services"].items():
                # Sin redes declaradas, Compose usa la suya, que sí tiene salida.
                self.assertTrue(values["networks"], f"{name}: {service}")

    def test_published_ports_work_and_stay_on_this_machine(self) -> None:
        for name in (DEV, PROD, DEMO):
            config = load(name, markers())
            for service, values in config["services"].items():
                for port in values.get("ports") or []:
                    with self.subTest(file=name, service=service):
                        self.assertTrue(str(port).startswith("127.0.0.1:"))
                        # Docker no publica puertos si todas las redes son internas.
                        self.assertTrue(
                            any(
                                not (config["networks"][net] or {}).get("internal")
                                for net in values["networks"]
                            )
                        )
                        if name != DEV:
                            self.assertEqual(service, "nginx")

    def test_only_the_address_of_nginx_is_trusted(self) -> None:
        cases = (
            (DEV, "proxy", "WALLO_DEV_PROXY_NET"),
            (PROD, "proxy", "WALLO_PROD_PROXY_NET"),
            (DEMO, "demo_proxy", "WALLO_DEMO_PROXY_NET"),
        )
        subnets = []
        for name, network, variable in cases:
            for env in (markers(), {**markers(), variable: "10.99.8"}):
                with self.subTest(file=name, network=env.get(variable)):
                    config = load(name, env)
                    ipam = config["networks"][network]["ipam"]["config"][0]
                    nginx = config["services"]["nginx"]["networks"][network][
                        "ipv4_address"
                    ]
                    address = ipaddress.ip_address(nginx)
                    subnet = ipaddress.ip_network(ipam["subnet"])
                    self.assertIn(address, subnet)
                    # Si no, otro contenedor podría recibir la dirección de nginx.
                    self.assertNotIn(address, ipaddress.ip_network(ipam["ip_range"]))
                    self.assertNotEqual(nginx, ipam["gateway"])
                    backend = config["services"]["backend"]
                    self.assertIn(network, backend["networks"])
                    trusted = backend["environment"]["TRUSTED_PROXY_IPS"]
                    self.assertEqual(trusted, nginx)
                    self.assertEqual(
                        backend["environment"].get("FORWARDED_ALLOW_IPS", nginx), nginx
                    )
            subnets.append(
                load(name, markers())["networks"][network]["ipam"]["config"][0]
            )
        self.assertEqual(len({subnet["subnet"] for subnet in subnets}), len(cases))
        dockerfile = (REPO / "Backend/Dockerfile").read_text(encoding="utf-8")
        self.assertNotIn("--forwarded-allow-ips", dockerfile)

    def test_tls_modes(self) -> None:
        nginx = {
            name: load(name, markers())["services"]["nginx"]
            for name in (DEV, PROD, DEMO)
        }
        self.assertEqual(nginx[PROD]["environment"]["WALLO_TLS_MODE"], "required")
        self.assertNotIn("WALLO_CSP_MODE", nginx[PROD]["environment"])
        self.assertNotIn("WALLO_CSP_MODE", nginx[DEMO]["environment"])
        (mount,) = nginx[PROD]["volumes"]
        self.assertTrue(mount["read_only"])
        self.assertFalse(mount["bind"]["create_host_path"])
        for name in (DEV, DEMO):
            self.assertEqual(nginx[name]["environment"]["WALLO_TLS_MODE"], "ephemeral")
            self.assertNotIn("volumes", nginx[name])

    def test_every_setting_of_the_app_can_reach_the_containers(self) -> None:
        # Sin env_file, un ajuste nuevo que no esté en las listas se ignoraría en silencio.
        tree = ast.parse((REPO / "Backend/app/config.py").read_text(encoding="utf-8"))
        (settings,) = (
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "Settings"
        )
        names = {
            node.target.id.upper()
            for node in settings.body
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
        }
        for name in (DEV, PROD):
            raw = yaml.safe_load((REPO / name).read_text(encoding="utf-8"))
            passed = raw["services"]["backend"]["environment"]
            self.assertEqual(names - set(passed) - FIXED_SETTINGS, set(), name)

    def test_the_template_explains_every_required_variable(self) -> None:
        template = (REPO / ".env.example").read_text(encoding="utf-8")
        values = dict(re.findall(r"^([A-Z_]+)=(.*)$", template, re.MULTILINE))
        for name in PROD_REQUIRED | {"PGADMIN_DEFAULT_PASSWORD", "JWT_SECRET_KEY"}:
            self.assertEqual(values.get(name), "", name)
        self.assertNotIn("/", values["TRUSTED_PROXY_IPS"])


# ── make ──────────────────────────────────────────────────────────────────────


@unittest.skipUnless(shutil.which("make"), "make no está instalado")
class MakeTests(unittest.TestCase):
    def make(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        clean = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", "LC_ALL": "C"}
        return subprocess.run(
            ["make", "--no-print-directory", *args],
            cwd=REPO,
            env={**clean, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_the_demo_ignores_the_terminal_and_dotenv(self) -> None:
        for target in ("demo", "demo-down", "demo-reset"):
            result = self.make("-n", target, COMPOSE_PROJECT_NAME="wallo-prod")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('--env-file /dev/null -p "wallo-demo"', result.stdout)

    def test_stopping_does_not_delete(self) -> None:
        deletes = re.compile(r"\s(-v|--volumes)\b")
        for target in ("down", "demo-down", "prod-down"):
            self.assertIsNone(deletes.search(self.make("-n", target).stdout), target)
        self.assertRegex(self.make("-n", "demo-reset").stdout, deletes)

    def test_the_demo_cannot_touch_another_project(self) -> None:
        for project in ("wallo-prod", "wallo", "", "wallo-demonio", "wallo-demo wallo"):
            for target in ("demo", "demo-down", "demo-reset"):
                result = self.make("-n", target, f"DEMO_PROJECT={project}")
                self.assertNotEqual(result.returncode, 0, project)
                self.assertNotIn("docker", result.stdout, project)
        second = self.make("-n", "demo", "DEMO_PROJECT=wallo-demo-2")
        self.assertIn('-p "wallo-demo-2"', second.stdout)

    def test_production_has_a_fixed_project(self) -> None:
        for target in ("prod-up", "prod-down", "prod-ps"):
            self.assertIn(" -p wallo-prod ", self.make("-n", target).stdout)

    def test_migrations_use_their_own_service(self) -> None:
        output = self.make("-n", "migrate").stdout
        self.assertRegex(output, r"compose run --rm --build migrate\b")
        self.assertNotIn("backend", output)

    def test_the_backup_url_only_travels_in_the_environment(self) -> None:
        secret = "postgresql://demo:pa$$w0rd-marker@db/wallo"
        paths = ("BACKUP_OUT=/tmp/with space/out", "BACKUP_KEY=/tmp/key")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log"
            python = Path(tmp) / "python"
            python.write_text(
                '#!/bin/sh\n[ "$1" = -c ] && exit 0\n'
                f'printf "%s\\n" "$@" > "{log}"\n'
                f'printf "url=%s\\n" "$BACKUP_DB_URL" >> "{log}"\n'
            )
            python.chmod(0o755)
            result = self.make(
                "copia", f"PYTHON={python}", *paths, BACKUP_DB_URL=secret
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            *arguments, url = log.read_text().splitlines()
            self.assertEqual(
                arguments,
                ["-m", "tools.copia.copia", "backup"]
                + ["--output", "/tmp/with space/out", "--key", "/tmp/key"],
            )
            self.assertEqual(url, f"url={secret}")
            self.assertNotIn("marker", result.stdout + result.stderr)

            log.unlink()
            for extra in ([], [f"BACKUP_DB_URL={secret}"]):
                result = self.make("copia", f"PYTHON={python}", *paths, *extra)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("marker", result.stdout + result.stderr)
                self.assertFalse(log.exists())


# ── nginx ─────────────────────────────────────────────────────────────────────


def blocks(conf: str, header: str) -> list[str]:
    """Contenido de cada bloque cuyo inicio coincide, sin comentarios."""
    conf = re.sub(r"(?m)^\s*#.*$", "", conf)
    found = []
    for match in re.finditer(header + r"[^{;]*\{", conf):
        depth, end = 1, match.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(conf[end], 0)
            end += 1
        found.append(conf[match.end() : end - 1])
    return found


class NginxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conf = (NGINX / "nginx.conf").read_text(encoding="utf-8")

    def test_every_answer_has_the_security_headers(self) -> None:
        include = "include /etc/nginx/security_headers.conf;"
        (server,) = blocks(self.conf, r"\bserver\s")
        locations = blocks(server, r"\blocation\s")
        self.assertGreaterEqual(len(locations), 3)
        for body in [server.split("location", 1)[0], *locations]:
            self.assertIn(include, body)
        headers = (NGINX / "security_headers.conf").read_text(encoding="utf-8")
        for line in re.findall(r"(?m)^add_header .*$", headers):
            self.assertTrue(line.endswith(" always;"), line)

    def test_logs_have_no_parameters(self) -> None:
        (http,) = blocks(self.conf, r"\bhttp\s")
        (log_format,) = re.findall(r"log_format\s[^;]+;", http)
        private = (
            r"\$(request\b|request_uri|args|query_string|arg_|http_|cookie_|is_args)"
        )
        self.assertNotRegex(log_format, private)
        # nginx escribe la petición completa en los errores de cada petición, y los hay
        # desde "error" hasta "alert".
        self.assertEqual(re.findall(r"error_log\s+(.+);", http), ["/dev/stderr emerg"])
        self.assertNotIn("access_log", " ".join(blocks(http, r"\bserver\s")))

    def test_reading_who_the_user_is_has_no_limit(self) -> None:
        (limit,) = blocks(self.conf, r"\bmap \$request_method \$auth_limit_key\s")
        self.assertRegex(limit, r"default\s+\$binary_remote_addr;")
        self.assertEqual(
            set(re.findall(r"(\w+)\s+'';", limit)), {"GET", "HEAD", "OPTIONS"}
        )

    def test_the_development_policy_only_adds_what_next_dev_needs(self) -> None:
        def policy(name: str) -> dict[str, set[str]]:
            text = (NGINX / name).read_text(encoding="utf-8")
            (value,) = re.findall(r'default "([^"]+)";', text)
            directives = (part.split() for part in value.split(";") if part.strip())
            return {key: set(values) for key, *values in directives}

        strict, dev = policy("csp_strict.conf"), policy("csp_dev.conf")
        self.assertEqual(strict["connect-src"], {"'self'"})
        self.assertEqual(strict["frame-ancestors"], {"'none'"})
        self.assertNotIn("'unsafe-eval'", strict["script-src"])
        self.assertEqual(dev.keys(), strict.keys())
        added = {key: dev[key] - strict[key] for key in dev if dev[key] != strict[key]}
        self.assertEqual(
            added, {"script-src": {"'unsafe-eval'"}, "connect-src": {"ws:", "wss:"}}
        )

    def test_the_image_has_every_file_and_no_key(self) -> None:
        dockerfile = (NGINX / "Dockerfile").read_text(encoding="utf-8")
        for name in re.findall(
            r"/(?:etc/nginx|run/nginx-certs)/(\w+\.conf)", self.conf
        ):
            self.assertIn(name.replace("csp.conf", "csp_strict.conf"), dockerfile)
        self.assertNotIn("openssl req", dockerfile)


@unittest.skipUnless(shutil.which("openssl"), "openssl no está instalado")
class EntrypointTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.certs = self.tmp / "certs"
        self.run_dir = self.tmp / "run"
        self.certs.mkdir()
        script = (NGINX / "entrypoint.sh").read_text(encoding="utf-8")
        for old, new in (
            ("MOUNTED_DIR=/etc/nginx/certs", f"MOUNTED_DIR={self.certs}"),
            ("RUN_DIR=/run/nginx-certs", f"RUN_DIR={self.run_dir}"),
        ):
            self.assertEqual(script.count(old), 1)
            script = script.replace(old, new)
        self.script = self.tmp / "entrypoint.sh"
        self.script.write_text(script)
        fake = self.tmp / "bin" / "nginx"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\necho started\n")
        fake.chmod(0o755)

    def start(self, **env: str) -> subprocess.CompletedProcess[str]:
        path = f"{self.tmp / 'bin'}:{os.environ['PATH']}"
        return subprocess.run(
            ["sh", str(self.script)],
            env={"PATH": path, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_refused(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("started", result.stdout)
        self.assertIn("wallo-nginx:", result.stderr)

    def mount(self, *names: str) -> None:
        for name in names:
            (self.certs / name).write_text("synthetic")

    def test_production_does_not_start_without_its_certificate(self) -> None:
        self.assert_refused(self.start(WALLO_TLS_MODE="required"))
        self.mount("localhost.crt")
        self.assert_refused(self.start(WALLO_TLS_MODE="required"))
        (self.certs / "localhost.key").touch()
        self.assert_refused(self.start(WALLO_TLS_MODE="required"))
        self.assertFalse((self.run_dir / "server.key").exists())

    def test_production_uses_the_mounted_certificate(self) -> None:
        self.mount("localhost.crt", "localhost.key")
        result = self.start(WALLO_TLS_MODE="required")
        self.assertEqual((result.returncode, result.stdout), (0, "started\n"))
        self.assertEqual(
            (self.run_dir / "server.key").resolve(),
            (self.certs / "localhost.key").resolve(),
        )
        self.assertEqual(
            os.readlink(self.run_dir / "csp.conf"), "/etc/nginx/csp_strict.conf"
        )

    def test_development_makes_a_private_temporary_certificate(self) -> None:
        for _ in range(2):  # También al reiniciar el mismo contenedor.
            result = self.start(WALLO_TLS_MODE="ephemeral", WALLO_CSP_MODE="dev")
            self.assertEqual((result.returncode, result.stdout), (0, "started\n"))
        key = self.run_dir / "server.key"
        self.assertIn("PRIVATE", key.read_text())
        self.assertEqual(key.stat().st_mode & 0o077, 0)
        self.assertEqual(
            os.readlink(self.run_dir / "csp.conf"), "/etc/nginx/csp_dev.conf"
        )

    def test_half_a_certificate_is_an_error_in_development_too(self) -> None:
        self.mount("localhost.key")
        self.assert_refused(self.start())

    def test_unknown_modes_are_refused(self) -> None:
        self.assert_refused(self.start(WALLO_TLS_MODE="off"))
        self.assert_refused(self.start(WALLO_CSP_MODE="none"))


# ── Entradas de las imágenes ──────────────────────────────────────────────────


def docker_ignores(ignore_file: Path, path: str) -> bool:
    """Reglas de .dockerignore: gana la última que coincide con la ruta o su carpeta."""
    ignored = False
    parts = path.split("/")
    candidates = ["/".join(parts[: n + 1]) for n in range(len(parts))]
    for line in ignore_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = line.lstrip("!").strip("/")
        regex = ""
        i = 0
        while i < len(pattern):
            if pattern.startswith("**/", i):
                regex, i = regex + "(?:.*/)?", i + 3
            elif pattern[i] == "*":
                regex, i = regex + "[^/]*", i + 1
            elif pattern[i] == "[":
                end = pattern.index("]", i) + 1
                regex, i = regex + pattern[i:end], end
            else:
                regex, i = regex + re.escape(pattern[i]), i + 1
        if any(re.fullmatch(regex, candidate) for candidate in candidates):
            ignored = not negated
    return ignored


class ImageInputTests(unittest.TestCase):
    def tracked(self, folder: str) -> list[str]:
        root = REPO / folder
        skip = {"__pycache__", "node_modules", ".next", ".venv"}
        return [
            str(path.relative_to(root))
            for path in root.rglob("*")
            if path.is_file() and not skip & set(path.relative_to(root).parts)
        ]

    def test_backend_inputs(self) -> None:
        ignore = REPO / "Backend/.dockerignore"
        needed = [
            path
            for path in self.tracked("Backend")
            if path.startswith(("app/", "alembic/", "scripts/"))
            and path.endswith(".py")
        ]
        needed += ["requirements.txt", "constraints.txt", "alembic.ini"]
        needed += ["alembic/script.py.mako"]
        for path in needed:
            self.assertFalse(docker_ignores(ignore, path), path)
        for path in (
            ".env", ".env.local", "app/.env", "app/.env.prod", "keys/private.pem",
            "app/x.pem", "app/keys/a.txt", "scripts/tls.key", "scripts/init_db_roles.sql",
            "scripts/copy.dump", "app/debug.log", "data/diagnostico_x.csv",
            "data/models/model.joblib", "data/export.csv", "backups/a.age",
            "exports/a.csv", "tests/conftest.py", ".venv/bin/python", "note.txt",
            "app/__pycache__/main.cpython-312.pyc", "docs/plan.md",
        ):  # fmt: skip
            self.assertTrue(docker_ignores(ignore, path), path)

    def test_frontend_inputs(self) -> None:
        ignore = REPO / "frontend/.dockerignore"
        needed = [
            p for p in self.tracked("frontend") if p.startswith(("src/", "public/"))
        ]
        needed += [
            "package.json",
            "package-lock.json",
            "next.config.ts",
            "tsconfig.json",
        ]
        needed += ["postcss.config.mjs"]
        for path in needed:
            self.assertFalse(docker_ignores(ignore, path), path)
        for path in (
            ".env.local", "src/.env", "src/tls.pem", "node_modules/next/package.json",
            ".next/server/app.js", "tests/browser.ts", "public/copy.sql", "export.csv",
            "README.md",
        ):  # fmt: skip
            self.assertTrue(docker_ignores(ignore, path), path)

    def test_the_backend_image_names_what_it_copies(self) -> None:
        dockerfile = (REPO / "Backend/Dockerfile").read_text(encoding="utf-8")
        sources = {
            source.rstrip("/")
            for line in re.findall(r"(?m)^COPY (.+)$", dockerfile)
            for source in line.split()[:-1]
        }
        self.assertEqual(
            sources,
            {"requirements.txt", "constraints.txt", "alembic.ini"}
            | {"alembic", "app", "scripts"},
        )

    def test_watch_only_syncs_what_the_images_contain(self) -> None:
        services = load(DEV)["services"]
        for service, context in (("backend", "Backend"), ("frontend", "frontend")):
            ignore = REPO / context / ".dockerignore"
            for rule in services[service]["develop"]["watch"]:
                path = Path(rule["path"]).relative_to(context).as_posix()
                self.assertNotEqual(path, ".")
                # Una carpeta entra si entra su contenido.
                self.assertFalse(docker_ignores(ignore, path), path)
                if rule["action"] == "sync":
                    self.assertEqual(rule["target"], f"/app/{path}")


# ── Base de datos ─────────────────────────────────────────────────────────────


class DatabaseScriptTests(unittest.TestCase):
    def test_role_passwords_only_come_from_the_environment(self) -> None:
        sql = (REPO / "Backend/scripts/init_db_roles.sql").read_text(encoding="utf-8")
        code = re.sub(r"(?m)^--.*$", "", sql)
        self.assertEqual(
            set(re.findall(r"\\getenv \w+ (\w+)", code)),
            {"MIGRATION_DB_PASSWORD", "APP_DB_PASSWORD"},
        )
        # psql no sustituye variables dentro de $$...$$: el servidor vería ":nombre".
        for body in re.findall(r"\$\$(.*?)\$\$", code, re.DOTALL):
            self.assertNotRegex(body, r":['\"]?\w+['\"]?(?!:)")
        self.assertLess(
            code.index("log_min_error_statement"), code.index(":'app_password'")
        )
        for role in ("wallo_migrator", "wallo_app"):
            self.assertRegex(code, rf"ALTER ROLE {role} WITH LOGIN NOSUPERUSER")

    def test_the_seed_only_accepts_the_database_of_the_demo(self) -> None:
        try:
            from sqlalchemy.engine import make_url
            from sqlalchemy.exc import ArgumentError
        except ImportError:
            self.skipTest("Sin SQLAlchemy no se puede leer la URL como la aplicación")

        class Settings:
            wallo_isolated_demo = True
            investments_encryption_key = "synthetic"
            database_url = ""

            def validate_demo_isolation(self) -> None:
                pass

        # Solo la comprobación: el resto del módulo necesita la aplicación entera.
        source = (REPO / "Backend/scripts/seed_demo.py").read_text(encoding="utf-8")
        wanted = [
            node
            for node in ast.parse(source).body
            if (isinstance(node, ast.FunctionDef) and node.name == "check_target")
            or (isinstance(node, ast.Assign) and node.targets[0].id.startswith("DEMO_"))
        ]
        settings = Settings()
        scope = {
            "settings": settings,
            "make_url": make_url,
            "ArgumentError": ArgumentError,
        }
        exec(compile(ast.Module(wanted, []), "seed_demo", "exec"), scope)
        check = scope["check_target"]

        demo = load(DEMO)["services"]["seed"]["environment"]["DATABASE_URL"]
        settings.database_url = demo
        check()
        for url in (
            demo.replace("@db:", "@localhost:"),
            demo.replace("@db:", "@demo.example.com:"),
            demo.replace("/wallo_demo", "/wallo"),
            demo.replace("/wallo_demo", "/wallo_demo_copy"),
            demo.replace("//wallo_demo:", "//wallo:"),
            f"{demo}?host=demo.example.com",
            f"{demo}?database=wallo",
            "sqlite+aiosqlite:///wallo_demo",
            "not a url",
            "",
        ):
            settings.database_url = url
            with self.subTest(url=url), self.assertRaises(SystemExit) as refused:
                check()
            self.assertNotIn("://", str(refused.exception))
        settings.database_url = demo
        for field in ("wallo_isolated_demo", "investments_encryption_key"):
            with self.subTest(field=field):
                setattr(settings, field, "")
                with self.assertRaises(SystemExit):
                    check()
                setattr(settings, field, "synthetic")


def files_of_group(arguments: str) -> set[str]:
    """Archivos de pruebas que recogería pytest en Backend/ con esos argumentos."""
    backend = REPO / "Backend"
    chosen: set[str] = set()
    ignored: list[str] = []
    for argument in arguments.split():
        if argument.startswith(("--ignore=", "--ignore-glob=")):
            pattern = argument.split("=", 1)[1]
            ignored.append(pattern + "*" if pattern.endswith("/") else pattern)
            continue
        # Nada de -k, -m, --deselect ni pruebas sueltas: un archivo va siempre entero
        if argument.startswith("-") or "::" in argument:
            raise ValueError(f"Argumento que puede quitar pruebas: {argument}")
        paths = list(backend.glob(argument))
        if not paths:
            raise ValueError(f"No hay nada en {argument}")
        for path in paths:
            files = path.rglob("*.py") if path.is_dir() else [path]
            chosen |= {
                file.relative_to(backend).as_posix()
                for file in files
                if file.name.startswith("test_") or file.name.endswith("_test.py")
            }
    return {
        file
        for file in chosen
        if not any(fnmatch.fnmatchcase(file, pattern) for pattern in ignored)
    }


class CiTests(unittest.TestCase):
    """La CI reparte las pruebas del backend en grupos: entre todos, la suite entera."""

    def test_every_test_file_is_in_exactly_one_group(self) -> None:
        workflow = yaml.safe_load(
            (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
        job = workflow["jobs"]["backend"]
        steps = [step for step in job["steps"] if "pytest" in step.get("run", "")]
        # Sin "if" ni "continue-on-error", y con los argumentos del grupo tal cual
        self.assertEqual(steps, [{"run": "python -m pytest ${{ matrix.tests }}"}])
        self.assertEqual(list(job["strategy"]["matrix"]), ["include"])

        found: list[str] = []
        for group in job["strategy"]["matrix"]["include"]:
            files = files_of_group(group["tests"])
            self.assertTrue(files, group["group"])
            found += files
        self.assertEqual(sorted(found), sorted(files_of_group("tests/")))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    unittest.main()
