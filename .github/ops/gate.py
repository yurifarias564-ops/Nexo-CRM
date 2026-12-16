#!/usr/bin/env python3
"""Pergunta à Central se pode agir. Uso: gate.py <investigar|publicar|fechar|reverter> <saida.json>

Sai com erro se a Central recusar: o workflow para ali, sem fazer nada.
"""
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
