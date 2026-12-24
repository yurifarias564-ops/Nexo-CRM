#!/bin/bash
# PostgreSQL 17 de TESTE, descartável e privado desta execução (A10-06; refeito na 13ª etapa: A12-07, A12-08, A12-09).
#
#  - O servidor roda com um usuário do sistema PRÓPRIO desta execução (pgt<8 hex>, criado aqui com sudo e removido por
#    parar.sh). Dados, socket e log ficam em <pasta>/srv, 0700 desse usuário: o usuário que chamou o script (o do job)
#    não alcança o socket e não vira superusuário da instância; outra execução também não (A12-08). O superusuário do
#    PostgreSQL é esse usuário, só por "peer" no socket.
#  - "migracao" (o SQL do repositório) só entra por TCP em 127.0.0.1 com senha aleatória desta execução
#    (scram-sha-256). A senha NÃO vai para o ambiente de nenhum processo (A12-08: /proc/<pid>/environ): fica num
#    arquivo 0600 do usuário do job (<pasta>/cli/senha) e chega ao preparar.mjs pela entrada padrão.
#  - Falha fechada (A12-07): qualquer erro encerra o script com código diferente de 0 e desfaz o que já foi criado
#    (parar.sh); só no fim, depois de conferir a versão (17.x) e que a conexão chegou à instância desta pasta
#    (data_directory), ele imprime as variáveis.
#  - Binários: os do PostgreSQL e o node precisam vir de caminho do root sem escrita de grupo/outros (A12-05).
#
# Uso:  SAIDA=$(bash iniciar.sh <node_modules do pg17> <node absoluto>)  → linhas CHAVE=valor (sem a senha), lidas por
#       ler_saida.sh (nunca eval). Encerrar: bash parar.sh "$PGTESTE_DIR".
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
SUDO=/usr/bin/sudo
NM=${1:?uso: iniciar.sh <node_modules do pg17> <node>}
NODE=${2:?uso: iniciar.sh <node_modules do pg17> <node>}
AQUI=$(cd "$(dirname "$0")" && pwd -P)
ESPERADA=${PGTESTE_VERSAO_ESPERADA:-17}
erro() { echo "iniciar.sh: $*" >&2; exit 1; }
PY3=(/usr/bin/python3 -I -B -X pycache_prefix=/dev/null/sem-bytecode)   # A13-07: as mesmas proteções do PY dos workflows

