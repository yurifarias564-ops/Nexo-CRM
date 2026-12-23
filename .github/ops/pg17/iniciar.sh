#!/bin/bash
# Auditoria 10 (A10-06): PostgreSQL 17 de TESTE, descartável e privado desta execução.
#  - dados, socket e log numa pasta própria (mktemp, 0700) — nada em /tmp compartilhado; socket 0700;
#  - sem "trust": o superusuário (o próprio usuário do sistema que rodou o script) só entra pelo socket, por "peer";
#    "migracao" (o SQL do repositório) só entra por TCP em 127.0.0.1 com senha aleatória desta execução (scram-sha-256);
#    qualquer outra combinação é recusada; outro usuário do sistema nem alcança o socket;
#  - porta livre escolhida na hora: duas execuções simultâneas não compartilham instância, socket, senha nem dados.
# Uso: eval "$(bash iniciar.sh <node_modules do pg17>)"   (exporta PGTESTE_DIR, PGTESTE_BIN, PGTESTE_SOCKET,
#      PGTESTE_SUPERUSUARIO e MIG_PG_URL; a senha não é impressa no log). Encerrar: bash parar.sh "$PGTESTE_DIR"
set -euo pipefail
umask 077
NM=$1
AQUI=$(cd "$(dirname "$0")" && pwd)
B=$NM/@embedded-postgres/linux-x64/native/bin
[ -x "$B/initdb" ] && [ -x "$B/pg_ctl" ] || { echo "binários do PostgreSQL não encontrados em $B" >&2; exit 1; }
D=$(mktemp -d "${TMPDIR:-/tmp}/pg17-XXXXXXXX")
chmod 700 "$D"
mkdir -m 700 "$D/sock"
SU=$(id -un)
[[ "$SU" =~ ^[a-z_][a-z0-9_-]*$ ]] || { echo "usuário do sistema com nome inesperado" >&2; exit 1; }
SENHA=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
PORTA=$(python3 -I -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
"$B/initdb" -D "$D/dados" -U "$SU" --auth-local=peer --auth-host=reject -E UTF8 >/dev/null
printf '%s\n' "local all $SU peer" "host all migracao 127.0.0.1/32 scram-sha-256" \
  "local all all reject" "host all all 0.0.0.0/0 reject" "host all all ::/0 reject" > "$D/dados/pg_hba.conf"
"$B/pg_ctl" -D "$D/dados" -w -l "$D/pg.log" -o "-p $PORTA -k $D/sock -c listen_addresses=127.0.0.1 -c unix_socket_permissions=0700 -c password_encryption=scram-sha-256" start >/dev/null
PGTESTE_SENHA="$SENHA" node "$AQUI/preparar.mjs" "$NM/pg/lib/index.js" "$D/sock" "$PORTA" "$SU" >/dev/null
printf 'export PGTESTE_DIR=%q PGTESTE_BIN=%q PGTESTE_SOCKET=%q PGTESTE_SUPERUSUARIO=%q PGTESTE_PORTA=%q MIG_PG_URL=%q\n' \
  "$D" "$B" "$D/sock" "$SU" "$PORTA" "postgres://migracao:$SENHA@127.0.0.1:$PORTA/teste"
