#!/usr/bin/env python3
"""Testa a validação independente do ops-publicar (.github/ops/publicar.py) com um GitHub simulado.

Uso: python3 tests/seguranca/publicar_test.py   (também roda pelo pytest)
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
import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.join(ROOT, ".github", "ops"))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
os.environ.setdefault("GITHUB_REPOSITORY", "dono/repo")
os.environ.setdefault("GH_TOKEN", "x")
os.environ.setdefault("INV_ID", "00000000-0000-4000-8000-000000000000")

import publicar  # noqa: E402

publicar.REPO = "dono/repo"  # na CI o GITHUB_REPOSITORY real já existe; o teste usa um repositório simulado

SHA = "a" * 40
MERGED = "b" * 40
GATE = {"pr_number": 7, "tested_sha": SHA, "files": ["src/lib/a.ts", "tests/unit.test.ts"], "title": "Corrige X"}


def world():
    return {
        "protected": True,
        "pr": {"state": "open", "merged": False, "base": {"ref": "main"}, "user": {"login": "github-actions[bot]"},
               "head": {"sha": SHA, "ref": "autofix/abc-1", "repo": {"full_name": "dono/repo"}}},
        "files": ["tests/unit.test.ts", "src/lib/a.ts"],
        "checks": [{"status": "completed", "conclusion": "success", "app": {"id": 15368}, "head_sha": SHA, "check_suite": {"id": 99}}],
        "runs": {99: [{"path": ".github/workflows/ci.yml", "head_sha": SHA, "event": "workflow_dispatch", "conclusion": "success",
                       "repository": {"full_name": "dono/repo"}, "head_repository": {"full_name": "dono/repo"}}]},
        "ci_blob": {"main": "ci1", SHA: "ci1"},
        "merge": (200, {"merged": True, "sha": MERGED}),
    }


def run(w, gate=GATE):
    calls, sent = [], []

    def gh(method, path, body=None):
        calls.append((method, path, body))
        if method == "GET" and path.endswith("/branches/main"):
            return 200, {"protected": w["protected"]}
        if method == "GET" and "/files" in path:
            return 200, [{"filename": f, "status": w.get("file_status", "modified")} for f in w["files"]]
        if method == "GET" and "/contents/.github/workflows/ci.yml" in path:
            ref = path.split("ref=")[1]
            return (200, {"sha": w["ci_blob"][ref]}) if ref in w["ci_blob"] else (404, {})
        if method == "GET" and "/actions/runs?check_suite_id=" in path:
            suite = int(path.split("check_suite_id=")[1].split("&")[0])
            return 200, {"workflow_runs": w["runs"].get(suite, [])}
        if method == "GET" and "/check-runs" in path:
            return 200, {"check_runs": w["checks"]}
        if method == "GET" and "/pulls/" in path:
            return 200, w["pr"]
        if method == "PUT" and path.endswith("/merge"):
            return w["merge"]
        return 200, {}

    def post(path, body):
        sent.append(body)
        return 200, {"ok": True}

    publicar.gh, publicar.post = gh, post
    publicar.MERGED.clear()
    publicar.publicar(copy.deepcopy(gate))
    merges = [c for c in calls if c[0] == "PUT"]
    closed = any(c[0] == "PATCH" and c[2] == {"state": "closed"} for c in calls)
    return sent[-1], merges, closed


passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print("  ✓", name)
    else:
        failed += 1
        print("  ✗", name)


def run_all():
    global passed, failed
    passed = failed = 0
    print("# ops-publicar: validação independente antes do merge")

    cb, merges, closed = run(world())
    check("caminho feliz: merge preso ao SHA testado", len(merges) == 1 and merges[0][2]["sha"] == SHA and merges[0][2]["merge_method"] == "squash")
    check("caminho feliz: avisa 'published' com o SHA do merge", cb["phase"] == "published" and cb["merged_sha"] == MERGED and not closed)

    def divergence(name, mutate):
        w = world()
        mutate(w)
        cb, merges, closed = run(w)
        check(f"{name}: sem merge, PR fechado, aprovação invalidada", not merges and closed and cb["phase"] == "invalidated")

    divergence("commit novo no PR", lambda w: w["pr"]["head"].update(sha="c" * 40))
    divergence("arquivo a mais no PR", lambda w: w.update(files=w["files"] + ["src/lib/auth.ts"]))
    divergence("PR de outro repositório (fork)", lambda w: w["pr"]["head"].update(repo={"full_name": "outro/repo"}))
    divergence("PR de branch que não é autofix/", lambda w: w["pr"]["head"].update(ref="feature/x"))
    divergence("PR aberto por outra pessoa", lambda w: w["pr"].update(user={"login": "alguem"}))
    divergence("PR para outra base", lambda w: w["pr"]["base"].update(ref="dev"))
    divergence("PR já fechado", lambda w: w["pr"].update(state="closed"))
    # Conferência independente com a política da main (mesmo que a Central tenha aprovado)
    # (a Central também lista o arquivo: prova que quem barra é a política, não a lista divergente)
    for proibido in ("tests/seguranca/guardioes.test.ts", ".github/ops/politica.json", "src/lib/ops/shared.ts", "package.json", "README.md", "src/../.github/x"):
        w = world()
        w["files"] = w["files"] + [proibido]
        cb, merges, closed = run(w, {**GATE, "files": GATE["files"] + [proibido]})
        check(f"PR com arquivo em área protegida pela política ({proibido}): sem merge, invalidado",
              not merges and closed and cb["phase"] == "invalidated" and "área protegida" in str(cb.get("error", "")))
    for st in ("removed", "renamed", "copied"):
        w = world()
        w["file_status"] = st
        cb, merges, closed = run(w)
        check(f"PR com arquivo {st}: sem merge, invalidado", not merges and closed and cb["phase"] == "invalidated" and "não permitida" in str(cb.get("error", "")))
    w = world()
    w["merge"] = (409, {"message": "Head branch was modified"})
    cb, merges, closed = run(w)
    check("PR mudou durante o merge (GitHub recusa o sha, 409): PR fechado, aprovação invalidada", closed and cb["phase"] == "invalidated")

    def soft(name, mutate):
        w = world()
        mutate(w)
        cb, merges, closed = run(w)
        return cb, merges, closed

    cb, merges, closed = soft("ci", lambda w: w.update(checks=[{"status": "in_progress", "conclusion": None, "app": {"id": 15368}}]))
    check("CI ainda rodando: sem merge, sem fechar o PR, 'publish_failed'", not merges and not closed and cb["phase"] == "publish_failed")
    cb, merges, _ = soft("ci falsa", lambda w: w["checks"][0]["app"].update(id=999))
    check("check 'testes' de outro app não vale", not merges and cb["phase"] == "publish_failed")
    cb, merges, _ = soft("outro workflow", lambda w: w["runs"][99][0].update(path=".github/workflows/falso.yml"))
    check("'testes' de outro workflow do GitHub Actions não vale", not merges and cb["phase"] == "publish_failed")
    cb, merges, _ = soft("fork", lambda w: w["runs"][99][0].update(head_repository={"full_name": "atacante/repo"}))
    check("'testes' de execução vinda de fork não vale", not merges and cb["phase"] == "publish_failed")
    cb, merges, _ = soft("outro sha", lambda w: w["checks"][0].update(head_sha="d" * 40))
    check("'testes' de outro commit não vale", not merges and cb["phase"] == "publish_failed")
    w = world()
    w["ci_blob"][SHA] = "ci-alterado"
    cb, merges, closed = run(w)
    check("ci.yml do commit diferente do da main: sem merge, PR fechado, invalidado", not merges and closed and cb["phase"] == "invalidated")
    cb, merges, _ = soft("sem proteção", lambda w: w.update(protected=False))
    check("main sem proteção: publicação bloqueada", not merges and cb["phase"] == "publish_failed" and "protegida" in cb["error"])
    cb, merges, closed = soft("proteção recusa", lambda w: w.update(merge=(405, {"message": "Required status check \"testes\" is expected."})))
    check("GitHub recusa o merge (proteção): 'publish_failed', PR fica aberto", cb["phase"] == "publish_failed" and not closed)

    cb, merges, closed = run(world(), {**GATE, "tested_sha": "xyz"})
    check("pedido da Central inválido: sem merge", not merges and cb["phase"] == "invalidated")
    print(f"\n{passed} passaram, {failed} falharam")
    return failed


def test_publicar():
    assert run_all() == 0


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
