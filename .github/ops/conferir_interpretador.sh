#!/bin/bash
# Auditoria 12 (A12-04): o interpretador que os workflows usam (PY = /usr/bin/python3 -I -B -X pycache_prefix=...) é do
# root, e o binário real e cada pasta acima dele só o root grava. Chamado no começo de cada job que roda Python. Só usa
# caminhos absolutos do sistema (nada do PATH do runner).
set -euo pipefail
real=$(/usr/bin/readlink -f /usr/bin/python3)
atual="$real"
while :; do
  read -r dono modo < <(/usr/bin/stat -Lc '%u %a' "$atual")
  if [ "$dono" != 0 ]; then echo "::error::$atual (interpretador) não é do root"; exit 1; fi
  if (( (8#$modo & 8#022) != 0 )); then echo "::error::$atual (interpretador) é gravável por grupo ou outros ($modo)"; exit 1; fi
  [ "$atual" = / ] && break
  atual=$(/usr/bin/dirname "$atual")
done
/usr/bin/python3 -I -B -X pycache_prefix=/dev/null/sem-bytecode -c '
import sys
assert sys.flags.isolated and sys.flags.no_user_site and sys.flags.ignore_environment and sys.flags.dont_write_bytecode, "flags"
assert sys.pycache_prefix == "/dev/null/sem-bytecode", "pycache_prefix"
print("interpretador conferido:", sys.executable, sys.version.split()[0])'
