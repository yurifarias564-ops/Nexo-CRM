#!/usr/bin/env python3
"""Monta a descrição do PR. O texto da IA é só exibido (sem menções nem HTML)."""
import json
import os
import re


def clean(v, n=3000):
    s = str(v or "—")[:n]
    s = s.replace("@", "@​")  # não notifica ninguém
    return re.sub(r"<[^>]*>", "", s)


r = {}
try:
    r = json.load(open("/tmp/ia/result.json", encoding="utf-8"))
except Exception:
    pass
files = json.load(open("/tmp/files.json"))
print("\n".join([
    "Correção preparada pela **Central de Autonomia**. Só é publicada pela Central, com o SHA testado.",
    "",
    f"**Commit testado:** `{os.environ.get('TESTED_SHA', '')}`",
    f"**Arquivos:** {', '.join('`' + f['path'] + '`' for f in files)}",
    "**Testes (job validar, sem credenciais):** typecheck, lint, unitários e banco aprovados ✅",
    "",
    "### Texto da IA (não verificado)",
    "**Causa raiz:** " + clean(r.get("root_cause")),
    "",
    "**O que mudou:** " + clean(r.get("fix_summary")),
    "",
    "**Prevenção:** " + clean(r.get("prevention")),
    "",
    "Execução: " + os.environ.get("RUN_URL", ""),
]))
