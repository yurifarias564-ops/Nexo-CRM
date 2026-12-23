#!/bin/bash
# Passo da CI "Migração da Central no PostgreSQL 17" (13ª etapa, A12-07 e A12-09): sobe o PostgreSQL de teste, confere o
# que iniciar.sh devolveu, roda o teste da migração exigindo PostgreSQL 17 (sem PGlite) e encerra conferindo.
#  - iniciar.sh falhou → este script falha na hora (a atribuição com $(...) sob set -e), sem rodar teste nenhum;
#  - saída de iniciar.sh fora do formato esperado → falha (nada é avaliado com eval sem conferir);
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
SAIDA=$(bash "$AQUI/iniciar.sh" "$NM" "$NODE")
FORMATO='^export PGTESTE_DIR=/tmp/pg17-[0-9a-f]{8} PGTESTE_BIN=[^ ]+ PGTESTE_USUARIO=pgt[0-9a-f]{8} PGTESTE_PORTA=[0-9]+ PGTESTE_PID=[0-9]+ PGTESTE_VERSAO=[0-9.]+ PGTESTE_SOCKET=/tmp/pg17-[0-9a-f]{8}/srv/sock MIG_PG_URL=postgres://migracao@127\.0\.0\.1:[0-9]+/teste MIG_PG_SENHA_ARQ=/tmp/pg17-[0-9a-f]{8}/cli/senha$'
[[ "$SAIDA" =~ $FORMATO ]] || { echo "::error::saída do iniciar.sh fora do formato esperado"; exit 1; }
eval "$SAIDA"
echo "PostgreSQL de teste: $PGTESTE_VERSAO (usuário do sistema $PGTESTE_USUARIO, porta $PGTESTE_PORTA, instância $PGTESTE_DIR)"
cd "$RAIZ"
MIG_PG_EXIGE=17 MIG_PG_ESPERA_SEM_SUPERUSUARIO=1 MIG_PG_MODULE="$NM/pg/lib/index.js" "$NODE" tests/seguranca/migration_ops_test.mjs
