#!/bin/bash
# Encerra o PostgreSQL de teste de iniciar.sh e remove o que ele criou (A10-06; refeito na 13ª etapa, A12-09 e A12-08,
# e na 14ª, A13-06).
#  - Identidade comprovada antes de mexer em qualquer coisa (A13-06): o registro /run/nexo-pg17/<usuário> (do root,
#    criado por iniciar.sh antes de qualquer recurso) aponta esta pasta; o usuário do sistema, se existir, tem o
#    comentário "nexo-pg17 <pasta>"; a pasta, se existir, é do root, não é link e tem a marca .dono com o mesmo
#    usuário. Sem registro coerente, nada é removido (nem usuário, nem pasta): sai com 1.
#  - Execução dona: o registro guarda o processo que chamou iniciar.sh (PID e início). Se ele está vivo, só ele ou um
#    descendente dele pode encerrar a instância; outra execução recebe 1 e nada muda. Dono morto = órfã, pode limpar.
#  - Pede o encerramento rápido ao postmaster (SIGINT) e ESPERA o processo sumir (PGTESTE_PARAR_TIMEOUT, padrão 20 s);
#    se não sumir, mata todos os processos do usuário da instância (SIGKILL) e espera de novo. Sobrou processo desse
#    usuário (zumbis contam) → sai com 1 e não apaga nada.
#  - Memória compartilhada (A13-06): depois que nenhum processo resta, remove os segmentos POSIX (/dev/shm/PostgreSQL.*)
#    e System V (shm, semáforos, filas) cujo DONO é o uid desta instância, ANTES de remover o usuário (o uid de sistema
#    é reaproveitado depois do userdel). Recursos de outros uids nunca são tocados.
#  - Remove o usuário, a pasta e por último o registro; confere cada passo. Idempotente: rodar de novo depois de
#    concluído termina com 0.
# Uso: bash parar.sh <PGTESTE_DIR>
set -uo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
SUDO=/usr/bin/sudo
REG=/run/nexo-pg17
D=${1:?uso: parar.sh <PGTESTE_DIR>}
T=${PGTESTE_PARAR_TIMEOUT:-20}
erro() { echo "parar.sh: $*" >&2; exit 1; }
[[ "$T" =~ ^[0-9]+$ ]] && [ "$T" -ge 1 ] && [ "$T" -le 300 ] || erro "PGTESTE_PARAR_TIMEOUT inválido: $T"
[[ "$D" =~ ^/tmp/pg17-([0-9a-f]{8})$ ]] || erro "pasta inesperada: $D"
U=pgt${BASH_REMATCH[1]}
R=$REG/$U

UID_U=$(id -u "$U" 2>/dev/null || true)
TEM_REG=0
$SUDO -n /usr/bin/test -e "$R" && TEM_REG=1

# nada mais existe: já concluído (idempotente)
if [ "$TEM_REG" = 0 ] && [ -z "$UID_U" ] && [ ! -e "$D" ] && [ ! -L "$D" ]; then exit 0; fi
[ "$TEM_REG" = 1 ] || erro "sem registro de identidade ($R) para $D: nada é removido (o recurso não comprova ser desta instância)"

# o registro: do root, 0600, arquivo comum, com a pasta certa
INFO=$($SUDO -n /usr/bin/stat -c '%u %a %F' -- "$R") || erro "registro ilegível"
[ "$INFO" = "0 600 regular file" ] || erro "registro $R com dono, modo ou tipo inesperados ($INFO)"
read -r RD DONO_PID DONO_INICIO DONO_UID EXTRA < <($SUDO -n /usr/bin/cat -- "$R") || erro "registro ilegível"
[ "$RD" = "$D" ] || erro "registro de $U aponta outra pasta ($RD)"
[[ "$DONO_PID" =~ ^[1-9][0-9]*$ && "$DONO_INICIO" =~ ^[0-9]+$ && "$DONO_UID" =~ ^[0-9]+$ && -z "${EXTRA:-}" ]] \
  || erro "registro de $U incompleto ou incoerente"

# a execução dona: viva → só ela (ou um descendente) encerra. A14-01 (15ª etapa): /proc/<pid>/stat é lido por
# proc_campos (campos depois do ÚLTIMO ") "), nunca separando a linha por espaços: o nome do processo é escolhido por
# ele mesmo e pode conter espaços e ")". Linha fora do formato = falha fechada (não conta como processo morto).
. "$(cd "$(dirname "$0")/.." && pwd -P)/proc.sh"   # o parser único de /proc/<pid>/stat (A15-01)
proc_campos "$DONO_PID"; rc_dono=$?
[ "$rc_dono" != 2 ] || erro "/proc do dono $DONO_PID fora do formato: nada é removido"
if [ "$rc_dono" = 0 ] && [ "$PROC_INICIO" = "$DONO_INICIO" ]; then
  # o dono está vivo: o uid real dele precisa ser o do registro (senão o registro não descreve este processo)
  UID_DONO=$(awk '$1 == "Uid:" { print $2 }' "/proc/$DONO_PID/status" 2>/dev/null)
  [ "$UID_DONO" = "$DONO_UID" ] || erro "o processo $DONO_PID não é o dono registrado (uid $UID_DONO, registro $DONO_UID): nada é removido"
  P=$$; SOU_DESCENDENTE=0; n=0
  while [ "$P" -gt 1 ] && [ "$n" -lt 4096 ]; do
    proc_campos "$P" || erro "não foi possível conferir a ascendência deste processo (PID $P): nada é removido"
    if [ "$P" = "$DONO_PID" ] && [ "$PROC_INICIO" = "$DONO_INICIO" ]; then SOU_DESCENDENTE=1; break; fi
    P=$PROC_PPID; n=$((n + 1))
  done
  [ "$SOU_DESCENDENTE" = 1 ] || erro "a instância $U pertence a outra execução viva (PID $DONO_PID): nada é removido"