# caminho de root, sem escrita de grupo/outros, em toda a cadeia (pasta com sticky do root, como /tmp, é aceita)
confiavel() {
  local p
  p=$(readlink -f -- "$1") || return 1
  while :; do
    local u m
    u=$(stat -c %u -- "$p") && m=$(stat -c %a -- "$p") || return 1
    [ "$u" = 0 ] || { echo "$p não é do root" >&2; return 1; }
    if (( 8#$m & 8#022 )) && ! { [ -d "$p" ] && (( 8#$m & 8#1000 )); }; then echo "$p com escrita de grupo/outros" >&2; return 1; fi
    [ "$p" = / ] && return 0
    p=$(dirname -- "$p")
  done
}

B=$NM/@embedded-postgres/linux-x64/native/bin
for x in initdb pg_ctl postgres; do [ -x "$B/$x" ] || erro "binário do PostgreSQL ausente: $B/$x"; confiavel "$B/$x" || erro "binário do PostgreSQL fora de caminho confiável: $B/$x"; done
{ [ -f "$NM/pg/lib/index.js" ] && confiavel "$NM/pg/lib/index.js"; } || erro "módulo pg ausente ou fora de caminho confiável"
case "$NODE" in /*) ;; *) erro "node precisa ser caminho absoluto" ;; esac
{ [ -x "$NODE" ] && confiavel "$NODE"; } || erro "node ausente ou fora de caminho confiável: $NODE"
for f in preparar.mjs preparar.sql parar.sh ../proc.sh; do [ -f "$AQUI/$f" ] || erro "arquivo ausente: $AQUI/$f"; done
$SUDO -n /usr/bin/true 2>/dev/null || erro "sudo sem senha indisponível: o PostgreSQL de teste exige um usuário do sistema próprio por execução (A12-08)"

ID=$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')
[[ "$ID" =~ ^[0-9a-f]{8}$ ]] || erro "identificador aleatório inválido"
U=pgt$ID
D=/tmp/pg17-$ID
JOB_UID=$(id -u); JOB_GID=$(id -g)

# a partir daqui, qualquer falha desfaz tudo (parar.sh confere dono, marca e processos antes de apagar)
CRIADO=0
desfaz() {
  local rc=$?
  if [ "$rc" != 0 ] && [ "$CRIADO" = 1 ]; then
    bash "$AQUI/parar.sh" "$D" >&2 || echo "iniciar.sh: limpeza depois da falha também falhou: $D" >&2
  fi
  exit "$rc"
}
trap desfaz EXIT

# A13-06 (14ª etapa): registro de identidade ANTES de criar qualquer recurso, num lugar do root (/run/nexo-pg17,
# 0700): pasta, usuário do sistema e a execução dona (o processo que chamou este script, com o início dele, para
# reconhecer PID reaproveitado). parar.sh só remove usuário, IPC e pasta com registro coerente, e recusa os de outra
# execução viva. A criação é exclusiva (noclobber): duas execuções nunca registram o mesmo id.
REG=/run/nexo-pg17
# dono = quem chamou (PPID) ou, se informado em PGTESTE_DONO, esse processo, desde que seja um ANCESTRAL deste script
# (rodar.sh informa o próprio PID: com $(...) o pai imediato pode ser um subshell que morre logo)
# A14-01 (15ª etapa): /proc/<pid>/stat lido por proc_campos (campos depois do último ") "), nunca por espaços
. "$AQUI/../proc.sh"   # o parser único de /proc/<pid>/stat (A15-01)
DONO_PID=$PPID
if [ -n "${PGTESTE_DONO:-}" ]; then
  [[ "$PGTESTE_DONO" =~ ^[1-9][0-9]*$ ]] || erro "PGTESTE_DONO inválido"
  P=$PPID; ACHOU=0; n=0
  while [ "$P" -gt 1 ] && [ "$n" -lt 4096 ]; do
    [ "$P" = "$PGTESTE_DONO" ] && { ACHOU=1; break; }
    proc_campos "$P" || erro "não foi possível conferir a ascendência (PID $P)"
    P=$PROC_PPID; n=$((n + 1))
  done
  [ "$ACHOU" = 1 ] || erro "PGTESTE_DONO ($PGTESTE_DONO) não é um ancestral deste processo"
  DONO_PID=$PGTESTE_DONO
fi
proc_campos "$DONO_PID" || erro "não foi possível ler o início do processo dono $DONO_PID"
DONO_INICIO=$PROC_INICIO
proc_campos $$ || erro "não foi possível ler o início deste processo"
MEU_INICIO=$PROC_INICIO
$SUDO -n /usr/bin/install -d -m 0700 -o root -g root "$REG"
printf '%s %s %s %s\n' "$D" "$DONO_PID" "$DONO_INICIO" "$JOB_UID" \
  | $SUDO -n /bin/sh -c 'set -C; umask 077; cat > "$1"' sh "$REG/$U" || erro "registro $REG/$U já existe ou não pôde ser criado"
CRIADO=1
$SUDO -n /usr/bin/mkdir -m 0711 -- "$D" || erro "não foi possível criar $D (já existe?)"
# marca de identidade (do root, legível): usuário do servidor, PID e uid de quem criou e o início desse processo (para
# reconhecer PID reaproveitado); parar.sh e a limpeza de órfãos (A12-10) só apagam o que tem marca coerente
printf '%s %s %s %s\n' "$U" "$$" "$JOB_UID" "$MEU_INICIO" | $SUDO -n /usr/bin/tee "$D/.dono" >/dev/null
$SUDO -n /usr/bin/chmod 0644 "$D/.dono"
$SUDO -n /usr/sbin/useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --user-group --comment "nexo-pg17 $D" "$U" \
  || erro "não foi possível criar o usuário do sistema $U"
$SUDO -n /usr/bin/install -d -m 0700 -o "$U" -g "$U" "$D/srv" "$D/srv/sock"
$SUDO -n /usr/bin/install -d -m 0755 -o root -g root "$D/prep"
$SUDO -n /usr/bin/install -m 0644 -o root -g root "$AQUI/preparar.mjs" "$AQUI/preparar.sql" "$D/prep/"
$SUDO -n /usr/bin/install -d -m 0700 -o "$JOB_UID" -g "$JOB_GID" "$D/cli"

SENHA=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
[[ "$SENHA" =~ ^[0-9a-f]{64}$ ]] || erro "senha aleatória inválida"
( umask 077; printf '%s' "$SENHA" > "$D/cli/senha" )
PORTA=$("${PY3[@]}" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
[[ "$PORTA" =~ ^[0-9]+$ ]] || erro "porta inválida"

comoU() { $SUDO -n -u "$U" -- /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME=/nonexistent "$@"; }
comoU "$B/initdb" -D "$D/srv/dados" -U "$U" --auth-local=peer --auth-host=reject -E UTF8 >/dev/null
printf '%s\n' "local all $U peer" "host all migracao 127.0.0.1/32 scram-sha-256" \
  "local all all reject" "host all all 0.0.0.0/0 reject" "host all all ::/0 reject" | comoU /usr/bin/tee "$D/srv/dados/pg_hba.conf" >/dev/null
comoU "$B/pg_ctl" -D "$D/srv/dados" -w -t 60 -l "$D/srv/pg.log" \
  -o "-p $PORTA -k $D/srv/sock -c listen_addresses=127.0.0.1 -c unix_socket_permissions=0700 -c password_encryption=scram-sha-256" start >/dev/null \
  || { $SUDO -n /usr/bin/tail -n 20 "$D/srv/pg.log" >&2 || true; erro "o PostgreSQL de teste não iniciou"; }
PID=$($SUDO -n /usr/bin/head -n 1 "$D/srv/dados/postmaster.pid")
{ [[ "$PID" =~ ^[0-9]+$ ]] && [ "$(stat -c %U /proc/"$PID")" = "$U" ]; } || erro "postmaster sem PID coerente"

# prepara (como o superusuário, pelo socket) e confere a instância: versão e pasta de dados desta execução
INFO=$(printf '%s' "$SENHA" | comoU "$NODE" "$D/prep/preparar.mjs" "$NM/pg/lib/index.js" "$D/srv/sock" "$PORTA" "$U") \
  || erro "preparação do PostgreSQL de teste falhou"
VERSAO=$(printf '%s' "$INFO" | "${PY3[@]}" -c 'import json,sys; print(json.load(sys.stdin)["versao"])')
DADOS=$(printf '%s' "$INFO" | "${PY3[@]}" -c 'import json,sys; print(json.load(sys.stdin)["dados"])')
[[ "$VERSAO" =~ ^${ESPERADA}(\.|$) ]] || erro "versão do PostgreSQL de teste $VERSAO, esperada $ESPERADA"
[ "$DADOS" = "$D/srv/dados" ] || erro "a conexão chegou a outra instância (data_directory $DADOS)"

CRIADO=0   # sucesso: daqui em diante quem encerra é parar.sh
# A13-04 (14ª etapa): saída em DADOS, uma linha CHAVE=valor por variável, sem aspas nem escapes; quem chama confere
# cada chave e valor com ler_saida.sh e nunca a avalia como código (antes era uma linha "export ..." para eval)
printf '%s=%s\n' PGTESTE_DIR "$D" PGTESTE_BIN "$B" PGTESTE_USUARIO "$U" PGTESTE_PORTA "$PORTA" PGTESTE_PID "$PID" PGTESTE_VERSAO "$VERSAO" \
  PGTESTE_SOCKET "$D/srv/sock" MIG_PG_URL "postgres://migracao@127.0.0.1:$PORTA/teste" MIG_PG_SENHA_ARQ "$D/cli/senha"
