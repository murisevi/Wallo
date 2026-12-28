#!/usr/bin/env python3
"""T1.5 — Inventario por recuentos y aislamiento seguro de restos locales.

Principios (H-04, P6):
- Inventario por recuentos y referencias opacas, sin divulgar rutas privadas ni datos.
- Identifica copias renombradas con el mismo contenido aunque desaparezca la ruta original,
  evaluando blobs directamente por su contenido (lista HMAC + detectores genericos).
- Clasifica que objetos podrian viajar con el candidato y que ramas legitimas dependen de ellos.
- Un binario no puede darse por limpio: se busca en su contenido lo que sea legible y, si su
  huella no esta autorizada en procedencia.json, cuenta como pendiente de revision.
- Separa explicitamente 'aislado' (copia de publicacion limpia sin objetos alcanzables)
  de 'eliminado' (purga fisica irreversible, nunca automatica).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from tools.guardia.cargar_nombres import PrivateListMatcher, load_and_verify_private_list
from tools.guardia.guard import (
    ControlError,
    load_provenance,
    opaque_ref,
    resolve_commit,
    run_git,
    scan_private_list,
    scan_text_generic,
    sha256_bytes,
)

UNREVIEWED_BINARY = "binario_sin_procedencia"


def _all_blob_oids(repo: Path) -> list[str]:
    """Todos los contenidos del almacen, tambien los que ninguna referencia alcanza."""
    out = run_git(
        repo, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)"
    )
    return sorted(
        line[5:] for line in out.decode("ascii").splitlines() if line.startswith("blob ")
    )


def _blob_paths(repo: Path) -> dict[str, str]:
    """Una ruta conocida por objeto alcanzable, para aplicar autorizaciones por ruta y valor."""
    paths: dict[str, str] = {}
    for line in run_git(repo, "rev-list", "--all", "--objects").splitlines():
        oid, _, path = line.partition(b" ")
        if path:
            paths[oid.decode("ascii")] = path.decode("utf-8", errors="surrogateescape")
    return paths


def _reachable_objects(repo: Path, rev: str) -> set[str]:
    out = run_git(repo, "rev-list", "--objects", "--no-object-names", rev, "--")
    return set(out.decode("ascii").split())


def _readable_texts(data: bytes) -> tuple[list[str], bool]:
    """Textos que se pueden buscar en un contenido y si este es binario."""
    if b"\x00" not in data:
        try:
            return [data.decode("utf-8")], False
        except UnicodeDecodeError:
            pass
    # Sin los bytes nulos, el texto en UTF-16 de un binario tambien queda legible.
    compact = data.replace(b"\x00", b"")
    return [compact.decode("utf-8", errors="replace"), compact.decode("latin-1")], True


def inventory_repository(
    repo: Path,
    candidate: str,
    provenance_path: Path,
    private_list_path: Path | None = None,
    private_key_path: Path | None = None,
) -> dict[str, Any]:
    """Inventaria referencias, objetos y dependencia de ramas legitimas por recuentos."""
    provenance = load_provenance(provenance_path)
    matcher: PrivateListMatcher | None = None
    if private_list_path and private_key_path:
        matcher = load_and_verify_private_list(private_list_path, private_key_path)

    refs_raw = run_git(repo, "for-each-ref", "--format=%(refname) %(objectname)").decode(
        "utf-8", errors="replace"
    )
    refs = [line.split(" ", 1) for line in refs_raw.splitlines() if " " in line]
    t3_refs = [r for r, _ in refs if r.startswith("refs/t3/")]
    stash_refs = [r for r, _ in refs if r == "refs/stash"]
    branch_refs = [(r, oid) for r, oid in refs if r.startswith("refs/heads/")]

    candidate_sha = resolve_commit(repo, candidate)
    candidate_objects = _reachable_objects(repo, candidate_sha)
    approved_hashes = {entry["sha256"] for entry in provenance["archivos_autorizados"].values()}
    paths = _blob_paths(repo)

    branch_objects: dict[str, set[str]] = {
        ref: _reachable_objects(repo, oid) for ref, oid in branch_refs
    }

    blobs = _all_blob_oids(repo)
    sensitive_in_candidate = 0
    sensitive_outside_candidate = 0
    sensitive_in_legit_branches = 0
    binaries = 0
    binaries_approved = 0
    binaries_in_candidate = 0
    binaries_outside_candidate = 0
    sensitive_classes: dict[str, int] = {}
    affected_opaque_refs: list[dict[str, Any]] = []

    for oid in blobs:
        data = run_git(repo, "cat-file", "blob", oid)
        texts, is_binary = _readable_texts(data)
        in_candidate = oid in candidate_objects
        binaries += is_binary
        if is_binary and sha256_bytes(data) in approved_hashes:
            binaries_approved += 1
            continue

        ref = opaque_ref("blob", oid)
        classes_found: set[str] = set()
        for text in texts:
            findings = scan_text_generic(
                text, paths.get(oid, "BLOB_SCAN"), "contenido", ref, provenance, check_emails=True
            )
            findings.extend(scan_private_list(text, "contenido", ref, matcher))
            classes_found.update(f.clase for f in findings)

        is_sensitive = bool(classes_found)
        if is_sensitive:
            if in_candidate:
                sensitive_in_candidate += 1
            else:
                sensitive_outside_candidate += 1
        if is_binary:
            classes_found.add(UNREVIEWED_BINARY)
            if in_candidate:
                binaries_in_candidate += 1
            else:
                binaries_outside_candidate += 1
        if not classes_found:
            continue

        dependent_branches = [
            opaque_ref("branch", b_ref)
            for b_ref, b_objs in branch_objects.items()
            if oid in b_objs
        ]
        if dependent_branches and is_sensitive:
            sensitive_in_legit_branches += 1

        classes = sorted(classes_found)
        for c in classes:
            sensitive_classes[c] = sensitive_classes.get(c, 0) + 1

        affected_opaque_refs.append(
            {
                "ref_opaca": ref,
                "clases": classes,
                "alcanzable_desde_candidato": in_candidate,
                "ramas_dependientes_recuento": len(dependent_branches),
            }
        )

    # Un binario sin revisar pesa igual que un hallazgo: no se puede afirmar que este limpio.
    if sensitive_in_candidate or binaries_in_candidate:
        estado_restos = "en_candidato"
    elif sensitive_outside_candidate or binaries_outside_candidate:
        estado_restos = "aislado"
    else:
        estado_restos = "limpio"

    return {
        "estado_restos": estado_restos,
        "eliminacion_fisica_ejecutada": False,
        "candidato_sha": candidate_sha,
        "recuentos": {
            "refs_totales": len(refs),
            "refs_t3": len(t3_refs),
            "refs_stash": len(stash_refs),
            "blobs_totales": len(blobs),
            "objetos_sensibles_en_candidato": sensitive_in_candidate,
            "objetos_sensibles_fuera_candidato": sensitive_outside_candidate,
            "objetos_sensibles_con_ramas_dependientes": sensitive_in_legit_branches,
            "binarios_totales": binaries,
            "binarios_autorizados": binaries_approved,
            "binarios_sin_procedencia_en_candidato": binaries_in_candidate,
            "binarios_sin_procedencia_fuera_candidato": binaries_outside_candidate,
        },
        "clases_detectadas": sensitive_classes,
        "objetos_afectados": affected_opaque_refs,
    }


def isolate_publish_copy(
    source_repo: Path,
    branch: str,
    dest_dir: Path,
    provenance_path: Path,
    private_list_path: Path | None = None,
    private_key_path: Path | None = None,
) -> dict[str, Any]:
    """Crea una copia de publicacion aislada solo con la rama limpia solicitada.

    No borra ni purga el repositorio origen (reversible); acredita que los objetos
    sensibles no alcanzables no viajan a la copia de publicacion.
    """
    if dest_dir.exists():
        raise ControlError("dest_exists", "El destino de aislamiento ya existe.")
    subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "clone",
            "--no-hardlinks",
            "--no-tags",
            "--single-branch",
            "--branch",
            branch,
            f"file://{source_repo.resolve()}",
            str(dest_dir),
        ],
        capture_output=True,
        check=True,
    )
    inv = inventory_repository(
        dest_dir,
        "HEAD",
        provenance_path,
        private_list_path=private_list_path,
        private_key_path=private_key_path,
    )
    return {
        "accion": "aislado",
        "eliminado": False,
        "destino_limpio": inv["estado_restos"] == "limpio",
        "inventario_destino": inv,
    }


def main(argv: list[str] | None = None) -> int:
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Inventario y aislamiento seguro de restos locales (T1.5)."
    )
    parser.add_argument("--repo", default=".")
    parser.add_argument("--candidate", default="HEAD")
    parser.add_argument("--provenance", default=str(base_dir / "procedencia.json"))
    parser.add_argument("--private-list", default=None)
    parser.add_argument("--private-key", default=None)
    parser.add_argument("--isolate-branch", default=None)
    parser.add_argument("--isolate-dest", default=None)
    args = parser.parse_args(argv)

    try:
        if args.isolate_branch and args.isolate_dest:
            result = isolate_publish_copy(
                Path(args.repo),
                args.isolate_branch,
                Path(args.isolate_dest),
                Path(args.provenance),
                Path(args.private_list) if args.private_list else None,
                Path(args.private_key) if args.private_key else None,
            )
        else:
            result = inventory_repository(
                Path(args.repo),
                args.candidate,
                Path(args.provenance),
                Path(args.private_list) if args.private_list else None,
                Path(args.private_key) if args.private_key else None,
            )
        print(json.dumps(result, indent=2, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(
            json.dumps({"estado": "averia_control", "error": type(exc).__name__}),
            file=sys.stderr,
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
