#!/bin/bash
# Encerra o PostgreSQL de teste de iniciar.sh e remove a pasta dele, conferindo (A10-06). Uso: bash parar.sh <PGTESTE_DIR>
set -uo pipefail
D=${1:?pasta}
case "$D" in "${TMPDIR:-/tmp}"/pg17-*) ;; *) echo "pasta inesperada: $D" >&2; exit 1 ;; esac
B=${PGTESTE_BIN:-}
[ -n "$B" ] && [ -f "$D/dados/postmaster.pid" ] && "$B/pg_ctl" -D "$D/dados" -m immediate -w stop >/dev/null 2>&1
rm -rf -- "$D"
[ ! -e "$D" ] || { echo "pasta do PostgreSQL de teste não removida: $D" >&2; exit 1; }
