#!/bin/bash
# Encerra o PostgreSQL de teste de iniciar.sh e remove o que ele criou (A10-06; refeito na 13ª etapa: A12-09, A12-08).
#  - Confere a identidade antes de mexer: a pasta tem o formato /tmp/pg17-<8 hex>, é do root, não é link, e a marca
#    .dono aponta o usuário pgt<mesmos 8 hex>. Nada fora disso é tocado (outras execuções têm outro id e outro usuário).
#  - Pede o encerramento rápido ao postmaster (SIGINT) e ESPERA o processo sumir (PGTESTE_PARAR_TIMEOUT, padrão 20 s);
#    se não sumir, mata todos os processos do usuário da instância (SIGKILL) e espera de novo.
#  - Só termina com 0 se não sobrou NENHUM processo desse usuário (zumbis contam): com sobrevivente, sai com 1 e não
#    apaga nada, para que uma nova chamada possa terminar o serviço. Depois remove o usuário e a pasta e confere.
#  - Idempotente: rodar de novo depois de concluído (ou sobre uma pasta que já não existe) termina com 0.
# Uso: bash parar.sh <PGTESTE_DIR>
set -uo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
SUDO=/usr/bin/sudo
D=${1:?uso: parar.sh <PGTESTE_DIR>}
T=${PGTESTE_PARAR_TIMEOUT:-20}
erro() { echo "parar.sh: $*" >&2; exit 1; }
[[ "$T" =~ ^[0-9]+$ ]] && [ "$T" -ge 1 ] && [ "$T" -le 300 ] || erro "PGTESTE_PARAR_TIMEOUT inválido: $T"
[[ "$D" =~ ^/tmp/pg17-([0-9a-f]{8})$ ]] || erro "pasta inesperada: $D"
U=pgt${BASH_REMATCH[1]}

if [ -e "$D" ] || [ -L "$D" ]; then
  [ -d "$D" ] && [ ! -L "$D" ] || erro "$D não é uma pasta comum"
  [ "$(stat -c %u -- "$D")" = 0 ] || erro "$D não é do root: não é uma pasta de iniciar.sh"
  if [ -f "$D/.dono" ]; then
    read -r MU _ < "$D/.dono" || MU=""
    [ "$MU" = "$U" ] || erro "marca de $D aponta outro usuário ($MU): não apago"
  fi
fi

UID_U=$(id -u "$U" 2>/dev/null || true)
if [ -n "$UID_U" ]; then
  [ "$(id -nu "$UID_U")" = "$U" ] || erro "uid $UID_U não é de $U"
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
  $SUDO -n /usr/sbin/userdel "$U" >/dev/null 2>&1 || erro "não foi possível remover o usuário $U"
  ! id -u "$U" >/dev/null 2>&1 || erro "usuário $U continua existindo"
fi

if [ -e "$D" ]; then
  $SUDO -n /usr/bin/rm -rf --one-file-system -- "$D"
  [ ! -e "$D" ] || erro "pasta do PostgreSQL de teste não removida: $D"
fi
exit 0
