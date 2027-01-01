#!/bin/bash
# Desde el repositorio, pasar el SHA completo del despliegue autorizado.
set -euo pipefail
umask 077
[[ "$1" =~ ^[0-9a-f]{40}$ ]]
if ! git cat-file -e "$1:tools/copia/portatil.py" 2>/dev/null; then
    echo "El commit $1 no existe aquí o no contiene la herramienta de copia" >&2
    exit 1
fi
if ! mountpoint -q /mnt/data; then
    echo "El SSD no está montado en /mnt/data" >&2
    exit 1
fi
base=/mnt/data/wallo-portatil
destino="$base/$1"
mkdir -p "$base"
if [[ ! -d "$destino" ]]; then
    tmp=$(mktemp -d "$base/.codigo-XXXXXXXX")
    trap 'rm -rf -- "$tmp"' EXIT
    git archive "$1" tools/copia Backend/app/core/csv_utils.py Backend/alembic/versions | tar -x -C "$tmp"
    printf '%s\n' "$1" > "$tmp/.wallo-commit"
    mv -T "$tmp" "$destino"
fi
test "$(cat "$destino/.wallo-commit")" = "$1"
echo "$destino"
