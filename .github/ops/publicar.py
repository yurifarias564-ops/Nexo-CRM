#!/usr/bin/env python3
"""Publica (merge) ou fecha o PR de uma correção. Uso: publicar.py <publicar|fechar> <gate.json>

Roda no ops-publicar com o GITHUB_TOKEN do próprio workflow (contents/pull-requests: write).
Esse token NÃO é administrador nem está em lista de exceção: a proteção da main vale para ele
(PR obrigatório, check "testes" obrigatório e atualizado, sem push direto, sem force push).

Validação independente, antes do merge (tudo contra a API do GitHub, não contra o que a Central diz):
  1. a main está protegida;
  2. o PR está aberto, com base main, vindo de uma branch autofix/ deste repositório, criado pelo bot do Actions;
  3. o commit do PR é exatamente o SHA testado;
  4. os arquivos do PR são exatamente os testados;
  5. o check "testes" passou nesse commit E veio da CI confiável: execução do workflow
     .github/workflows/ci.yml deste repositório, no SHA exato, com o arquivo ci.yml desse commit
     idêntico ao da main. (A regra da main só amarra nome + app "GitHub Actions"; qualquer outro
     workflow com um job "testes" geraria um check de mesmo nome — este passo recusa esses.)
O merge é pedido com sha=<SHA testado>: se o PR mudar no meio, o GitHub recusa.
Qualquer divergência → PR fechado e aprovação invalidada. Falha que não é divergência
(ex.: CI ainda rodando) → nada publicado, a Central registra "falhou" e o dono pode pedir de novo.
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
import re
import sys
import urllib.error
import urllib.request

import politica
from central import post

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
REPO = os.environ["GITHUB_REPOSITORY"]
SHA = re.compile(r"^[0-9a-f]{40}$")
ACTIONS_APP_ID = 15368  # github-actions
CI_PATH = ".github/workflows/ci.yml"
CI_EVENTS = ("workflow_dispatch", "pull_request", "push")
MERGED = {}  # preenchido assim que o GitHub confirma o merge


class Divergente(Exception):
    """O PR não é mais o que foi testado/aprovado."""


class Falhou(Exception):
    """Não deu para publicar agora (sem divergência)."""


def gh(method, path, body=None):
    req = urllib.request.Request(
        API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"], "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}


def get(path):
    status, data = gh("GET", path)
    if status != 200:
        raise Falhou(f"GitHub respondeu {status} em {path.split('?')[0]}")
    return data


def pr_files(n):
    files, page = [], 1
    while True:
        batch = get(f"/repos/{REPO}/pulls/{n}/files?per_page=100&page={page}")
        for f in batch:
            # Remover, renomear ou copiar nunca passa (o validador já recusa; aqui é a conferência independente)
            if f.get("status") not in ("added", "modified") or f.get("previous_filename"):
                raise Divergente(f"o PR {f.get('status')} {f.get('filename')}: operação não permitida ao agente")
        files += [f["filename"] for f in batch]
        if len(batch) < 100:
            return files
        page += 1
        if page > 5:
            raise Divergente("PR com arquivos demais")


def check_pr(g):
    n, tested, expected = g.get("pr_number"), g.get("tested_sha") or "", g.get("files") or []
    if not isinstance(n, int) or not SHA.match(tested) or not expected:
        raise Divergente("pedido da Central incompleto")
    if get(f"/repos/{REPO}/branches/main").get("protected") is not True:
        raise Falhou("a main não está protegida: publicação bloqueada")
    pr = get(f"/repos/{REPO}/pulls/{n}")
    if pr.get("state") != "open" or pr.get("merged"):
        raise Divergente("o PR não está aberto")
    if pr["base"]["ref"] != "main":
        raise Divergente("o PR não aponta para a main")
    if (pr["head"].get("repo") or {}).get("full_name") != REPO or not pr["head"]["ref"].startswith("autofix/"):
        raise Divergente("o PR não vem de uma branch autofix/ deste repositório")
    if (pr.get("user") or {}).get("login") != "github-actions[bot]":
        raise Divergente("o PR não foi aberto pelo workflow da Central")
    if pr["head"]["sha"] != tested:
        raise Divergente("o PR recebeu commits depois dos testes")
    arquivos = pr_files(n)
    if sorted(arquivos) != sorted(expected):
        raise Divergente("os arquivos do PR não são os testados")
    # Conferência independente com a política da main (o agente não alcança politica.json)
    pol = politica.carregar()
    for f in arquivos:
        z = politica.zona(pol, f)
        if z.get("acao") == "recusar" or politica.checar_caminho(pol, f):
            raise Divergente(f"o PR mexe em área protegida pela política ({f})")
    if not trusted_ci_passed(tested):
        raise Falhou("o check obrigatório 'testes' da CI confiável ainda não passou neste commit")
    return n, tested


def blob_sha(path, ref):
    status, data = gh("GET", f"/repos/{REPO}/contents/{path}?ref={ref}")
    return data.get("sha") if status == 200 and isinstance(data, dict) else None


def trusted_ci_passed(sha):
    """Só aceita o 'testes' gerado pelo ci.yml confiável, no SHA exato."""
    main_ci = blob_sha(CI_PATH, "main")
    if not main_ci or blob_sha(CI_PATH, sha) != main_ci:
        raise Divergente("o ci.yml deste commit não é o da main")
    runs = get(f"/repos/{REPO}/commits/{sha}/check-runs?check_name=testes&per_page=50").get("check_runs", [])
    for r in runs:
        if (r.get("app") or {}).get("id") != ACTIONS_APP_ID or r.get("head_sha") != sha:
            continue
        if r.get("status") != "completed" or r.get("conclusion") != "success":
            continue
        suite = (r.get("check_suite") or {}).get("id")
        if not isinstance(suite, int):
            continue
        for w in get(f"/repos/{REPO}/actions/runs?check_suite_id={suite}&per_page=5").get("workflow_runs", []):
            if (w.get("path") == CI_PATH and w.get("head_sha") == sha and w.get("event") in CI_EVENTS
                    and (w.get("repository") or {}).get("full_name") == REPO
                    and (w.get("head_repository") or {}).get("full_name") == REPO
                    and w.get("conclusion") == "success"):
                return True
    return False


def close_pr(n, motivo):
    gh("POST", f"/repos/{REPO}/issues/{n}/comments", {"body": f"Fechado pela Central de Autonomia: {motivo}"})
    status, _ = gh("PATCH", f"/repos/{REPO}/pulls/{n}", {"state": "closed"})
    return status == 200


def callback(phase, **extra):
    body = {"investigation_id": os.environ["INV_ID"], "phase": phase, "run_url": os.environ.get("RUN_URL"), **extra}
    status, data = post("/api/ops/callback", body)
    print("retorno:", status, phase)
    if status != 200:
        raise SystemExit(f"A Central recusou o retorno: {str(data.get('error', ''))[:300]}")


def publicar(g):
    try:
        n, tested = check_pr(g)
        status, data = gh("PUT", f"/repos/{REPO}/pulls/{n}/merge", {
            "sha": tested, "merge_method": "squash",
            "commit_title": str(g.get("title") or "Autonomia")[:200] + f" (#{n})",
        })
        if status == 409:
            raise Divergente("o PR mudou durante a publicação")
        if status != 200 or not data.get("merged") or not SHA.match(data.get("sha") or ""):
            raise Falhou(f"o GitHub recusou o merge ({status}): {str(data.get('message', ''))[:200]}")
    except Divergente as e:
        n = g.get("pr_number")
        if isinstance(n, int):
            close_pr(n, str(e))
        callback("invalidated", error=str(e)[:500])
        return
    except Falhou as e:
        callback("publish_failed", error=str(e)[:500])
        return
    MERGED["sha"] = data["sha"]
    print("publicado:", data["sha"])
    callback("published", merged_sha=data["sha"])


def fechar(g):
    n = g.get("pr_number")
    if isinstance(n, int):
        pr = get(f"/repos/{REPO}/pulls/{n}")
        if pr.get("state") == "open" and pr["head"]["ref"].startswith("autofix/") and (pr["head"].get("repo") or {}).get("full_name") == REPO:
            close_pr(n, str(g.get("motivo") or "rejeitada")[:200])
    callback("closed")


def main():
    acao, gate_file = sys.argv[1], sys.argv[2]
    with open(gate_file, encoding="utf-8") as f:
        g = json.load(f)
    if acao == "publicar":
        try:
            publicar(g)
        except SystemExit:
            raise
        except Exception as e:
            if MERGED.get("sha"):  # o merge aconteceu: a Central precisa saber disso, não de "falhou"
                callback("published", merged_sha=MERGED["sha"])
            else:  # nada publicado: a Central sai de "em andamento"
                callback("publish_failed", error=f"erro inesperado no workflow: {type(e).__name__}")
            raise
    elif acao == "fechar":
        fechar(g)
    else:
        raise SystemExit("ação inválida")


if __name__ == "__main__":
    main()
