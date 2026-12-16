#!/usr/bin/env python3
"""Testa a validação independente do ops-publicar (.github/ops/publicar.py) com um GitHub simulado.

Uso: python3 tests/publicar_test.py   (também roda pelo pytest)
"""
import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".github", "ops"))
os.environ.setdefault("GITHUB_REPOSITORY", "dono/repo")
os.environ.setdefault("GH_TOKEN", "x")
os.environ.setdefault("INV_ID", "00000000-0000-4000-8000-000000000000")

import publicar  # noqa: E402

publicar.REPO = "dono/repo"  # na CI o GITHUB_REPOSITORY real já existe; o teste usa um repositório simulado

SHA = "a" * 40
MERGED = "b" * 40
GATE = {"pr_number": 7, "tested_sha": SHA, "files": ["src/a.ts", "tests/unit.test.ts"], "title": "Corrige X"}


def world():
    return {
        "protected": True,
        "pr": {"state": "open", "merged": False, "base": {"ref": "main"}, "user": {"login": "github-actions[bot]"},
               "head": {"sha": SHA, "ref": "autofix/abc-1", "repo": {"full_name": "dono/repo"}}},
        "files": ["tests/unit.test.ts", "src/a.ts"],
        "checks": [{"status": "completed", "conclusion": "success", "app": {"id": 15368}}],
        "merge": (200, {"merged": True, "sha": MERGED}),
    }


def run(w, gate=GATE):
    calls, sent = [], []

    def gh(method, path, body=None):
        calls.append((method, path, body))
        if method == "GET" and path.endswith("/branches/main"):
            return 200, {"protected": w["protected"]}
        if method == "GET" and "/files" in path:
            return 200, [{"filename": f} for f in w["files"]]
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
    cb, merges, _ = soft("ci falsa", lambda w: w.update(checks=[{"status": "completed", "conclusion": "success", "app": {"id": 999}}]))
    check("check 'testes' de outro app não vale", not merges and cb["phase"] == "publish_failed")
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
