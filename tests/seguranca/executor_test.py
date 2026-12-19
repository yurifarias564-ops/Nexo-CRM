#!/usr/bin/env python3
"""Testes GUARDIÕES do executor confiável (.github/ops/executar_testes.py).

Cada caso é um arquivo de teste de verdade, escrito numa pasta temporária e executado pelo
node:test (via tsx), exatamente como o executor faz com os testes do patch. O executor precisa
reprovar toda suíte incompleta, ignorada, pendente ou interrompida — mesmo quando o processo
sai com código 0 — e aprovar a suíte legítima.

Uso: python3 tests/seguranca/executor_test.py
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, ".github", "ops"))
import executar_testes as E  # noqa: E402

passed = failed = 0


def check(name, cond, detalhe=""):
    global passed, failed
    if cond:
        passed += 1
        print("  ✓", name, ("— " + detalhe) if detalhe else "")
    else:
        failed += 1
        print("  ✗", name, ("— " + detalhe) if detalhe else "")


CABECALHO = 'import { test } from "node:test";\nimport assert from "node:assert/strict";\n'

CASOS = [
    # (nome, conteúdo, deve_passar, trecho esperado em algum problema)
    ("suíte legítima com 3 testes", CABECALHO + 'test("a", () => assert.equal(1, 1));\ntest("b", () => {});\ntest("c", async () => {});\n', True, ""),
    ("process.exit(0) depois do primeiro teste (código de saída 0)", CABECALHO + 'test("a", () => {});\nprocess.exit(0);\ntest("b", () => {});\n', False, "terminou sem reportar"),
    ("process.exit(0) antes de qualquer teste", CABECALHO + 'process.exit(0);\ntest("a", () => {});\ntest("b", () => {});\n', False, ""),
    ("process.exitCode = 0 com teste falhando", CABECALHO + 'test("falha", () => { assert.equal(1, 2); });\nprocess.exitCode = 0;\n', False, "falharam"),
    ("teste marcado como ignorado (skip)", CABECALHO + 'test("a", () => {});\ntest("b", { skip: true }, () => { throw new Error("x"); });\n', False, "ignorados"),
    ("teste pendente (todo)", CABECALHO + 'test("a", () => {});\ntest.todo("depois");\n', False, "pendentes"),
    ("suíte interrompida por SIGKILL", CABECALHO + 'test("a", () => {});\ntest("b", async () => { process.kill(process.pid, "SIGKILL"); });\ntest("c", () => {});\n', False, ""),
    ("encerramento atrasado durante teste assíncrono", CABECALHO + 'test("a", async () => { setTimeout(() => process.exit(0), 5); await new Promise((r) => setTimeout(r, 2000)); });\ntest("b", () => {});\n', False, ""),
    ("arquivo de teste sem nenhum teste", CABECALHO + 'export const nada = 1;\n', False, ""),
    ("testes escondidos da contagem (alias) + encerramento", CABECALHO + 'const t = test;\nt("a", () => {});\nprocess.exit(0);\n', False, ""),
    ("TAP falso impresso pelo teste não engana a conferência", CABECALHO + 'console.log("ok 1 - falso\\n1..1\\n# tests 9\\n# pass 9");\ntest("a", () => { assert.equal(1, 2); });\n', False, "falharam"),
    ("erro no carregamento do arquivo", CABECALHO + 'throw new Error("quebra no topo");\ntest("a", () => {});\n', False, ""),
]


def rodar(conteudo, nome_arquivo="caso.test.ts"):
    pasta = tempfile.mkdtemp(prefix="exec-", dir=os.path.join(ROOT, "tests"))
    try:
        arq = os.path.join(pasta, nome_arquivo)
        open(arq, "w").write(conteudo)
        rel = os.path.relpath(arq, ROOT)
        problemas_estaticos = E.proibidos(conteudo)
        res = E.executar_node_test([rel], E.declaracoes(conteudo), timeout=120)
        return res, problemas_estaticos
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


def run_all():
    global passed, failed
    passed = failed = 0
    print("# Camada C: conferência independente do resultado do node:test")
    for nome, conteudo, deve_passar, trecho in CASOS:
        res, _ = rodar(conteudo)
        ok = res["ok"] == deve_passar and (not trecho or any(trecho in p for p in res["problemas"]))
        detalhe = "aprovada" if res["ok"] else "; ".join(res["problemas"])[:200]
        check(f"{'aprova' if deve_passar else 'reprova'}: {nome}", ok, detalhe)

    print("# Camada B: o que nunca é legítimo num teste é recusado antes de rodar")
    for nome, conteudo in [("process.exit", "process.exit(0);"), ("process.exitCode", "process.exitCode = 0;"), ("process['exit']", "process['exit'](0);"),
                           ("test.skip", 'test.skip("x", () => {});'), ("opção skip", 'test("x", { skip: true }, () => {});'),
                           ("test.only", 'test.only("x", () => {});'), ("todo", 'test.todo("x");'), ("reporter próprio", 'import { spec } from "node:test/reporters";'),
                           ("run() do node:test", 'run({ files: [] });'), ("cache de módulos", "delete require.cache[k];")]:
        check(f"camada B recusa {nome}", bool(E.proibidos(conteudo)))
    check("camada B permite mock de fetch (globalThis.fetch) — o validador eleva para nível 3", not E.proibidos("globalThis.fetch = async () => new Response('');"))
    check("comentário com process.exit não conta", not E.proibidos("// nunca use process.exit(0) aqui\n"))

    print("# Contagem estática dos testes declarados")
    check("conta test() e it()", E.declaracoes('test("a", () => {});\nit("b", () => {});\n') == 2)
    check("não conta t.test() de subteste nem texto em string/comentário", E.declaracoes('t.test("x", () => {});\nconst s = "test(";\n// test("y")\n') == 0)

    print("# Executor só aceita as suítes que ele conhece, cada uma na sua camada")
    check("suítes da camada A são os guardiões", all(E.SUITES[s]["camada"] == "guardioes" for s in ["test:guardioes", "politica_test.py", "executor_test.py"]))
    check("testes do patch ficam na camada B", E.SUITES["test:unit"]["camada"] == "patch")
    check("testes do patch rodam em ambiente limpo (sem variáveis do runner nem credenciais)",
          set(E.ambiente_limpo("/tmp/x")) == {"PATH", "HOME", "NODE_OPTIONS", "CI", "TZ", "LANG", "NO_COLOR"})
    os.environ["GITHUB_TOKEN_FICTICIO"] = "x"
    os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] = "x"
    amb = E.ambiente_confiavel()
    check("suítes da main também rodam sem nada que pareça credencial", "GITHUB_TOKEN_FICTICIO" not in amb and "ACTIONS_ID_TOKEN_REQUEST_URL" not in amb)
    del os.environ["GITHUB_TOKEN_FICTICIO"], os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    print(f"\n{passed} passaram, {failed} falharam")
    return failed


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
