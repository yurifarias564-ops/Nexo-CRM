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
import os
import sys
_SEM_BYTECODE = "/dev/null/sem-bytecode"
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.pycache_prefix == _SEM_BYTECODE):
    os.execv(sys.executable, [sys.executable, "-I", "-B", "-X", "pycache_prefix=" + _SEM_BYTECODE, os.path.abspath(__file__), *sys.argv[1:]])
sys.dont_write_bytecode = True
sys.pycache_prefix = _SEM_BYTECODE
import json
import os
import shutil
import subprocess
import sys
import tempfile

# Auditoria 9 (A9-08): todo arquivo temporário deste processo (diffs, JSON, worktrees) fica numa pasta própria, removida
# no fim, também quando o processo é interrompido (SIGTERM/SIGHUP). Nada vai para /tmp solto; nada de outra execução é
# tocado.
import atexit as _atexit  # noqa: E402
import signal as _signal  # noqa: E402
if not getattr(tempfile, "_nexo_pasta", None):
    tempfile._nexo_pasta = tempfile.mkdtemp(prefix="nexo-testes-")
    tempfile.tempdir = tempfile._nexo_pasta
    _atexit.register(shutil.rmtree, tempfile._nexo_pasta, True)
    for _s in (_signal.SIGTERM, _signal.SIGHUP):
        if _signal.getsignal(_s) in (_signal.SIG_DFL, None):
            _signal.signal(_s, lambda n, f: sys.exit(128 + n))

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VALIDATOR = os.path.join(ROOT, ".github", "ops", "validate_patch.py")
passed = failed = 0


def sh(*a, cwd):
    return subprocess.run(list(a), cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_patch(change):
    """Aplica `change(dir)` numa cópia limpa e devolve o patch no formato do workflow."""
    wt = tempfile.mkdtemp(prefix="vp-")
    shutil.rmtree(wt)
    sh("git", "worktree", "add", "--detach", "-q", wt, "HEAD", cwd=ROOT)
    try:
        change(wt)
        sh("git", "add", "-A", cwd=wt)
        p = sh("git", "diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", cwd=wt)
        path = tempfile.mktemp(suffix=".diff")
        open(path, "w").write(p)
        return path
    finally:
        sh("git", "worktree", "remove", "--force", wt, cwd=ROOT)


def run(patch, ensaio=False):
    out = tempfile.mktemp(suffix=".json")
    args = [sys.executable, VALIDATOR, patch, out] + (["--ensaio"] if ensaio else [])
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
    code, r = run(make_patch(write("supabase/migrations/20990101000000_nova.sql", "alter table public.leads add column x text;\n")))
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
