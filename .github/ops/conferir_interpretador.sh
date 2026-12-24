#!/bin/bash
# Auditoria 12 (A12-04): o interpretador que os workflows usam (PY = /usr/bin/python3 -I -B -X pycache_prefix=...) é do
# root, e o binário real e cada pasta acima dele só o root grava. Chamado no começo de cada job que roda Python. Só usa
# caminhos absolutos do sistema (nada do PATH do runner). 14ª etapa (A13-07): também o site-packages do sistema e os .pth.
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
# A13-07 (14ª etapa): -I não desliga o site-packages DO SISTEMA, e os .pth dele rodam antes de qualquer script. Toda
# pasta do sys.path (e cada pasta acima dela) e todo .pth nelas precisam ser do root sem escrita de grupo/outros.
import os, stat
def ruim(p):
    p = os.path.realpath(p)
    while True:
        st = os.stat(p)
        if st.st_uid != 0 or (st.st_mode & 0o022 and not (stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX)):
            return f"{p} (uid {st.st_uid}, {oct(stat.S_IMODE(st.st_mode))})"
        if p == "/":
            return None
        p = os.path.dirname(p)
problemas = []
for d in [x for x in sys.path if x and os.path.exists(x)]:
    r = ruim(d)
    if r:
        problemas.append(f"pasta do sys.path {d}: {r}")
    if os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            if n.endswith(".pth"):
                r = ruim(os.path.join(d, n))
                if r:
                    problemas.append(f".pth {os.path.join(d, n)}: {r}")
if problemas:
    print("::error::interpretador com site-packages não confiável: " + "; ".join(problemas[:5]))
    raise SystemExit(1)
print("interpretador conferido:", sys.executable, sys.version.split()[0], f"({len(sys.path)} pastas do sys.path conferidas)")'
