#!/bin/bash
# Leitura segura de /proc/<pid>/stat (A14-01, 15ª etapa; A15-01, 16ª etapa). ÚNICO parser deste formato em shell: os
# scripts do PostgreSQL de teste (pg17/iniciar.sh e pg17/parar.sh) o carregam com "source", e o executor
# (executar_testes.py) o põe, a partir do próprio arquivo da pasta confiável, no começo do script do PID 1 da área
# isolada (contar()). Define as funções proc_ler_stat, proc_campos e proc_threads e nada mais.
#
# O segundo campo de /proc/<pid>/stat é o nome do processo (comm) entre parênteses, e esse nome é escolhido pelo próprio
# processo: pode ter espaços, ")" e até quebra de linha (até 15 bytes). Separar a linha por espaços (cut, awk) ou ler só
# a primeira linha (read) deixa um processo com nome forjado ditar o estado, o PPID e o início que se leem. O formato
# certo: tudo até o ÚLTIMO ") " é "pid (comm)"; os campos depois dele não podem conter ")" nem quebra de linha.
#
# proc_ler_stat <arquivo stat> <id esperado: pid ou tid>
# proc_campos <pid>
#   0: o arquivo existe, está no formato e define PROC_ESTADO, PROC_PPID e PROC_INICIO (campos 3, 4 e 22);
#   1: o processo (ou a thread) não existe mais;
#   2: o arquivo existe mas está ilegível ou fora do formato. Quem chama deve falhar fechado: não é "processo morto".
# Lê o arquivo inteiro com o builtin $(< ...) do bash (sem depender de cat nem do PATH).
proc_ler_stat() {
  local arq=$1 id=$2 linha="" resto
  local -a c
  PROC_ESTADO="" PROC_PPID="" PROC_INICIO=""
  [[ "$id" =~ ^[1-9][0-9]*$ ]] || return 2
  [ -e "$arq" ] || return 1
  { linha=$(< "$arq"); } 2>/dev/null || { [ -e "$arq" ] && return 2; return 1; }
  [ -n "$linha" ] || { [ -e "$arq" ] && return 2; return 1; }
  [[ "$linha" == "$id ("* ]] || return 2
  [[ "$linha" == *") "* ]] || return 2
  resto=${linha##*) }
  [[ "$resto" != *")"* && "$resto" != *$'\n'* ]] || return 2
  read -r -a c <<< "$resto"
  (( ${#c[@]} >= 20 )) || return 2
  [[ "${c[0]}" =~ ^[A-Za-z]$ && "${c[1]}" =~ ^[0-9]+$ && "${c[19]}" =~ ^[0-9]+$ ]] || return 2
  PROC_ESTADO=${c[0]} PROC_PPID=${c[1]} PROC_INICIO=${c[19]}
  return 0
}

proc_campos() {
  PROC_ESTADO="" PROC_PPID="" PROC_INICIO=""
  [[ "$1" =~ ^[1-9][0-9]*$ ]] || return 2
  proc_ler_stat "/proc/$1/stat" "$1"
}

# proc_threads <pid> (A16-03, 17ª etapa): define PROC_THREADS com o campo "Threads:" de /proc/<pid>/status, que o
# kernel tira de signal->nr_threads: todas as threads do grupo que ainda não foram liberadas, inclusive a principal
# quando ela já é zumbi (o líder só é liberado depois que a última thread sai). Ler esse número é uma leitura só do
# kernel, ao contrário de listar /proc/<pid>/task e depois ler cada thread: um processo que troca de thread sem parar
# (cada uma cria a sucessora e sai) escapa da listagem, mas nunca fica com menos de duas threads (a principal zumbi e
# a atual). No status, o nome do processo vem escapado pelo kernel (uma quebra de linha vira "\n"), então só uma
# linha começa com "Threads:"; nenhuma, mais de uma ou um valor fora do formato → 2. Mesmos códigos de proc_ler_stat.
proc_threads() {
  local arq texto linha achou=0
  PROC_THREADS=""
  [[ "$1" =~ ^[1-9][0-9]*$ ]] || return 2
  arq=/proc/$1/status
  [ -e "$arq" ] || return 1
  { texto=$(< "$arq"); } 2>/dev/null || { [ -e "$arq" ] && return 2; return 1; }
  [ -n "$texto" ] || { [ -e "$arq" ] && return 2; return 1; }
  while IFS= read -r linha; do
    if [[ "$linha" == Threads:* ]]; then
      (( achou )) && return 2
      [[ "$linha" =~ ^Threads:[[:blank:]]+([0-9]+)$ ]] || return 2
      achou=1
      PROC_THREADS=${BASH_REMATCH[1]}
    fi
  done <<< "$texto"
  (( achou )) || return 2
  return 0
}
