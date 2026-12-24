#!/bin/bash
# A14-01 (15ª etapa): leitura segura de /proc/<pid>/stat para os scripts do PostgreSQL de teste. Para usar com "source";
# define a função proc_campos e nada mais.
#
# O segundo campo de /proc/<pid>/stat é o nome do processo (comm) entre parênteses, e esse nome é escolhido pelo próprio
# processo: pode ter espaços, ")" e até quebra de linha (até 15 bytes). Separar a linha inteira por espaços (cut, awk)
# deixa um processo com nome forjado ditar o PPID e o início que os scripts leem — foi assim que a 14ª auditoria se
# passou pela execução dona. O formato certo: tudo até o ÚLTIMO ") " é "pid (comm)"; os campos depois dele (estado, ppid,
# ..., início) não podem conter ")".
#
# proc_campos <pid>
#   devolve 0 e define PROC_ESTADO, PROC_PPID e PROC_INICIO (campos 3, 4 e 22) quando o processo existe e a linha está
#   no formato esperado; 1 quando o processo não existe; 2 quando o arquivo existe mas está fora do formato (quem chama
#   deve falhar fechado: não é "processo morto").
proc_campos() {
  local pid=$1 linha resto
  local -a c
  PROC_ESTADO="" PROC_PPID="" PROC_INICIO=""
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 2
  [ -e "/proc/$pid/stat" ] || return 1
  # lê o arquivo inteiro (com eventuais quebras de linha no nome), não só a primeira linha
  linha=$(cat -- "/proc/$pid/stat" 2>/dev/null) || { [ -e "/proc/$pid" ] && return 2; return 1; }
  [ -n "$linha" ] || { [ -e "/proc/$pid" ] && return 2; return 1; }
  [[ "$linha" == "$pid ("* ]] || return 2
  [[ "$linha" == *") "* ]] || return 2
  resto=${linha##*) }
  [[ "$resto" != *")"* && "$resto" != *$'\n'* ]] || return 2
  read -r -a c <<< "$resto"
  (( ${#c[@]} >= 20 )) || return 2
  [[ "${c[0]}" =~ ^[A-Za-z]$ && "${c[1]}" =~ ^[0-9]+$ && "${c[19]}" =~ ^[0-9]+$ ]] || return 2
  PROC_ESTADO=${c[0]} PROC_PPID=${c[1]} PROC_INICIO=${c[19]}
  return 0
}
