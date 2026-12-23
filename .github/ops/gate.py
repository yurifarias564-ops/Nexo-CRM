#!/usr/bin/env python3
"""Pergunta à Central se pode agir. Uso: gate.py <investigar|publicar|fechar|reverter> <saida.json>

Sai com erro se a Central recusar: o workflow para ali, sem fazer nada.
"""
# Auditoria 10 (A10-04): antes de importar qualquer módulo do disco, o processo se reexecuta isolado (-I: sem PYTHON*,
# sem site do usuário, sem o diretório do script no caminho), sem gravar bytecode (-B) e com o cache de bytecode num
# caminho que não pode existir (-X pycache_prefix): um .pyc plantado em __pycache__, um PYTHONPATH/PYTHONSTARTUP ou um
# módulo com nome da biblioteca padrão ao lado do script não carregam. os e sys não vêm do disco (sys é embutido, os é
# congelado no interpretador). Importado como módulo (pelo autoteste), só fixa o cache de bytecode.
import os
import sys
_SEM_BYTECODE = "/dev/null/sem-bytecode"
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.pycache_prefix == _SEM_BYTECODE):
    os.execv(sys.executable, [sys.executable, "-I", "-B", "-X", "pycache_prefix=" + _SEM_BYTECODE, os.path.abspath(__file__), *sys.argv[1:]])
sys.dont_write_bytecode = True
sys.pycache_prefix = _SEM_BYTECODE
import json
import os
import re
import sys

from central import post

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def main():
    kind, out = sys.argv[1], sys.argv[2]
    inv = os.environ.get("INV_ID", "")
    if kind not in ("investigar", "publicar", "fechar", "reverter") or not UUID.match(inv):
        raise SystemExit("pedido inválido")
    status, data = post("/api/ops/gate", {"investigation_id": inv, "kind": kind})
    if status != 200:
        raise SystemExit(f"A Central recusou ({status}): {str(data.get('error', ''))[:300]}")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f)
    print("liberado:", kind)


if __name__ == "__main__":
    main()
