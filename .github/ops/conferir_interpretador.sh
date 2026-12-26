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
# A14-04 (15ª etapa): a conferência roda com -S, então o módulo site NÃO é inicializado e nenhum .pth é executado aqui.
# As pastas que o site processaria depois (no PY real, sem -S) são calculadas por site.getsitepackages() — que só monta
# caminhos — e cada .pth é LIDO como texto, nunca executado: o arquivo e as pastas que ele acrescenta ao sys.path
# precisam ser do root sem escrita de grupo/outros. Recusado = nada executou (nenhum .pth antes da validação).
/usr/bin/python3 -I -S -B -X pycache_prefix=/dev/null/sem-bytecode -c '
import sys
assert sys.flags.isolated and sys.flags.no_user_site and sys.flags.ignore_environment and sys.flags.dont_write_bytecode, "flags"
assert sys.flags.no_site, "-S"
assert sys.pycache_prefix == "/dev/null/sem-bytecode", "pycache_prefix"
assert "sitecustomize" not in sys.modules and "usercustomize" not in sys.modules, "site carregado"
import os, stat
assert os.path.realpath(sys.executable) == os.path.realpath("/usr/bin/python3"), f"interpretador inesperado: {sys.executable}"
import site   # com -S, importar site não chama site.main(): nenhum .pth é processado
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
# um venv mudaria o prefixo e as pastas do site: o interpretador conferido é o do sistema, sem pyvenv.cfg
exe_dir = os.path.dirname(os.path.realpath(sys.executable))
for cfg in (os.path.join(exe_dir, "pyvenv.cfg"), os.path.join(os.path.dirname(exe_dir), "pyvenv.cfg"),
            os.path.join(os.path.dirname("/usr/bin/python3"), "pyvenv.cfg"), "/usr/pyvenv.cfg"):
    if os.path.lexists(cfg):
        problemas.append(f"pyvenv.cfg presente ({cfg}): o interpretador não é o do sistema")
sitedirs = [d for d in site.getsitepackages() if os.path.isdir(d)]
pastas = list(dict.fromkeys([x for x in sys.path if x and os.path.exists(x)] + sitedirs))
nth = 0
for d in sitedirs:
    for n in sorted(os.listdir(d)):
        if not n.endswith(".pth"):
            continue
        f = os.path.join(d, n)
        nth += 1
        r = ruim(f)
        if r:
            problemas.append(f".pth {f}: {r}")
            continue
        try:
            linhas = open(f, "rb").read().decode("utf-8", "replace").splitlines()
        except OSError as e:
            problemas.append(f".pth {f} ilegível: {e}")
            continue
        for l in linhas:
            l = l.strip()
            if not l or l.startswith("#") or l.startswith(("import ", "import\t")):
                continue   # linha import: roda no PY real; o arquivo já é do root sem escrita de outros (base de confiança A10-02)
            extra = os.path.join(d, l)
            if os.path.exists(extra):
                pastas.append(extra)
for d in dict.fromkeys(pastas):
    r = ruim(d)
    if r:
        problemas.append(f"pasta do sys.path {d}: {r}")
if problemas:
    print("::error::interpretador com site-packages não confiável: " + "; ".join(problemas[:5]))
    raise SystemExit(1)
print("interpretador conferido:", sys.executable, sys.version.split()[0], f"({len(set(pastas))} pastas e {nth} .pth conferidos sem executar)")'
