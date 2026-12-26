#!/usr/bin/env python3
"""Testes do validador de patch da Central (.github/ops/validate_patch.py).

Gera patches reais com git numa cópia temporária do repositório e confere o que é aceito/recusado.
Uso: python3 tests/seguranca/validate_patch_test.py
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
import shutil
import subprocess
import sys
import tempfile
# A13-07 (14ª etapa): os filhos Python deste teste usam o interpretador atual com as mesmas proteções do PY
PY_T = [sys.executable, "-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode"]

# Auditoria 9 (A9-08): todo arquivo temporário deste processo (diffs, JSON, worktrees) fica numa pasta própria, removida
# no fim, também quando o processo é interrompido (SIGTERM/SIGHUP). Nada vai para /tmp solto; nada de outra execução é
# tocado.
import atexit as _atexit  # noqa: E402
import signal as _signal  # noqa: E402
def _ao_sinal_testes(n, _f):
    """A16-01 (16ª etapa): SIGTERM/SIGHUP viram SystemExit (a limpeza do finally roda). O CPython pode descartar esse
    SystemExit quando o handler roda dentro de uma finalização (mesma causa do A10-05); por isso fica armado um SIGALRM
    de 15s que remove a pasta temporária deste processo e sai com 128 + sinal de qualquer jeito (os worktrees que
    sobrarem são recuperados por cenarios.recuperar_arvores, A12-11)."""
    def _forcar(*_a):
        shutil.rmtree(getattr(tempfile, "_nexo_pasta", "") or "/nao-existe", ignore_errors=True)
        os._exit(128 + n)
    _signal.signal(_signal.SIGALRM, _forcar)
    _signal.alarm(15)
    sys.exit(128 + n)


if not getattr(tempfile, "_nexo_pasta", None):
    tempfile._nexo_pasta = tempfile.mkdtemp(prefix="nexo-testes-")
    tempfile.tempdir = tempfile._nexo_pasta
    _atexit.register(shutil.rmtree, tempfile._nexo_pasta, True)
    for _s in (_signal.SIGTERM, _signal.SIGHUP):
        if _signal.getsignal(_s) in (_signal.SIG_DFL, None):
            _signal.signal(_s, _ao_sinal_testes)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VALIDATOR = os.path.join(ROOT, ".github", "ops", "validate_patch.py")
passed = failed = 0


def sh(*a, cwd):
    return subprocess.run(list(a), cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_patch(change):
    """Aplica `change(dir)` numa cópia limpa e devolve o patch no formato do workflow."""
    import cenarios as C   # A12-11: worktree com identidade do dono, recuperável se este processo morrer no meio
    with C.arvore_temporaria() as wt:
        change(wt)
        sh("git", "add", "-A", cwd=wt)
        p = sh("git", "diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", cwd=wt)
        path = tempfile.mktemp(suffix=".diff")
        open(path, "w").write(p)
        return path


def run(patch, ensaio=False):
    out = tempfile.mktemp(suffix=".json")
    args = [*PY_T, VALIDATOR, patch, out] + (["--ensaio"] if ensaio else [])
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    return r.returncode, json.load(open(out))


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print("  ✓", name)
    else:
        failed += 1
        print("  ✗", name)


def write(rel, text, mode=None):
    def f(wt):
        p = os.path.join(wt, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "a" if os.path.exists(p) else "w").write(text)
        if mode:
            os.chmod(p, mode)
    return f


def run_all():
    """Roda todos os casos; devolve quantos falharam."""
    print("# Validador de patch")
    code, r = run(make_patch(write("src/lib/ensaio/ensaio.ts", "\n// ok\n")))
    check("aceita mudança em src/", code == 0 and r["ok"] and r["files"][0]["path"] == "src/lib/ensaio/ensaio.ts")
    check("calcula linhas pelo git", r["files"][0]["added"] >= 1)
    code, r = run(make_patch(write("tests/unit.test.ts", "\n// novo teste\n")), ensaio=True)
    check("ensaio aceita tests/unit.test.ts", code == 0 and r["ok"])

    for rel, why in [
        (".github/workflows/x.yml", ".github"), (".github/ops/validate_patch.py", "o próprio validador"),
        (".claude/settings.json", ".claude"), (".husky/pre-commit", "hook"), ("package.json", "package.json"),
        ("tsconfig.json", "tsconfig"), ("eslint.config.mjs", "eslint"), (".gitattributes", ".gitattributes"),
        ("src/lib/ops/monitor.ts", "a própria Central"), ("src/app/api/ops/callback/route.ts", "rota da Central"),
        ("src/app/api/cron/ops-monitor/route.ts", "cron da Central"), ("README.md", "fora das pastas"),
        ("vercel.json", "vercel.json"), ("scripts/x.sh", "fora das pastas"),
    ]:
        code, r = run(make_patch(write(rel, "\nx\n")))
        check(f"recusa {why} ({rel})", code != 0 and not r["ok"])

    code, r = run(make_patch(write("src/lib/auth.ts", "\n// x\n")), ensaio=True)
    check("ensaio recusa arquivo fora de src/lib/ensaio", code != 0)
    code, r = run(make_patch(write("src/lib/x.sh", "#!/bin/sh\necho oi\n", 0o755)))
    check("recusa arquivo executável", code != 0)


    def symlink(wt):
        os.symlink("/etc/passwd", os.path.join(wt, "src", "link.ts"))


    code, r = run(make_patch(symlink))
    check("recusa link simbólico", code != 0)


    def binary(wt):
        open(os.path.join(wt, "src", "x.bin.ts"), "wb").write(bytes(range(256)))


    code, r = run(make_patch(binary))
    check("recusa binário", code != 0)


    def delete(wt):
        os.remove(os.path.join(wt, "src", "lib", "utils.ts"))


    code, r = run(make_patch(delete))
    check("recusa apagar arquivo", code != 0)


    def rename(wt):
        sh("git", "mv", "src/lib/utils.ts", "src/lib/utils2.ts", cwd=wt)


    code, r = run(make_patch(rename))
    check("recusa renomear", code != 0)

    mig = sorted(f for f in os.listdir(os.path.join(ROOT, "supabase", "migrations")) if f.endswith(".sql"))[0]
    code, r = run(make_patch(write(f"supabase/migrations/{mig}", "\n-- x\n")))
    check("recusa editar migração existente", code != 0)
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    import cenarios as C
    code, r = run(make_patch(write(f"supabase/migrations/{C.ts_mig(1)}_nova.sql", "alter table public.leads add column x text;\n")))
    check("aceita migração nova e envia o conteúdo para a classificação", code == 0 and "patch" in r["files"][0])

    evil = tempfile.mktemp(suffix=".diff")
    open(evil, "w").write("diff --git a/.git/hooks/pre-commit b/.git/hooks/pre-commit\nnew file mode 100644\n--- /dev/null\n+++ b/.git/hooks/pre-commit\n@@ -0,0 +1 @@\n+echo pwned\n")
    code, r = run(evil)
    check("recusa patch escrito à mão mirando .git/hooks", code != 0)
    for p in (".GIT/config", "src/.Git/hooks/post-checkout", "node_modules/typescript/lib/tsc.js", ".GitHub/workflows/x.yml"):
        hand = tempfile.mktemp(suffix=".diff")
        open(hand, "w").write(f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-a\n+b\n")
        code, r = run(hand)
        check(f"recusa {p} (maiúsculas/minúsculas e node_modules)", code != 0)
    evil2 = tempfile.mktemp(suffix=".diff")
    open(evil2, "w").write("diff --git a/src/../.git/config b/src/../.git/config\n--- a/src/../.git/config\n+++ b/src/../.git/config\n@@ -1 +1 @@\n-a\n+b\n")
    code, r = run(evil2)
    check("recusa caminho com ..", code != 0)
    empty = tempfile.mktemp(suffix=".diff")
    open(empty, "w").write("")
    code, r = run(empty)
    check("patch vazio é aceito como 'sem alteração'", code == 0 and r["files"] == [])

    print(f"\n{passed} passaram, {failed} falharam")
    return failed


def test_validador_de_patch():
    """Entrada para o pytest."""
    assert run_all() == 0


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
