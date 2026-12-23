#!/usr/bin/env python3
"""Envia o resultado do workflow para a Central (/api/ops/callback), autenticado por OIDC.

Uso: callback.py <finished|rolled_back|rollback_failed>
(o ops-publicar manda o próprio retorno: publicar.py)

Autenticação: um token OIDC assinado pelo GitHub é pedido no momento do envio (central.py), e só
funciona em jobs com `id-token: write` (nenhum deles executa código da IA). A Central confere
assinatura, repositório, branch, evento (workflow_dispatch), workflow e a execução liberada.
O endereço da Central é fixo em central.py.

O que é confiável vem deste job (status dos jobs, arquivos calculados do patch, SHA testado,
PR). O texto da IA (causa, plano...) e o consumo vêm do artefato do job "investigar" e são
tratados pela Central apenas como texto para exibir.
"""
# Auditoria 10 (A10-04): antes de importar qualquer módulo do disco, o processo se reexecuta isolado (-I: sem PYTHON*,
# sem site do usuário, sem o diretório do script no caminho), sem gravar bytecode (-B) e com o cache de bytecode num
# caminho que não pode existir (-X pycache_prefix): um .pyc plantado em __pycache__, um PYTHONPATH/PYTHONSTARTUP ou um
# módulo com nome da biblioteca padrão ao lado do script não carregam. os e sys não vêm do disco (sys é embutido, os é
# congelado no interpretador). Importado como módulo (pelo autoteste), só fixa o cache de bytecode.
# Auditoria 12 (A12-04): isto é a SEGUNDA barreira. Chamado como "python3 script", o site já rodou antes desta linha
# (usercustomize, .pth do usuário, sitecustomize por PYTHONPATH): por isso os workflows chamam o interpretador
# absoluto já com -I -B -X pycache_prefix (variável PY), e o executor faz o mesmo com os filhos (PY_FILHO).
import os
import sys
_SEM_BYTECODE = "/dev/null/sem-bytecode"
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.pycache_prefix == _SEM_BYTECODE):
    os.execv(sys.executable, [sys.executable, "-I", "-B", "-X", "pycache_prefix=" + _SEM_BYTECODE, os.path.abspath(__file__), *sys.argv[1:]])
sys.dont_write_bytecode = True
sys.pycache_prefix = _SEM_BYTECODE
# Auditoria 12 (A12-06): os módulos do próprio mecanismo (.github/ops e tests/seguranca deste repositório) são
# resolvidos POR CAMINHO, antes de qualquer outra busca: um homônimo no site-packages, num sys.path manipulado ou ao
# lado do script nunca os substitui. Nomes da biblioteca padrão (e yaml, que tem carregador próprio) ficam de fora:
# um json.py plantado nessas pastas não é mapeado.
if not any(getattr(_b, "_nexo_confiaveis", False) for _b in sys.meta_path):
    import importlib.abc as _abc
    import importlib.util as _iu

    class _Confiaveis(_abc.MetaPathFinder):
        _nexo_confiaveis = True

        def __init__(self, mapa):
            self.mapa = mapa

        def find_spec(self, nome, caminho=None, alvo=None):
            p = self.mapa.get(nome)
            return _iu.spec_from_file_location(nome, p) if p else None

    _raiz = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    _mapa = {}
    for _d in (os.path.join(_raiz, ".github", "ops"), os.path.join(_raiz, "tests", "seguranca")):
        for _n in (sorted(os.listdir(_d)) if os.path.isdir(_d) else []):
            _m = _n[:-3]
            if _n.endswith(".py") and _m.isidentifier() and _m not in sys.stdlib_module_names and _m != "yaml" and os.path.isfile(os.path.join(_d, _n)):
                _mapa.setdefault(_m, os.path.join(_d, _n))
    sys.meta_path.insert(0, _Confiaveis(_mapa))
import json
import os
import sys

from central import post


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def read_text(path, limit):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()[-limit:]
    except Exception:
        return None


def finished_body():
    body = {"phase": "finished"}
    investigar = os.environ.get("INVESTIGAR")
    status = os.environ.get("STATUS") or ""
    res = read_json("/tmp/ia/result.json", {}) or {}
    body["result"] = {k: str(v)[:5000] for k, v in res.items() if k in (
        "root_cause", "plan", "fix_summary", "tests_run", "recurrence_risk", "prevention", "monitor_rule") and v}
    usage = read_json("/tmp/ia/usage.json", {}) or {}
    u = usage.get("usage") or {}
    body["usage"] = {
        "input_tokens": sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
        "output_tokens": int(u.get("output_tokens") or 0),
        "cost_usd": float(usage.get("total_cost_usd") or 0),
    }
    tests = read_text("/tmp/testes.txt", 15000)
    if tests:
        body["tests_output"] = tests

    if investigar != "success":
        body["phase"] = "failed"
        body["error"] = f"O job 'investigar' terminou como '{investigar}' (veja a execução)."
        return body
    if status == "recusado":
        body["tests_ok"] = False
        body["rejected"] = (read_text("/tmp/error.txt", 1000) or "patch recusado").strip()
        return body
    if status == "sem_alteracao":
        return body
    files = read_json("/tmp/files.json", []) or []
    body["files"] = files[:100]
    # Hash da política com que o validador (versão da main) classificou os arquivos
    pol_sha = (read_json("/tmp/files-check.json", {}) or {}).get("politica_sha")
    if isinstance(pol_sha, str) and len(pol_sha) == 64:
        body["politica_sha"] = pol_sha
    if status == "testes_falharam":
        body["tests_ok"] = False
        return body
    if status == "pronto" and os.environ.get("PR_OK") == "success":
        pr = read_json("/tmp/pr.json", {}) or {}
        body.update({
            "tests_ok": True, "tested_sha": os.environ["TESTED_SHA"], "branch": os.environ.get("BRANCH"),
            "pr_number": int(pr["number"]), "pr_url": pr["url"],
        })
        return body
    body["phase"] = "failed"
    body["error"] = (read_text("/tmp/error.txt", 1000) or f"Falha ao publicar o PR (status {status or 'vazio'}).").strip()
    return body


def main():
    phase = sys.argv[1]
    if phase == "finished":
        body = finished_body()
    elif phase in ("rolled_back", "rollback_failed"):
        body = {"phase": phase, "revert_sha": os.environ.get("REVERT_SHA") or None, "revert_pr_url": os.environ.get("REVERT_PR_URL") or None,
                "error": (read_text("/tmp/error.txt", 1500) or None) if phase == "rollback_failed" else None}
        body = {k: v for k, v in body.items() if v is not None}
    else:
        raise SystemExit("fase inválida")
    body["investigation_id"] = os.environ["INV_ID"]
    body["run_url"] = os.environ.get("RUN_URL")

    status, data = post("/api/ops/callback", body)
    print("retorno:", status, body["phase"])
    if status != 200:
        raise SystemExit(f"A Central recusou o retorno: {str(data.get('error', ''))[:300]}")


if __name__ == "__main__":
    main()
