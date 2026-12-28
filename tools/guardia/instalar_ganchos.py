#!/usr/bin/env python3
"""T1.2 — Instalador de ganchos fuera del arbol de trabajo conservando los previos.

Nunca toca automaticamente repositorios compartidos: exige --hooks-dir explicito.
Si ya existe un gancho previo (pre-commit o pre-push), lo conserva como `<hook>.prev`, con
sus mismos permisos, y lo encadena antes de la guardia. Un gancho que no era ejecutable
estaba desactivado para Git, y lo sigue estando.

Si conservarlo exigiera pisar un `<hook>.prev` anterior, no modifica nada y lo indica: el
propietario decide cual de los dos conserva.
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys
import tempfile
from pathlib import Path

HOOK_MARKER = "# wallo-guardia: gancho instalado por tools/guardia/instalar_ganchos.py"

# La guardia se ejecuta desde su propia instalacion. Desde el repositorio revisado, Python
# cargaria antes el paquete `tools` que aportase ese mismo repositorio.
_COMMON = """#!/usr/bin/env bash
{marker}
set -euo pipefail
HOOK_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(git rev-parse --show-toplevel)"
guardia() {{
  (cd {tool_root} && exec {python_bin} -E -m tools.guardia.guard \\
    --repo "$REPO_ROOT" \\
    --provenance {provenance} \\
    --gitleaks-lock {gitleaks_lock} \\
    "$@" ${{GUARDIA_EXTRA_ARGS:-}}) </dev/null
}}
"""

PRE_COMMIT_TEMPLATE = _COMMON + """
if [ -x "$HOOK_DIR/pre-commit.prev" ]; then
  "$HOOK_DIR/pre-commit.prev" "$@"
fi
guardia --mode pre-commit
"""

PRE_PUSH_TEMPLATE = _COMMON + """
# Leer referencias propuestas desde stdin (formato standard de git pre-push)
UPDATES="$(cat)"
if [ -x "$HOOK_DIR/pre-push.prev" ]; then
  if [ -n "$UPDATES" ]; then
    "$HOOK_DIR/pre-push.prev" "$@" <<< "$UPDATES"
  else
    "$HOOK_DIR/pre-push.prev" "$@" </dev/null
  fi
fi
while read -r _local_ref local_sha _remote_ref remote_sha; do
  # Un identificador solo con ceros es un borrado (local) o una rama nueva (remoto).
  case "$local_sha" in *[!0]*) ;; *) continue ;; esac
  case "$remote_sha" in
    *[!0]*) guardia --mode pre-push --candidate "$local_sha" --base "$remote_sha" ;;
    *) guardia --mode pre-push --candidate "$local_sha" ;;
  esac
done <<< "$UPDATES"
"""

TEMPLATES = {"pre-commit": PRE_COMMIT_TEMPLATE, "pre-push": PRE_PUSH_TEMPLATE}


class HookCollisionError(Exception):
    """Hay dos ganchos ajenos que conservar y un solo nombre para guardarlos."""


def _is_ours(hook: Path) -> bool:
    if hook.is_symlink() or not hook.is_file():
        return False
    return HOOK_MARKER in hook.read_text(encoding="utf-8", errors="replace").splitlines()[:3]


def _write_hook(target: Path, content: str) -> None:
    """Sustituye el archivo de una vez, sin escribir a traves de un enlace simbolico."""
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_name, 0o755)
        os.replace(tmp_name, target)
    except BaseException:
        os.unlink(tmp_name)
        raise


def install_hooks(
    hooks_dir: Path,
    tool_root: Path,
    python_bin: str = "python3",
) -> dict[str, str]:
    guardia_dir = tool_root.resolve() / "tools" / "guardia"
    values = {
        "marker": HOOK_MARKER,
        "tool_root": shlex.quote(str(tool_root.resolve())),
        "python_bin": shlex.quote(python_bin),
        "provenance": shlex.quote(str(guardia_dir / "procedencia.json")),
        "gitleaks_lock": shlex.quote(str(guardia_dir / "gitleaks.lock.json")),
    }

    # Comprobar los dos ganchos antes de cambiar ninguno.
    to_preserve: list[Path] = []
    for name in TEMPLATES:
        target = hooks_dir / name
        if _is_ours(target):
            continue
        if os.path.lexists(target.with_name(f"{name}.prev")):
            raise HookCollisionError(
                f"Ya existe {name}.prev y no procede de esta instalacion. No se ha cambiado nada."
            )
        if os.path.lexists(target):
            to_preserve.append(target)

    hooks_dir.mkdir(parents=True, exist_ok=True)
    for target in to_preserve:
        target.rename(target.with_name(f"{target.name}.prev"))
    installed: dict[str, str] = {}
    for name, template in TEMPLATES.items():
        _write_hook(hooks_dir / name, template.format(**values))
        installed[name] = str(hooks_dir / name)
    return installed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Instala ganchos externos de guardia (T1.2).")
    parser.add_argument("--hooks-dir", required=True, help="Directorio externo de ganchos.")
    parser.add_argument("--tool-root", default=".", help="Raiz de instalacion revisada de Wallo.")
    parser.add_argument("--python", default="python3")
    args = parser.parse_args(argv)
    try:
        install_hooks(Path(args.hooks_dir), Path(args.tool_root), python_bin=args.python)
    except HookCollisionError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
