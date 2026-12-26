#!/bin/bash
# Passo da CI "Migração da Central no PostgreSQL 17" (13ª etapa, A12-07 e A12-09): sobe o PostgreSQL de teste, confere o
# que iniciar.sh devolveu, roda o teste da migração exigindo PostgreSQL 17 (sem PGlite) e encerra conferindo.
#  - iniciar.sh falhou → este script falha na hora (a atribuição com $(...) sob set -e), sem rodar teste nenhum;
#  - saída de iniciar.sh fora do formato esperado → falha (a saída é lida como dados por ler_saida.sh; nada de eval);
#  - parar.sh falhou (processo sobrevivente, pasta não removida) → o passo falha, mesmo com o teste aprovado.
# Uso: bash rodar.sh <node_modules do pg17, do root> <node absoluto, do root>
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
NM=${1:?uso: rodar.sh <node_modules do pg17> <node>}
NODE=${2:?uso: rodar.sh <node_modules do pg17> <node>}
AQUI=$(cd "$(dirname "$0")" && pwd -P)
RAIZ=$(cd "$AQUI/../../.." && pwd -P)
PGTESTE_DIR=""
encerra() {
  local rc=$?
  if [ -n "$PGTESTE_DIR" ]; then
    bash "$AQUI/parar.sh" "$PGTESTE_DIR" || { echo "::error::PostgreSQL de teste não foi encerrado e removido por completo ($PGTESTE_DIR)"; rc=1; }
  fi
  exit "$rc"
}
trap encerra EXIT
SAIDA=$(PGTESTE_DONO=$$ bash "$AQUI/iniciar.sh" "$NM" "$NODE")
# A13-04 (14ª etapa): a saída é lida como dados (chaves de lista fechada, formatos estritos, coerência entre os
# campos) e nunca avaliada: nada de eval. Antes, o formato aceito por um regex deixava passar $(...) num campo.
PGTESTE_DIR=""
. "$AQUI/ler_saida.sh"
ler_saida_iniciar "$NM" "$SAIDA" || { echo "::error::saída do iniciar.sh fora do formato esperado"; PGTESTE_DIR=$(sed -n 's|^PGTESTE_DIR=\(/tmp/pg17-[0-9a-f]\{8\}\)$|\1|p' <<< "$SAIDA" | head -n 1); exit 1; }
echo "PostgreSQL de teste: $PGTESTE_VERSAO (usuário do sistema $PGTESTE_USUARIO, porta $PGTESTE_PORTA, instância $PGTESTE_DIR)"
cd "$RAIZ"
MIG_PG_EXIGE=17 MIG_PG_ESPERA_SEM_SUPERUSUARIO=1 MIG_PG_MODULE="$NM/pg/lib/index.js" "$NODE" tests/seguranca/migration_ops_test.mjs