fi

if [ -e "$D" ] || [ -L "$D" ]; then
  [ -d "$D" ] && [ ! -L "$D" ] || erro "$D não é uma pasta comum"
  [ "$(stat -c %u -- "$D")" = 0 ] || erro "$D não é do root: não é uma pasta de iniciar.sh"
  if [ -f "$D/.dono" ]; then
    read -r MU _ < "$D/.dono" || MU=""
    [ "$MU" = "$U" ] || erro "marca de $D aponta outro usuário ($MU): não apago"
  fi
fi

uid_col() { case "$1" in shm) echo 8 ;; sem) echo 5 ;; msg) echo 8 ;; esac; }   # coluna do uid em /proc/sysvipc/*
if [ -n "$UID_U" ]; then
  [ "$(id -nu "$UID_U")" = "$U" ] || erro "uid $UID_U não é de $U"
  [ "$(getent passwd "$U" | cut -d: -f5)" = "nexo-pg17 $D" ] || erro "usuário $U sem a identidade desta instância (comentário): não é removido"
  vivos() { pgrep -u "$UID_U" 2>/dev/null | tr '\n' ' '; }
  espera() {   # espera até $1 segundos que nenhum processo do usuário reste (ou só o PID $2, se dado)
    local fim=$((SECONDS + $1))
    while [ $SECONDS -lt $fim ]; do
      if [ -n "${2:-}" ]; then [ -d "/proc/$2" ] || return 0; else [ -z "$(vivos)" ] && return 0; fi
      sleep 0.2
    done
    return 1
  }
  PID=""
  # (a pasta srv é 0700 do usuário da instância: só o root lê o postmaster.pid)
  if [ -d "$D" ]; then PID=$($SUDO -n /usr/bin/head -n 1 "$D/srv/dados/postmaster.pid" 2>/dev/null || true); fi
  if [[ "$PID" =~ ^[0-9]+$ ]] && [ "$(stat -c %u "/proc/$PID" 2>/dev/null)" = "$UID_U" ]; then
    $SUDO -n /usr/bin/kill -INT "$PID" 2>/dev/null || true
    espera "$T" "$PID" || echo "parar.sh: o postmaster $PID não encerrou em ${T}s: forçando" >&2
  fi
  if [ -n "$(vivos)" ]; then
    $SUDO -n /usr/bin/pkill -KILL -u "$UID_U" 2>/dev/null || true
    espera 10 || true
  fi
  S=$(vivos)
  [ -z "$S" ] || erro "processos do PostgreSQL de teste ainda vivos (usuário $U): $S— nada foi apagado"
  # memória compartilhada deixada pela instância (SIGKILL não deixa o PostgreSQL liberar): só a do uid dela
  for f in /dev/shm/PostgreSQL.*; do
    [ -e "$f" ] || continue
    [[ "$(basename -- "$f")" =~ ^PostgreSQL\.[0-9]+$ ]] || continue
    [ "$(stat -c '%u %F' -- "$f")" = "$UID_U regular file" ] || continue
    $SUDO -n /usr/bin/rm -f -- "$f"
  done
  for par in shm:m sem:s msg:q; do
    tipo=${par%%:*}; op=${par##*:}; arq=/proc/sysvipc/$tipo
    [ -r "$arq" ] || continue
    awk -v c="$(uid_col "$tipo")" -v u="$UID_U" 'NR > 1 && $c == u { print $2 }' "$arq" | while read -r id; do
      [[ "$id" =~ ^[0-9]+$ ]] && { $SUDO -n /usr/bin/ipcrm "-$op" "$id" 2>/dev/null || true; }
    done
  done
  RESTO=$(find /dev/shm -maxdepth 1 -uid "$UID_U" 2>/dev/null | wc -l)
  for tipo in shm sem msg; do
    [ -r "/proc/sysvipc/$tipo" ] || continue
    RESTO=$((RESTO + $(awk -v c="$(uid_col "$tipo")" -v u="$UID_U" 'NR > 1 && $c == u' "/proc/sysvipc/$tipo" | wc -l)))
  done
  [ "$RESTO" = 0 ] || erro "memória compartilhada do uid $UID_U não removida por completo ($RESTO): nada mais é apagado"
  $SUDO -n /usr/sbin/userdel "$U" >/dev/null 2>&1 || erro "não foi possível remover o usuário $U"
  ! id -u "$U" >/dev/null 2>&1 || erro "usuário $U continua existindo"
fi

if [ -e "$D" ]; then
  $SUDO -n /usr/bin/rm -rf --one-file-system -- "$D"
  [ ! -e "$D" ] || erro "pasta do PostgreSQL de teste não removida: $D"
fi
$SUDO -n /usr/bin/rm -f -- "$R"
! $SUDO -n /usr/bin/test -e "$R" || erro "registro $R não removido"
exit 0
