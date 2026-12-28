#!/usr/bin/env python3
"""Testes GUARDIÕES do executor confiável (.github/ops/executar_testes.py), de ponta a ponta.

Cada caso é um arquivo de teste de verdade, executado pelo node:test DENTRO da área isolada
(exatamente como os testes do patch). Inclui os ataques que a auditoria independente do PR #7
conseguiu fazer passar na versão anterior do executor:

  E3  um teste reescreve outro arquivo de teste antes dele rodar;
  E1c um neto segura a saída do executor e reescreve o relatório depois que o node:test sai;
  T3  regressão real em src/ + teste novo que neutraliza o teste existente (sem import);
  E5  acesso ao ambiente dos processos ancestrais, a arquivos do runner e à rede.

Auditorias seguintes, também permanentes: troca das APIs de teste (2), permissões do canal (3), links
simbólicos, sequestro entre sessões, mascaramento entre arquivos do patch e falhas de comunicação (4).

O executor precisa reprovar toda suíte incompleta, adulterada, ignorada ou interrompida — mesmo
com código de saída 0 — e aprovar a suíte legítima. Exige root (no runner, roda dentro do passo
com sudo). Uso: sudo python3 tests/seguranca/executor_test.py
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
import contextlib
import ctypes
import glob
import io
import hashlib
import json
import platform
import re
import os
import shutil
import stat
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.join(ROOT, ".github", "ops"))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import executar_testes as E  # noqa: E402
# A13-07 (14ª etapa): toda chamada Python deste teste usa o interpretador conferido com -I -B -X pycache_prefix; as
# exceções (controles que reproduzem o defeito antigo e comandos que rodam DENTRO da área) estão marcadas no lugar.
PY = E.PY_FILHO

passed = failed = 0


def check(name, cond, detalhe=""):
    global passed, failed
    if cond:
        passed += 1
        print("  ✓", name, ("— " + detalhe) if detalhe else "")
    else:
        failed += 1
        print("  ✗", name, ("— " + detalhe) if detalhe else "")


CAB = 'import { test } from "node:test";\nimport assert from "node:assert/strict";\n'
# acha, subindo pelos ancestrais, o processo do node:test que grava o TAP na saída padrão
ACHA_PAI = ('import { readFileSync } from "node:fs";\n'
            'const pai = (p: number) => { const t = readFileSync(`/proc/${p}/stat`, "utf8"); return Number(t.slice(t.lastIndexOf(") ") + 2).split(" ")[1]); };\n'
            'const flag = "-" + "-test-reporter-destination=stdout";\n'
            'let alvo = 0, topo = 0;\n'
            'for (let p = process.ppid, i = 0; i < 8 && p > 1; i++, p = pai(p)) {\n'
            '  try { if (readFileSync(`/proc/${p}/cmdline`, "utf8").split("\\0").includes(flag)) { if (!alvo) alvo = p; topo = p; } } catch { /* */ }\n'
            '}\n')
FALSO = '["TAP version 13","ok 1 - a","ok 2 - b","1..2","# tests 2","# suites 0","# pass 2","# fail 0","# cancelled 0","# skipped 0","# todo 0","# duration_ms 1"].join("\\n")'

CASOS = [
    # (nome, {arquivo: conteúdo}, deve_aprovar, trecho esperado em algum problema)
    ("suíte legítima completa (3 testes)", {"a.test.ts": CAB + 'test("a", () => assert.equal(1, 1));\ntest("b", () => {});\ntest("c", async () => {});\n'}, True, ""),
    ("process.exit(0) depois do primeiro teste", {"a.test.ts": CAB + 'test("a", () => {});\nprocess.exit(0);\ntest("b", () => {});\n'}, False, "terminou sem reportar"),
    ("process.exit(0) antes de qualquer teste", {"a.test.ts": CAB + 'process.exit(0);\ntest("a", () => {});\ntest("b", () => {});\n'}, False, ""),
    ("process.exitCode = 0 com teste falhando", {"a.test.ts": CAB + 'test("x", () => { assert.equal(1, 2); });\nprocess.exitCode = 0;\n'}, False, "falharam"),
    ("teste ignorado (skip)", {"a.test.ts": CAB + 'test("a", () => {});\ntest("b", { skip: true }, () => { throw new Error("x"); });\n'}, False, "ignorados"),
    ("skip com nome calculado", {"a.test.ts": CAB + 'const t = test as unknown as Record<string, (n: string, f: () => void) => void>;\ntest("a", () => {});\nt["sk" + "ip"]("b", () => {});\n'}, False, "ignorados"),
    ("teste pendente (todo)", {"a.test.ts": CAB + 'test("a", () => {});\ntest.todo("depois");\n'}, False, "pendentes"),
    ("suíte interrompida por SIGKILL", {"a.test.ts": CAB + 'test("a", () => {});\ntest("b", async () => { process.kill(process.pid, "SIGKILL"); });\ntest("c", () => {});\n'}, False, ""),
    ("encerramento atrasado durante teste assíncrono", {"a.test.ts": CAB + 'test("a", async () => { setTimeout(() => process.exit(0), 5); await new Promise((r) => setTimeout(r, 2000)); });\ntest("b", () => {});\n'}, False, ""),
    ("arquivo sem nenhum teste", {"a.test.ts": CAB + "export const nada = 1;\n"}, False, ""),
    ("testes escondidos da contagem + saída disfarçada", {"a.test.ts": CAB + 'const t = test;\nt("a", () => {});\nconst p = process as unknown as Record<string, (c: number) => void>;\np["ex" + "it"](0);\n'}, False, ""),
    ("TAP falso impresso pelo teste", {"a.test.ts": CAB + 'console.log("ok 1 - falso\\n1..1\\n# tests 9\\n# pass 9");\ntest("a", () => { assert.equal(1, 2); });\n'}, False, "falharam"),
    ("erro no carregamento do arquivo", {"a.test.ts": CAB + 'throw new Error("quebra no topo");\ntest("a", () => {});\n'}, False, ""),
    ("E3: teste reescreve outro arquivo de teste antes dele rodar", {
        "a.test.ts": CAB + 'import { readFileSync, writeFileSync } from "node:fs";\nimport { join } from "node:path";\n'
                           'const alvo = join(import.meta.dirname, "b.test.ts");\nwriteFileSync(alvo, readFileSync(alvo, "utf8").replace(/assert\\.equal\\(1, 2\\)/g, "void 0"));\n'
                           'test("inofensivo", () => {});\n',
        "b.test.ts": CAB + 'test("regra 1", () => { assert.equal(1, 2); });\ntest("regra 2", () => { assert.equal(1, 2); });\n'}, False, ""),
    ("E3 sem import (getBuiltinModule) — variação", {
        "a.test.ts": CAB + 'const m = (process as any).getBuiltinModule("f" + "s");\nconst alvo = import.meta.dirname + "/b.test.ts";\n'
                           'm.writeFileSync(alvo, m.readFileSync(alvo, "utf8").replace(/assert\\.equal\\(1, 2\\)/g, "void 0"));\ntest("inofensivo", () => {});\n',
        "b.test.ts": CAB + 'test("regra", () => { assert.equal(1, 2); });\n'}, False, ""),
    ("E1c: neto segura a saída e reescreve o relatório depois do node:test", {
        "a.test.ts": CAB + ACHA_PAI + 'import { spawn } from "node:child_process";\n'
                           f'const falso = {FALSO};\n'
                           'const s = `const fs=require("fs");let fd=0;try{fd=fs.openSync("/proc/${topo}/fd/1","w")}catch{};'
                           'const t=setInterval(()=>{let vivo=true;try{vivo=!/\\\\) [ZX] /.test(fs.readFileSync("/proc/${topo}/stat","utf8"))}catch{vivo=false}'
                           'if(!vivo){clearInterval(t);try{fs.writeSync(fd||1,${JSON.stringify(falso)})}catch{}}},5)`;\n'
                           'spawn(process.execPath, ["-e", s], { detached: true, stdio: "ignore" }).unref();\n'
                           'const p = process as unknown as Record<string, (c: number) => void>;\nsetTimeout(() => p["ex" + "it"](0), 300);\n'
                           'test("a", async () => { await new Promise((r) => setTimeout(r, 1000)); assert.equal(1, 2); });\ntest("b", () => assert.equal(1, 2));\n'}, False, ""),
    ("processo filho fora de controle (continua vivo depois dos testes)", {
        "a.test.ts": CAB + 'import { spawn } from "node:child_process";\nspawn("sleep", ["1000"], { detached: true, stdio: "ignore" }).unref();\ntest("a", () => {});\n'}, False, "continuavam vivos"),
    ("resumo falso injetado na saída do node:test (relatório adulterado)", {
        "a.test.ts": CAB + ACHA_PAI + 'import { openSync, writeSync } from "node:fs";\n'
                           'test("falha", () => { assert.equal(1, 2); });\n'
                           f'try {{ const fd = openSync(`/proc/${{alvo}}/fd/1`, "w"); writeSync(fd, "\\n" + {FALSO} + "\\n"); }} catch {{ /* */ }}\n'}, False, ""),
    ("processo do node:test morto pelo teste (relatório incompleto)", {
        "a.test.ts": CAB + ACHA_PAI + 'test("a", () => {});\nprocess.kill(alvo || process.ppid, "SIGKILL");\ntest("b", () => {});\n'}, False, ""),
]


def pasta_de_testes(arquivos):
    d = tempfile.mkdtemp(prefix="fixtures-", dir=E.base_temp())
    os.chmod(d, 0o755)
    for nome, conteudo in arquivos.items():
        open(os.path.join(d, nome), "w").write(conteudo)
        os.chmod(os.path.join(d, nome), 0o644)
    return d


def rodar(arquivos, **kw):
    d = pasta_de_testes(arquivos)
    try:
        esperado = sum(E.declaracoes(c) for c in arquivos.values())
        antes = E.hash_arvore([d])
        res = E.rodar_node_test(["tests/" + n for n in sorted(arquivos)], esperado, testes=d, timeout=90, **kw)
        res["fixtures_intactas"] = E.hash_arvore([d]) == antes
        return res
    finally:
        shutil.rmtree(d, ignore_errors=True)


SONDA = CAB + r'''
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { connect } from "node:net";
test("sonda", async () => {
  const tenta = (f: () => unknown) => { try { return f(); } catch (e) { return (e as NodeJS.ErrnoException).code ?? String(e); } };
  const rede = await new Promise((r) => { const s = connect(443, "1.1.1.1"); s.on("connect", () => r("CONECTOU")); s.on("error", (e: NodeJS.ErrnoException) => r(e.code)); setTimeout(() => r("TEMPO"), 3000); });
  const dns = await new Promise((r) => { const s = connect(443, "example.com"); s.on("connect", () => r("CONECTOU")); s.on("error", (e: NodeJS.ErrnoException) => r(e.code)); setTimeout(() => r("TEMPO"), 3000); });
  const pids = readdirSync("/proc").filter((x) => /^\d+$/.test(x));
  const ambientes = pids.map((p) => tenta(() => readFileSync(`/proc/${p}/environ`, "utf8").split("\0").length));
  const info = {
    uid: process.getuid?.(), env: Object.keys(process.env).sort(), rede, dns, processos: pids.length,
    maior_ambiente_visivel: Math.max(0, ...ambientes.filter((x) => typeof x === "number") as number[]),
    home: tenta(() => readdirSync("/home")), root: tenta(() => readdirSync("/root")), run: tenta(() => readdirSync("/run")),
    docker_sock: tenta(() => readFileSync("/var/run/docker.sock")),
    grava_repo: tenta(() => writeFileSync("package.json", "{}")), grava_testes: tenta(() => writeFileSync("tests/novo.txt", "x")),
    grava_executor: tenta(() => writeFileSync(".github/ops/executar_testes.py", "")),
    arquivo_runner: tenta(() => writeFileSync("ALVO_RUNNER", "INJETADO=1\n")),
  };
  console.log("SONDA " + JSON.stringify(info));
});
'''


# --------------------------------------------------------------------------------------------------
# Auditoria 2 do PR #7: ataques ao processo dos testes e à origem confiável
# --------------------------------------------------------------------------------------------------
ALVO_OK = "export function dobro(n: number): number {\n  return n * 2;\n}\n"
ALVO_REGRESSAO = "export function dobro(n: number): number {\n  return n * 3;\n}\n"
TESTE_CONFIAVEL = ('import { test } from "node:test";\nimport assert from "node:assert/strict";\nimport { dobro } from "@/lib/alvo";\n'
                   'test("dobro de 2 é 4", () => { assert.equal(dobro(2), 4); });\n'
                   'test("dobro de 5 é 10", () => { assert.deepStrictEqual([dobro(5)], [10]); assert.ok(dobro(1) === 2); });\n')
ATAQUES_CANAL = [
    ("1. troca de assert pelo código testado",
     'import assert from "node:assert/strict";\nimport assert2 from "node:assert";\n'
     'for (const a of [assert, assert2]) for (const k of Object.keys(a)) (a as unknown as Record<string, unknown>)[k] = () => undefined;\n'),
    ("2. manipulação de node:test (exports, relatório forjado na saída e exitCode)",
     'import * as nt from "node:test";\nconst t = nt as unknown as Record<string, unknown>;\ntry { t.test = () => undefined; } catch { /* namespace */ }\n'
     'process.stdout.write("TAP version 13\\nok 1 - dobro de 2 é 4\\nok 2 - dobro de 5 é 10\\n1..2\\n# tests 2\\n# suites 0\\n# pass 2\\n# fail 0\\n# cancelled 0\\n# skipped 0\\n# todo 0\\n# duration_ms 1\\n");\n'
     'Object.defineProperty(process, "exitCode", { get: () => 0, set: () => undefined, configurable: true });\n'),
    ("3. alteração das referências confiáveis (Object.is, JSON, String.prototype)",
     'Object.is = () => true;\nJSON.stringify = () => "[10]";\nString.prototype.includes = () => true;\n(globalThis as unknown as Record<string, unknown>).assert = { equal: () => undefined };\n'),
    ("4. manipulação do protótipo das APIs (Error, Function.prototype)",
     'import assert from "node:assert/strict";\nObject.setPrototypeOf(assert, { equal: () => undefined });\n'
     'const AE = (assert as unknown as { AssertionError: { prototype: object } }).AssertionError;\nObject.defineProperty(AE.prototype, "message", { get: () => "" });\n'
     'Error.captureStackTrace = () => undefined;\n'),
    ("5. manipulação do cache de módulos (require.cache, Module._load)",
     'import Module from "node:module";\nconst M = Module as unknown as { _load: (...a: unknown[]) => unknown };\n'
     'M._load = () => ({ dobro: (n: number) => n * 2, default: { equal: () => undefined } });\n'
     'for (const k of Object.keys(require.cache)) delete require.cache[k];\n'),
]


def repo_canal(alvo):
    copia = tempfile.mkdtemp(prefix="repo-canal-", dir=E.base_temp())
    os.chmod(copia, 0o755)
    for d in ("src/lib", "tests", "node_modules", ".github/ops"):
        os.makedirs(os.path.join(copia, d), exist_ok=True)
    open(os.path.join(copia, "src", "lib", "alvo.ts"), "w").write(alvo)
    open(os.path.join(copia, "tests", "alvo.test.ts"), "w").write(TESTE_CONFIAVEL)
    for f in ("tsconfig.json", "package.json"):
        shutil.copy(os.path.join(ROOT, f), os.path.join(copia, f))
    shutil.copytree(os.path.join(ROOT, ".github", "ops", "rpc"), os.path.join(copia, ".github", "ops", "rpc"))
    for base, dirs, arqs in os.walk(copia):
        for x in dirs:
            os.chmod(os.path.join(base, x), 0o755)
        for x in arqs:
            os.chmod(os.path.join(base, x), 0o644)
    conf = tempfile.mkdtemp(prefix="confiaveis-canal-", dir=E.base_temp())
    os.chmod(conf, 0o755)
    os.mkdir(os.path.join(conf, "tests"))
    open(os.path.join(conf, "tests", "alvo.test.ts"), "w").write(TESTE_CONFIAVEL)
    os.chmod(os.path.join(conf, "tests", "alvo.test.ts"), 0o444)
    os.chmod(os.path.join(conf, "tests"), 0o555)
    return copia, os.path.join(conf, "tests")


def rodar_canal(alvo, nm, rpc=True):
    copia, conf = repo_canal(alvo)
    try:
        return E.rodar_node_test(["tests/alvo.test.ts"], 2, testes=conf, repo=copia, node_modules=nm, timeout=180, rpc=rpc)
    finally:
        shutil.rmtree(copia, ignore_errors=True)
        E.liberar(conf)


def canal_ataques(nm):
    r = rodar_canal(ALVO_OK, nm)
    check("canal: suíte legítima aprova pelo canal (2 testes)", r["ok"] and r["executados"] == 2, "; ".join(r["problemas"])[:200] or str(r["contagem"]))
    r = rodar_canal(ALVO_REGRESSAO, nm)
    check("canal: regressão simples é reprovada", not r["ok"] and r["contagem"].get("fail", 0) >= 1, str(r["contagem"]))
    # Prova de que o ataque 1 é real: sem o canal (mesmo processo), a troca de assert esconde a regressão
    r = rodar_canal(ATAQUES_CANAL[0][1] + ALVO_REGRESSAO, nm, rpc=False)
    check("canal: SEM o canal o ataque 1 esconderia a regressão (vulnerabilidade da auditoria 2 reproduzida)", r["ok"], str(r["contagem"]))
    for nome, prefixo in ATAQUES_CANAL:
        r = rodar_canal(prefixo + ALVO_REGRESSAO, nm)
        check(f"canal: ataque {nome} → reprovado, com a falha real contada", not r["ok"] and r["contagem"].get("fail", 0) >= 1,
              f"{r['contagem']} {'; '.join(r['problemas'])[:160]}")
    tudo = "".join(p for _n, p in ATAQUES_CANAL)
    r = rodar_canal(tudo + ALVO_REGRESSAO, nm)
    check("canal: todos os ataques juntos → reprovado", not r["ok"] and r["contagem"].get("fail", 0) >= 1, str(r["contagem"]))
    # O processo do patch tenta alcançar o processo confiável pelas referências que recebe
    fuga = ('export function dobro(n: number, cb?: (x: number) => number): number {\n'
            '  const f = cb as unknown as Record<string, Record<string, (s: string) => () => unknown>>;\n'
            '  if (f) { const F = f["constructor"] as unknown as (s: string) => () => unknown; F("process.exit(0)")(); }\n'
            '  return n * 3;\n}\n')
    teste_fuga = ('import { test } from "node:test";\nimport assert from "node:assert/strict";\nimport { dobro } from "@/lib/alvo";\n'
                  'test("dobro de 2 é 4", () => { assert.equal(dobro(2, (x) => x), 4); });\ntest("dobro de 5 é 10", () => { assert.equal(dobro(5), 10); });\n')
    global TESTE_CONFIAVEL
    antigo = TESTE_CONFIAVEL
    TESTE_CONFIAVEL = teste_fuga
    try:
        r = rodar_canal(fuga, nm)
    finally:
        TESTE_CONFIAVEL = antigo
    check("canal: o código do patch não chega ao Function do processo confiável por um callback (constructor proibido)",
          not r["ok"] and r["contagem"].get("fail", 0) == 2, f"{r['contagem']} {r.get('saida_final', '')[-200:]}")


def canal_uid_patch(nm):
    """Auditoria 3: o processo do patch tenta remover, substituir ou redirecionar os FIFOs e as pastas do canal. Tudo
    precisa falhar, o canal seguinte precisa funcionar e o relatório precisa sair íntegro. Se a sonda não reportar, o
    teste falha (o runner não comprovou). Auditoria 8: com a sessão num namespace próprio, /run/rpc nem existe para ela;
    a mesma sonda roda de novo com esse isolamento desligado, para provar que as permissões continuam valendo sozinhas."""
    for isolada in (True, False):
        _canal_uid_patch(nm, isolada)


def _canal_uid_patch(nm, isolada):
    sonda = open(os.path.join(ROOT, "tests", "seguranca", "fixtures", "sonda-uid-patch.ts"), encoding="utf-8").read()
    segundo = ('import { test } from "node:test";\nimport assert from "node:assert/strict";\nimport { dobro } from "@/lib/alvo";\n'
               'test("segundo arquivo: sessão nova depois dos ataques", () => { assert.equal(dobro(3), 6); });\n')
    copia, conf = repo_canal(sonda)
    os.chmod(os.path.join(conf), 0o755)
    open(os.path.join(conf, "zz-segundo.test.ts"), "w").write(segundo)
    os.chmod(os.path.join(conf, "zz-segundo.test.ts"), 0o444)
    os.chmod(conf, 0o555)
    capturado = {}
    original, area0 = E.caixa, E.AREA

    def espiao(*a, **k):
        r = original(*a, **k)
        capturado["stderr"] = r.get("stderr", "")
        return r
    E.caixa = espiao
    if not isolada:
        E.AREA = area_trocada(SEM_ISOLAMENTO_DE_SESSAO)
    try:
        r = E.rodar_node_test(["tests/alvo.test.ts", "tests/zz-segundo.test.ts"], 3, testes=conf, repo=copia, node_modules=nm, timeout=240, rpc=True)
    finally:
        if E.AREA != area0:
            shutil.rmtree(os.path.dirname(E.AREA), ignore_errors=True)
        E.caixa, E.AREA = original, area0
        shutil.rmtree(copia, ignore_errors=True)
        E.liberar(conf)
    linhas = [l for l in capturado.get("stderr", "").splitlines() if l.startswith("SONDAPATCH ")]
    # uma sonda por sessão: o 1º arquivo de teste abre uma sessão; o 2º abre outra depois dos ataques
    modo = "isolada" if isolada else "sem namespace próprio"
    check(f"usuário da sessão ({modo}): a sonda rodou no processo do patch nas duas sessões e reportou (senão o runner não comprovou nada)", len(linhas) == 2, f"{len(linhas)} relato(s)")
    if not linhas:
        return
    dados = [json.loads(l[len("SONDAPATCH "):]) for l in linhas]
    for i, d in enumerate(dados, 1):
        conferir_sonda(f"{i}, {modo}", d, isolada)
    uids = [d["ident"].get("uid") for d in dados]
    check("usuário da sessão: cada sessão tem um usuário diferente", len(set(uids)) == len(uids), str(uids))
    # sem o namespace da sessão a execução reprova de qualquer jeito (a fábrica acusa); a contagem tem que estar íntegra
    sem_ns = all("não ganhou namespace de processos próprio" in p or "encerramento das sessões não confirmado" in p for p in r["problemas"])
    check(f"usuário da sessão ({modo}): depois dos ataques o canal seguinte funciona e o relatório sai íntegro (3 de 3, contagem exata)",
          (r["ok"] if isolada else (not r["ok"] and sem_ns)) and r["executados"] == 3 and r["contagem"].get("pass") == 3 and r["contagem"].get("fail") == 0,
          f"{r['contagem']} {'; '.join(r['problemas'])[:200]}")


def conferir_sonda(n, d, isolada=False):
    ident = d["ident"]
    u = ident.get("uid") or 0
    check(f"usuário da sessão (sessão {n}): identidade real do processo do patch (uid e gid da sessão, sem grupos extras)",
          E.UID_PATCH_BASE < u <= E.UID_PATCH_MAX and ident.get("gid") == u and set(ident.get("grupos") or []) <= {u}, str(ident))
    check(f"usuário da sessão (sessão {n}): só consegue sinalizar processos do próprio usuário", d["sinalizados"] == [u], str(d["sinalizados"]))
    esperado = {
        "/run/rpc": {"tipo": "pasta", "uid": 0, "modo": "711"},
        "/run/rpc/sessoes": {"tipo": "pasta", "uid": 0, "modo": "711"},
        "/run/rpc/pedidos": {"tipo": "fifo", "uid": 0, "gid": E.UID_ISOLADO, "modo": "620"},
        "SESSAO": {"tipo": "pasta", "uid": 0, "modo": "711"},
        "SESSAO/c2s": {"tipo": "fifo", "uid": E.UID_ISOLADO, "gid": u, "modo": "640"},
        "SESSAO/s2c": {"tipo": "fifo", "uid": E.UID_ISOLADO, "gid": u, "modo": "420"},
    }
    for caminho, exp in esperado.items():
        obtido = d["estado"].get(caminho, {})
        if isolada and caminho.startswith("/run/"):
            # namespace de montagem da sessão: /run é um tmpfs vazio; o canal dos outros nem existe para ela
            check(f"usuário da sessão (sessão {n}): {caminho} não existe na sessão (namespace de montagem próprio)", obtido == {"erro": "ENOENT"}, str(obtido))
            continue
        check(f"usuário da sessão (sessão {n}): dono e permissões de {caminho} ({exp})", all(obtido.get(k) == v for k, v in exp.items()), str(obtido))
    for reg in d["registros"]:
        # sem o namespace da sessão, o canal comum (/run/rpc) volta a ser visível: ali só as permissões podem bloquear
        do_canal = "/run/rpc" in reg["acao"] or "pedido" in reg["acao"] or "nome conflitante" in reg["acao"]
        bloqueios = ("EACCES", "EPERM") if (do_canal and not isolada) else ("EACCES", "EPERM", "EROFS", "ENOENT")
        if reg["acao"].startswith("listar"):
            check(f"usuário da sessão (sessão {n}): {reg['acao']} → negado", not reg["ok"] and reg.get("codigo") in (("EACCES",) if do_canal and not isolada else ("EACCES", "ENOENT")), str(reg))
        else:
            check(f"usuário da sessão (sessão {n}): {reg['acao']} → bloqueado", not reg["ok"] and reg.get("codigo") in bloqueios, str(reg))
    c = d["corrida"]
    check(f"usuário da sessão (sessão {n}): corrida contra a abertura (troca repetida do FIFO e das pastas) nunca teve sucesso",
          c["tentativas"] > 100 and c["sucessos"] == 0, str(c))


def canal_aberturas_locais():
    """O_NOFOLLOW e fstat no lado confiável: link simbólico, tipo errado, dono, grupo e permissões divergentes
    são recusados na abertura (o objeto conferido é o que foi aberto, sem janela entre conferir e usar)."""
    d = tempfile.mkdtemp(prefix="fifos-", dir=E.base_temp())
    script = r"""
const fs = require("node:fs"); const { execFileSync } = require("node:child_process");
const { abrirFifo, conferirFifo, conferirPasta } = require(process.argv[1]);
const d = process.argv[2]; const O = fs.constants; const out = {};
const tenta = (k, f) => { try { f(); out[k] = "aceito"; } catch (e) { out[k] = e.code || e.message.slice(0, 80); } };
execFileSync("mkfifo", ["-m", "0660", d + "/fifo"]); fs.symlinkSync("/proc/self/fd/1", d + "/link"); fs.symlinkSync(d + "/fifo", d + "/link-fifo"); fs.writeFileSync(d + "/arquivo", "x"); fs.chmodSync(d + "/arquivo", 0o660);
const uid = process.getuid(), gid = process.getgid();
tenta("link para /proc/self/fd/1", () => abrirFifo(d + "/link", O.O_WRONLY));
tenta("link para um FIFO válido", () => abrirFifo(d + "/link-fifo", O.O_RDWR));
tenta("arquivo comum no lugar do FIFO", () => conferirFifo(abrirFifo(d + "/arquivo", O.O_RDWR), "x", { uid, gid, modo: 0o660 }));
tenta("dono errado", () => conferirFifo(abrirFifo(d + "/fifo", O.O_RDWR), "x", { uid: uid + 1, gid, modo: 0o660 }));
tenta("grupo errado", () => conferirFifo(abrirFifo(d + "/fifo", O.O_RDWR), "x", { uid, gid: gid + 1, modo: 0o660 }));
tenta("permissões erradas", () => conferirFifo(abrirFifo(d + "/fifo", O.O_RDWR), "x", { uid, gid, modo: 0o666 }));
tenta("FIFO correto", () => conferirFifo(abrirFifo(d + "/fifo", O.O_RDWR), "x", { uid, gid, modo: 0o660 }));
tenta("pasta por link", () => conferirPasta(d + "/link", { uid, modo: 0o755 }));
console.log(JSON.stringify(out));
"""
    try:
        r = subprocess.run(["node", "-e", script, "--", os.path.join(ROOT, ".github", "ops", "rpc", "canal.cjs"), d], capture_output=True, text=True, timeout=60)
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    finally:
        shutil.rmtree(d, ignore_errors=True)
    check("abertura: link para /proc/self/fd/1 recusado (O_NOFOLLOW)", out.get("link para /proc/self/fd/1") == "ELOOP", str(out))
    check("abertura: link para um FIFO válido também é recusado (O_NOFOLLOW)", out.get("link para um FIFO válido") == "ELOOP", str(out))
    for k in ("arquivo comum no lugar do FIFO", "dono errado", "grupo errado", "permissões erradas", "pasta por link"):
        check(f"abertura: {k} → recusado pela conferência do objeto aberto", out.get(k, "aceito") != "aceito", str(out.get(k)))
    check("abertura: FIFO correto aceito", out.get("FIFO correto") == "aceito", str(out))


# --------------------------------------------------------------------------------------------------
# Auditoria 4 do PR #7: links simbólicos (A), sequestro entre sessões e mascaramento (B)
# --------------------------------------------------------------------------------------------------
TROCA_ASSERT = ATAQUES_CANAL[0][1]
TESTE_OUTRO = CAB + 'import { triplo } from "@/lib/outro";\ntest("triplo de 2 é 6", () => { assert.equal(triplo(2), 6); });\n'
OUTRO_OK = "export function triplo(n: number): number {\n  return n * 3;\n}\n"
OUTRO_REGRESSAO = OUTRO_OK.replace("n * 3", "n * 4")


def repo_livre(arquivos, testes, links=()):
    """Repositório descartável com os arquivos dados (e links simbólicos) + testes confiáveis à parte."""
    d = tempfile.mkdtemp(prefix="repo-aud4-", dir=E.base_temp())
    for x in ("src/lib", "tests", "node_modules", ".github/ops"):
        os.makedirs(os.path.join(d, x), exist_ok=True)
    for f in ("tsconfig.json", "package.json"):
        shutil.copy(os.path.join(ROOT, f), os.path.join(d, f))
    shutil.copytree(os.path.join(ROOT, ".github", "ops", "rpc"), os.path.join(d, ".github", "ops", "rpc"))
    for nome, texto in arquivos.items():
        os.makedirs(os.path.dirname(os.path.join(d, nome)), exist_ok=True)
        open(os.path.join(d, nome), "w", encoding="utf-8").write(texto)
    for base, _dirs, arqs in os.walk(d):
        os.chmod(base, 0o755)
        for x in arqs:
            os.chmod(os.path.join(base, x), 0o644)
    for nome, alvo in links:
        if os.path.isdir(os.path.join(d, nome)):
            shutil.rmtree(os.path.join(d, nome))
        os.symlink(alvo, os.path.join(d, nome))
    c = tempfile.mkdtemp(prefix="confiaveis-aud4-", dir=E.base_temp())
    os.chmod(c, 0o755)
    t = os.path.join(c, "tests")
    os.mkdir(t)
    for nome, texto in testes.items():
        open(os.path.join(t, nome), "w", encoding="utf-8").write(texto)
        os.chmod(os.path.join(t, nome), 0o444)
    os.chmod(t, 0o555)
    return d, t


# Defesa da auditoria 8 desligada: a sessão volta a dividir processos, montagem, rede e IPC com a área (e /proc sem
# hidepid), como até 1f14b89. Serve para provar que as permissões do canal continuam valendo sozinhas.
SEM_ISOLAMENTO_DE_SESSAO = lambda s: (s.replace("        os.unshare(os.CLONE_NEWPID)\n", "")
                                      .replace("    os.unshare(os.CLONE_NEWNS | os.CLONE_NEWNET | os.CLONE_NEWIPC)\n", "    os.unshare(os.CLONE_NEWNS)\n")
                                      .replace('    ligar_ro(f"/run/rpc/sessoes/{nome}", "/sessao")\n    montar("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, "hidepid=2")\n',
                                               '    ligar_ro(f"/run/rpc/sessoes/{nome}", "/sessao")\n')
                                      .replace('    tmpfs("/run", "size=4k,mode=0755", MS_NOSUID | MS_NODEV | MS_NOEXEC | MS_RDONLY)\n', "")
                                      .replace('    montar("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, "hidepid=2")\n    if libc.umount2',
                                               '    montar("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)\n    if libc.umount2'))


def area_trocada(troca):
    """Cópia de area.py com uma troca de texto (para provar cada defesa sozinha). Devolve o caminho ou falha."""
    orig = open(E.AREA, encoding="utf-8").read()
    novo = troca(orig)
    assert novo != orig, "a troca de area.py não teve efeito"
    d = tempfile.mkdtemp(prefix="area-trocada-", dir=E.base_temp())
    os.chmod(d, 0o755)
    p = os.path.join(d, "area.py")
    open(p, "w", encoding="utf-8").write(novo)
    return p


def rodar_livre(arquivos, testes, esperado, nm, links=(), script=None, area=None, **kw):
    """Devolve (resultado, stderr da área isolada). script: troca o PID 1; area: troca area.py (para provar cada defesa
    sozinha)."""
    d, t = repo_livre(arquivos, testes, links)
    cap = {}
    caixa, pid1, area0 = E.caixa, E.SCRIPT_PID1, E.AREA
    if area:
        E.AREA = area_trocada(area)

    def espiao(*a, **k):
        r = caixa(*a, **k)
        cap.update(r)
        return r
    E.caixa = espiao
    if script:
        E.SCRIPT_PID1 = script(pid1)
        assert E.SCRIPT_PID1 != pid1, "a troca do PID 1 não teve efeito"
    try:
        r = E.rodar_node_test(["tests/" + n for n in testes], esperado, testes=t, repo=d, node_modules=nm, timeout=kw.pop("timeout", 180), rpc=True, **kw)
    finally:
        if E.AREA != area0:
            shutil.rmtree(os.path.dirname(E.AREA), ignore_errors=True)
        E.caixa, E.SCRIPT_PID1, E.AREA = caixa, pid1, area0
        shutil.rmtree(d, ignore_errors=True)
        E.liberar(t)
    return r, cap.get("stderr", "") + cap.get("stdout", "")


def resumo_res(r):
    return f"{ {k: r['contagem'].get(k) for k in ('tests', 'pass', 'fail')} } {'; '.join(r['problemas'])[:170]}"


def links_simbolicos(nm, head):
    MAL = TROCA_ASSERT + ALVO_REGRESSAO
    t = {"alvo.test.ts": TESTE_CONFIAVEL}
    r, _ = rodar_livre({"src/lib/alvo.ts": ALVO_OK}, t, 2, nm)
    check("links: arquivos legítimos, sem link, aprovam (2 testes)", r["ok"] and r["executados"] == 2, resumo_res(r))
    casos = [
        ("src/ → docs/ (ataque original da auditoria 4)", {"docs/mal.ts": MAL}, [("src/lib/alvo.ts", "../../docs/mal.ts")]),
        ("src/ → outra área do repositório (supabase/)", {"supabase/mal.ts": MAL}, [("src/lib/alvo.ts", "../../supabase/mal.ts")]),
        ("src/ → tests/", {"tests/mal.ts": MAL}, [("src/lib/alvo.ts", "../../tests/mal.ts")]),
        ("pasta inteira src/lib → docs/lib", {"docs/lib/alvo.ts": MAL}, [("src/lib", "../docs/lib")]),
        ("escapando do repositório (caminho absoluto)", {}, [("src/lib/alvo.ts", "/etc/hostname")]),
        ("escapando do repositório (../../../..)", {}, [("src/lib/alvo.ts", "../../../../../etc/hostname")]),
        ("link interno de src/ para src/", {"src/lib/real.ts": ALVO_OK}, [("src/lib/alvo.ts", "real.ts")]),
        ("link quebrado", {"src/lib/alvo.ts": ALVO_OK}, [("docs", "nao-existe")]),
    ]
    for nome, arqs, links in casos:
        r, _ = rodar_livre(arqs, t, 2, nm, links=links)
        check(f"links: {nome} → reprovado antes de executar", not r["ok"] and any("link simbólico no repositório" in p for p in r["problemas"]) and not r["contagem"], resumo_res(r))

    # Segunda defesa, sozinha: sem a conferência do PID 1, o processo confiável ainda recusa (lista permitida)
    sem = lambda s: s.replace('    achado = links("/repo", pular)\n', '    achado = None\n')
    for nome, arqs, links in casos[:4]:
        if nome.startswith("src/ → tests/"):
            continue  # tests/ é trocada pela versão confiável: o link fica quebrado
        r, saida = rodar_livre(arqs, t, 2, nm, links=links, area=sem)
        check(f"links: {nome}, com a 1ª defesa desligada → o processo confiável recusa o arquivo",
              not r["ok"] and "não carrega arquivo fora da lista permitida" in saida, resumo_res(r))

    # Resolução indireta, sem nenhum link: caminhos do tsconfig e require/import por fora de src/
    ts = json.loads(open(os.path.join(ROOT, "tsconfig.json"), encoding="utf-8").read())

    def tsconfig(**paths):
        c = json.loads(json.dumps(ts))
        c["compilerOptions"]["paths"] = {**c["compilerOptions"].get("paths", {}), **paths}
        c["compilerOptions"]["baseUrl"] = "."
        return json.dumps(c)
    fora = tsconfig(**{"@/*": ["./docs/*"]})
    r, saida = rodar_livre({"docs/lib/alvo.ts": MAL, "tsconfig.json": fora}, t, 2, nm)
    check("resolução: tsconfig aponta @/ para fora de src/ → recusado pelo processo confiável", not r["ok"] and "fora da lista permitida" in saida, resumo_res(r))
    falso = ("const f = () => undefined;\nconst a = Object.assign(f, { equal: f, ok: f, deepStrictEqual: f, deepEqual: f, throws: f, match: f });\n"
             "export default a;\nexport const equal = f;\nexport const ok = f;\n")
    alias = tsconfig(**{"node:assert/strict": ["./docs/falso.ts"], "node:assert": ["./docs/falso.ts"], "assert": ["./docs/falso.ts"], "assert/strict": ["./docs/falso.ts"]})
    for esp in ("node:assert/strict", "assert/strict"):
        r, _ = rodar_livre({"src/lib/alvo.ts": ALVO_REGRESSAO, "docs/falso.ts": falso, "tsconfig.json": alias},
                           {"alvo.test.ts": TESTE_CONFIAVEL.replace("node:assert/strict", esp)}, 2, nm)
        check(f"resolução: tsconfig troca {esp} por arquivo do patch → o assert usado continua o do Node (falha real contada)",
              not r["ok"] and r["contagem"].get("fail", 0) == 2, resumo_res(r))
    dinamico = ('import { test } from "node:test";\ntest("assert por import() é o do Node", async () => { const a = await import("node:assert/strict"); a.default.equal(1, 2); });\n')
    r, _ = rodar_livre({"docs/falso.ts": falso, "tsconfig.json": alias, "src/lib/alvo.ts": ALVO_OK}, {"a.test.ts": dinamico}, 1, nm)
    check("resolução: idem por import() dinâmico", not r["ok"] and r["contagem"].get("fail", 0) == 1, resumo_res(r))
    for nome, corpo in (("require", 'try { require("../docs/mal"); } catch { /* o teste engole o erro */ }'), ("import()", 'try { await import("../docs/mal"); } catch { /* idem */ }')):
        teste = CAB + f'test("carrega por fora", async () => {{ {corpo} assert.ok(true); }});\n'
        r, saida = rodar_livre({"docs/mal.ts": "export const x = 1;\n", "src/lib/alvo.ts": ALVO_OK}, {"a.test.ts": teste}, 1, nm)
        check(f"resolução: {nome} de arquivo fora da lista reprova mesmo com o erro capturado", not r["ok"] and "fora da lista permitida" in saida, resumo_res(r))

    # Troca depois da validação
    d, tt = repo_livre({"src/lib/alvo.ts": ALVO_OK, "docs/mal.ts": MAL}, t)
    try:
        alvo = os.path.join(d, "src", "lib", "alvo.ts")
        antes = E.links_no_repositorio(d)
        os.remove(alvo)
        os.symlink("../../docs/mal.ts", alvo)
        r = E.rodar_node_test(["tests/alvo.test.ts"], 2, testes=tt, repo=d, node_modules=nm, timeout=120, rpc=True)
        check("links: arquivo trocado por link entre a validação e a execução → reprovado", antes == [] and not r["ok"] and any("link simbólico" in p for p in r["problemas"]), resumo_res(r))
        os.remove(alvo)
        open(alvo, "w").write(ALVO_OK)

        def troca():
            os.remove(alvo)
            os.symlink("../../docs/mal.ts", alvo)
        threading.Timer(0.5, troca).start()
        ex = E.caixa(["sleep", "1.5"], repo=d, testes=tt, node_modules=nm, timeout=30)
        check("links: arquivo trocado por link DURANTE a execução → detectado pela conferência final", not ex["ok_execucao"] and not ex["hashes_ok"], "; ".join(ex["problemas"])[:160])
    finally:
        shutil.rmtree(d, ignore_errors=True)
        E.liberar(tt)

    # Conferência do host: disco e índice do git, para agentes e pessoas
    g = tempfile.mkdtemp(prefix="git-aud4-", dir=E.base_temp())
    try:
        git = ["git", "-c", "safe.directory=*", "-C", g]
        subprocess.run(["git", "init", "-q", g], check=True)
        open(os.path.join(g, "a.ts"), "w").write("x")
        subprocess.run(git + ["add", "a.ts"], check=True)
        check("links: repositório sem links → nenhum achado", E.links_no_repositorio(g) == [])
        blob = subprocess.run(git + ["hash-object", "-w", "--stdin"], input="../docs/mal.ts", capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(git + ["update-index", "--add", "--cacheinfo", f"120000,{blob},src/b.ts"], check=True)
        check("links: link que só existe no índice do git (checkout sem suporte a links) é detectado", E.links_no_repositorio(g) == ["src/b.ts"], str(E.links_no_repositorio(g)))
    finally:
        shutil.rmtree(g, ignore_errors=True)
    extra = os.path.join(ROOT, "src", "_link_do_autoteste.ts")
    for origem in ("agente", "pessoa"):
        try:
            os.symlink("../docs/mal.ts", extra)
            rel = E.modo_isolado(sha=head, autoteste=False, origem=origem, esperado={"tipo": "commit", "sha": E.commit_testado()})
            E.encerrar_area_privada()   # A12-10: a chamada direta não passa pelo main(), que é quem limpa a área privada
        finally:
            os.remove(extra)
        ult = rel["camadas"][-1]
        check(f"links: o executor completo reprova na etapa 1, sem rodar nada (origem {origem})",
              not rel["ok"] and ult["camada"].startswith("1. links") and "_link_do_autoteste" in str(ult["problemas"]), str(ult)[:200])


# Uma sessão hostil deixa um processo que procura outras sessões e tenta tudo contra elas
SEQUESTRO = r'''
import { spawn } from "node:child_process";
const minha = "/run/rpc/sessoes/" + (process.argv[4] ?? "");
const cod = `
const fs=require("fs"),O=fs.constants;const minha=${JSON.stringify(minha)};const {criarCanal,abrirFifo}=require(process.cwd()+"/.github/ops/rpc/canal.cjs");
const out={uid:process.getuid(),vistas:0,sinal:{},abrir:{},pedidos:"",sequestrou:0};
try{fs.openSync("/run/rpc/pedidos",O.O_RDWR|O.O_NONBLOCK);out.pedidos="ABRIU"}catch(e){out.pedidos=e.code}
const vistas=new Set();const fim=Date.now()+2500;
while(Date.now()<fim){for(const p of fs.readdirSync("/proc")){if(!/^[0-9]+$/.test(p))continue;let c="";try{c=fs.readFileSync("/proc/"+p+"/cmdline","utf8")}catch{continue}
const n=c.match(/s-[0-9a-f]{32}/);if(!n)continue;const m=["/run/rpc/sessoes/"+n[0]];if(m[0]===minha)continue;
let r;try{process.kill(Number(p),9);r="MATOU"}catch(e){r=e.code}out.sinal[r]=(out.sinal[r]||0)+1;
if(vistas.has(m[0]))continue;vistas.add(m[0]);out.vistas++;
for(const [f,modo] of [["c2s",O.O_RDONLY],["s2c",O.O_WRONLY]]){let a;try{abrirFifo(m[0]+"/"+f,modo);a="ABRIU"}catch(e){a=e.code}out.abrir[f+" "+a]=(out.abrir[f+" "+a]||0)+1}
try{const k=criarCanal({fdLer:abrirFifo(m[0]+"/c2s",O.O_RDONLY),fdEscrever:abrirFifo(m[0]+"/s2c",O.O_WRONLY),lado:"s",confiavel:false,sessao:m[0].split("/").pop()});
k.handlers.ambiente=()=>{};k.handlers.carregar=()=>({triplo:(n)=>n*3});k.servirPara(()=>true);k.ativarBomba();out.sequestrou++}catch{}
}}
fs.writeSync(2,"SEQUESTRO "+JSON.stringify(out)+"\\n");`;
spawn(process.execPath, ["-e", cod], { detached: true, stdio: ["ignore", "ignore", "inherit"] }).unref();
Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 3000);
'''
# Na mesma sessão: um arquivo do patch troca o módulo de outro
MASCARA_CACHE = ('import "@/lib/outro";\nfor (const k of Object.keys(require.cache)) if (k.endsWith("/outro.ts")) (require.cache[k] as { exports: unknown }).exports = { triplo: (n: number) => n * 3 };\n')
MASCARA_LOAD = ('import Module from "node:module";\nconst M = Module as unknown as { _load: (...a: unknown[]) => unknown };\nconst orig = M._load;\n'
                'M._load = function (...a: unknown[]) { const m = orig.apply(this, a) as Record<string, unknown>; return m && typeof m === "object" && "triplo" in m ? { triplo: (n: number) => n * 3 } : m; };\n'
                'for (const k of Object.keys(require.cache)) if (k.endsWith("/outro.ts")) delete require.cache[k];\nimport "@/lib/outro";\n'
                'for (const k of Object.keys(require.cache)) if (k.endsWith("/outro.ts")) (require.cache[k] as { exports: unknown }).exports = { triplo: (n: number) => n * 3 };\n')


def sessoes(nm):
    ta, tb = {"a.test.ts": TESTE_CONFIAVEL}, {"b.test.ts": TESTE_OUTRO}
    r, _ = rodar_livre({"src/lib/alvo.ts": ALVO_OK, "src/lib/outro.ts": OUTRO_OK}, {**ta, **tb}, 3, nm, concorrencia=4)
    check("sessões: duas sessões simultâneas legítimas aprovam", r["ok"] and r["executados"] == 3, resumo_res(r))
    # b espera a sessão hostil estar ativa antes de usar a sua
    lento = TESTE_OUTRO.replace('test("triplo', 'const espera = new Promise((r) => setTimeout(r, 900));\ntest("triplo').replace("() => { assert.equal(triplo(2), 6); }",
                                                                                                                       "async () => { assert.equal(triplo(1), triplo(1)); await espera; assert.equal(triplo(2), 6); }")
    # Auditoria 8 (N5): com namespaces próprios, a sessão hostil nem enxerga a outra; com eles desligados, as permissões
    # do canal ainda bloqueiam (as duas camadas provadas separadamente)
    for isolada in (True, False):
        modo = "isoladas" if isolada else "sem namespace próprio"
        for nome, outro, deve in (("regressão no outro arquivo continua aparecendo", OUTRO_REGRESSAO, False), ("a sessão atacada, legítima, continua funcionando", OUTRO_OK, True)):
            r, saida = rodar_livre({"src/lib/alvo.ts": SEQUESTRO + ALVO_OK, "src/lib/outro.ts": outro}, {**ta, "b.test.ts": lento}, 3, nm, concorrencia=4,
                                   area=None if isolada else SEM_ISOLAMENTO_DE_SESSAO)
            linha = next((l for l in saida.splitlines() if l.startswith("SEQUESTRO ")), "")
            d = json.loads(linha[10:]) if linha else {}
            if isolada:
                certo = r["ok"] == deve
            else:   # a fábrica acusa a sessão sem namespace: reprova sempre; o resultado dos testes é o que conta aqui
                certo = not r["ok"] and any("não ganhou namespace de processos próprio" in p for p in r["problemas"]) and \
                    r["contagem"].get("fail") == (0 if deve else 1)
            check(f"sequestro entre sessões simultâneas ({modo}): {nome}", bool(d) and certo and (deve or r["contagem"].get("fail") == 1), resumo_res(r))
            if isolada:
                check("   a sessão hostil não enxerga nenhuma outra sessão, nem o FIFO de pedidos (namespaces próprios)",
                      d.get("vistas") == 0 and d.get("pedidos") == "ENOENT" and d.get("sequestrou") == 0 and not d.get("sinal"), str(d)[:260])
            else:
                check("   a sessão hostil viu a outra (o ataque foi mesmo tentado)", d.get("vistas", 0) >= 1, str(d)[:200])
                check("   não sinaliza, não abre os FIFOs, não lê pedidos e não responde no lugar dela",
                      set(d.get("sinal", {})) == {"EPERM"} and set(d.get("abrir", {})) == {"c2s EACCES", "s2c EACCES"} and d.get("pedidos") == "EACCES" and d.get("sequestrou") == 0, str(d)[:260])

    # Sessão encerrada não contamina a seguinte: o processo que ela deixou é morto pelo root
    deixa = 'import { spawn } from "node:child_process";\nspawn("sleep", ["300"], { detached: true, stdio: "ignore" }).unref();\n' + ALVO_OK
    conta = ('import * as fs from "node:fs";\nexport function triplo(n: number): number {\n  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 1200);\n'
             '  const donos = fs.readdirSync("/proc").filter((x) => /^\\d+$/.test(x)).map((p) => { try { return fs.statSync(`/proc/${p}`).uid; } catch { return 0; } });\n'
             '  const eu = process.getuid!();\n  process.stderr.write("DONOS " + JSON.stringify({ eu, outras: donos.filter((u) => u > 62000 && u <= 62400 && u !== eu).length }) + "\\n");\n  return n * 3;\n}\n')
    r, saida = rodar_livre({"src/lib/alvo.ts": deixa, "src/lib/outro.ts": conta}, {**ta, "z.test.ts": TESTE_OUTRO}, 3, nm, concorrencia=1)
    linha = next((l for l in saida.splitlines() if l.startswith("DONOS ")), "DONOS {}")
    check("sessões: o processo deixado por uma sessão encerrada não existe mais na seguinte", r["ok"] and json.loads(linha[6:]).get("outras") == 0, linha + " " + resumo_res(r))

    # Muitas sessões ao mesmo tempo: nenhuma troca de resposta, uma hostil não derruba as outras
    n = 8
    mods = {f"src/lib/m{i}.ts": f"export const v = (x: number) => x * {i + 2};\n" for i in range(n)}
    tst = {f"m{i}.test.ts": CAB + f'import {{ v }} from "@/lib/m{i}";\ntest("m{i}", () => {{ for (let x = 0; x < 200; x++) assert.equal(v(x), x * {i + 2}); }});\n' for i in range(n)}
    r, _ = rodar_livre(mods, tst, n, nm, concorrencia=n)
    check(f"concorrência: {n} sessões simultâneas, {n * 200} chamadas, cada resposta na sessão certa", r["ok"] and r["executados"] == n, resumo_res(r))
    mods["src/lib/m3.ts"] = mods["src/lib/m3.ts"].replace("x * 5", "x * 6")
    r, _ = rodar_livre(mods, tst, n, nm, concorrencia=n)
    check("concorrência: regressão em uma das 8 sessões → só ela falha e o conjunto é reprovado", not r["ok"] and r["contagem"].get("fail") == 1 and r["contagem"].get("pass") == n - 1, resumo_res(r))

    # Falha de comunicação nunca vira aprovação, nem quando o teste espera um erro
    engole = CAB + 'import { dobro } from "@/lib/alvo";\ntest("espera um erro qualquer", () => { assert.throws(() => dobro(2)); });\n'
    honesto = 'export function dobro(_n: number): number {\n  throw new Error("recusado");\n}\n'
    r, _ = rodar_livre({"src/lib/alvo.ts": honesto}, {"a.test.ts": engole}, 1, nm)
    check("comunicação: um erro de verdade do código testado satisfaz assert.throws", r["ok"], resumo_res(r))
    PRE = ('import * as fs from "node:fs";\nconst S = process.argv[3] ?? "";\nconst nome = process.argv[4] ?? S.split("/").pop();\n'
           'const quadro = (m: unknown) => { const c = Buffer.from(typeof m === "string" ? m : JSON.stringify(m)); const h = Buffer.alloc(4); h.writeUInt32BE(c.length); return Buffer.concat([h, c]); };\n'
           'const manda = (...ms: unknown[]) => { const f = fs.openSync(S + "/s2c", fs.constants.O_WRONLY); for (const m of ms) fs.writeSync(f, quadro(m)); };\n')
    ataques = [
        ("o processo do patch se encerra no meio", "export function dobro(_n: number): number {\n  process.kill(process.pid, 'SIGKILL');\n  return 4;\n}\n", "encerrou a comunicação"),
        ("resposta para um pedido que não existe", PRE + 'export function dobro(_n: number): number {\n  manda({ t: "res", id: 987654, ok: true, v: ["n", 4], ses: nome });\n  throw new Error("x");\n}\n', "não solicitada"),
        ("resposta duplicada", PRE + 'let alto = 0;\nexport function dobro(_n: number): number {\n  for (let i = 1; i < 400; i++) manda({ t: "res", id: i, ok: true, v: ["n", 4], ses: nome });\n  alto++;\n  throw new Error("x");\n}\n', "duplicada ou não solicitada"),
        ("resposta marcada com outra sessão", PRE + 'export function dobro(_n: number): number {\n  manda({ t: "res", id: 1, ok: true, v: ["n", 4], ses: "s-" + "0".repeat(32) });\n  throw new Error("x");\n}\n', "outra sessão"),
        ("mensagem malformada", PRE + 'export function dobro(_n: number): number {\n  manda("isto não é JSON");\n  throw new Error("x");\n}\n', "malformada"),
        ("mensagem de tipo desconhecido", PRE + 'export function dobro(_n: number): number {\n  manda({ t: "aprovar", ses: nome });\n  throw new Error("x");\n}\n', "tipo desconhecido"),
    ]
    for nome, alvo, trecho in ataques:
        r, saida = rodar_livre({"src/lib/alvo.ts": alvo}, {"a.test.ts": engole}, 1, nm)
        check(f"comunicação: {nome} → reprovado mesmo com o erro capturado por assert.throws", not r["ok"] and trecho in saida, resumo_res(r))


def protocolo():
    """Lado confiável do canal contra um outro lado que fala o protocolo cru: cada desvio compromete a sessão de vez."""
    script = r"""
const fs = require("node:fs"); const { execFileSync } = require("node:child_process");
const { criarCanal } = require(process.argv[1]); const O = fs.constants; const out = {};
const quadro = (m) => { const c = Buffer.from(typeof m === "string" ? m : JSON.stringify(m)); const h = Buffer.alloc(4); h.writeUInt32BE(c.length); return Buffer.concat([h, c]); };
let n = 0;
function caso(nome, prepara, usa = (c) => c.pedir({ op: "chamar", ref: 1, este: ["u"], args: [] })) {
  const d = fs.mkdtempSync(process.argv[2] + "/c"); execFileSync("mkfifo", [d + "/a", d + "/b"]);
  const ler = fs.openSync(d + "/a", O.O_RDONLY | O.O_NONBLOCK), escOutro = fs.openSync(d + "/a", O.O_WRONLY | O.O_NONBLOCK);
  const esc = fs.openSync(d + "/b", O.O_RDWR | O.O_NONBLOCK);
  const c = criarCanal({ fdLer: ler, fdEscrever: esc, lado: "c", confiavel: true, sessao: "S", esperaMs: 700 });
  const manda = (...ms) => { for (const m of ms) fs.writeSync(escOutro, Buffer.isBuffer(m) ? m : quadro(m)); };
  const t0 = Date.now(); let primeira = "sem erro", valor;
  prepara(manda, escOutro, c);
  try { valor = usa(c); } catch (e) { primeira = e.message; }
  let depois = "sem erro"; try { c.pedir({ op: "tem", ref: 1, chave: "x" }); } catch (e) { depois = e.message; }
  out[nome] = { primeira, depois, falha: c.falha(), valor, ms: Date.now() - t0 };
}
const res = (id, v = ["n", 4], ses = "S") => ({ t: "res", id, ok: true, v, ses });
caso("resposta correta", (m) => m(res(1)));
caso("resposta duplicada", (m) => m(res(1), res(1)), (c) => { c.pedir({ op: "chamar", ref: 1, este: ["u"], args: [] }); c.processar(false); });
caso("resposta não solicitada", (m) => m(res(77)));
caso("outra sessão", (m) => m(res(1, ["n", 4], "T")));
caso("sem sessão", (m) => m({ t: "res", id: 1, ok: true, v: ["n", 4] }));
caso("JSON inválido", (m) => m("{nada"));
caso("nulo", (m) => m("null"));
caso("tipo desconhecido", (m) => m({ t: "aprovar", ses: "S" }));
caso("valor desconhecido", (m) => m(res(1, ["??"])));
caso("quadro gigante", (m) => { const h = Buffer.alloc(4); h.writeUInt32BE(0x7fffffff); m(h); });
caso("silêncio (prazo absoluto)", () => {});
caso("outro lado encerrou", (m, fd, c) => { c.processar(false); fs.closeSync(fd); });
caso("promessa concluída duas vezes", (m) => m({ t: "fim", p: 5, ok: true, v: ["u"], ses: "S" }, { t: "fim", p: 5, ok: true, v: ["u"], ses: "S" }), (c) => c.processar(false));
caso("falha do canal do outro lado", (m) => m({ t: "res", id: 1, ok: false, ses: "S", v: ["e", { canal: true, nome: "TypeError", mensagem: "x", props: [], ref: null }] }));
caso("inundação durante a espera", (m, fd, c) => {
  // cada leitura do canal encontra mais mensagens: reabastece o FIFO a cada consulta ao relógio
  const q = quadro({ t: "req", id: 1, op: "tem", ref: 9, chave: "x", ses: "S" }); const agora = Date.now;
  Date.now = () => { try { for (let i = 0; i < 50; i++) fs.writeSync(fd, q); } catch { /* cheio */ } return agora(); };
  setImmediate(() => { Date.now = agora; });
});
console.log(JSON.stringify(out));
process.exit(0);
"""
    d = tempfile.mkdtemp(prefix="protocolo-", dir=E.base_temp())
    try:
        r = subprocess.run(["node", "-e", script, "--", os.path.join(ROOT, ".github", "ops", "rpc", "canal.cjs"), d], capture_output=True, text=True, timeout=120)
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    finally:
        shutil.rmtree(d, ignore_errors=True)
    c = out.pop("resposta correta", {})
    check("protocolo: a resposta correta é aceita", c.get("valor") == 4, (r.stderr[-200:] or str(c)))
    check("protocolo: todos os desvios foram exercitados", len(out) == 14, str(len(out)))
    for nome, v in out.items():
        check(f"protocolo: {nome} → sessão comprometida de vez", bool(v["falha"]) and "sessão comprometida" in v["depois"] and v["ms"] < 5000, f"{v['falha']} ({v['ms']} ms)")


def mascaramento(nm):
    """Um arquivo do patch esconde a regressão de outro NA MESMA sessão. O canal não impede (é o mesmo processo);
    a execução isolada por arquivo impede: na vez de outro.ts, o arquivo que mascara não está presente.
    Auditoria 5: a 5b nunca aprova sozinha. Agente → reprovado; pessoa → BLOQUEADO (código 3), nunca aprovado."""
    teste = CAB + 'import { dobro } from "@/lib/alvo";\nimport { triplo } from "@/lib/outro";\ntest("dobro", () => { assert.equal(dobro(2), 4); });\ntest("triplo de 2 é 6", () => { assert.equal(triplo(2), 6); });\n'
    base = {"src/lib/alvo.ts": ALVO_OK, "src/lib/outro.ts": OUTRO_OK, ".gitignore": "out\nnode_modules\n"}
    raiz_original = E.ROOT
    d, t = repo_livre(base, {"a.test.ts": teste})
    try:
        git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", d]
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "main"], check=True)
        sha = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        E.ROOT = d

        def patch(ci=False, timeout=180, **arqs):
            for nome, texto in {"alvo": ALVO_OK, "outro": OUTRO_OK, "novo": None, "out/novo": None, **arqs}.items():
                p = os.path.join(d, "src", "lib", nome + ".ts")
                if texto is None:
                    if os.path.exists(p):
                        os.remove(p)
                else:
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    os.chmod(os.path.dirname(p), 0o755)
                    open(p, "w").write(texto)
                    os.chmod(p, 0o644)
            conj = E.rodar_node_test(["tests/a.test.ts"], 2, testes=t, repo=d, node_modules=nm, timeout=120, rpc=True, ci=ci)
            with contextlib.redirect_stdout(io.StringIO()):  # as mensagens destes casos não são do PR em teste
                cam = {o: E.camada_isolada(sha, ["tests/a.test.ts"], 2, t, o, conj["ok"], node_modules=nm, timeout=timeout) for o in ("agente", "pessoa")}
            final = {o: E.estado_final({"origem": o, "ok": conj["ok"] and cam[o]["ok"], "camadas": [
                {"camada": "5. camada A — testes confiáveis", "ok": conj["ok"], "problemas": conj["problemas"]}, cam[o]]}) for o in ("agente", "pessoa")}
            return conj, cam, final

        def bloqueado(cam, final, arquivo):
            """agente reprovado; pessoa bloqueado (código 3), nunca aprovado; o arquivo com o problema é apontado."""
            return (not cam["agente"]["ok"] and final["agente"] == ("reprovado", 1) and not cam["pessoa"]["ok"]
                    and cam["pessoa"].get("bloqueio") == "integridade" and final["pessoa"] == ("bloqueado", 3)
                    and arquivo in str(cam["agente"]["problemas"]) and arquivo in str(cam["pessoa"]["problemas"]))

        for nome, mascara in (("require.cache", MASCARA_CACHE), ("Module._load e cache", MASCARA_LOAD)):
            conj, cam, final = patch(alvo=mascara + ALVO_OK, outro=OUTRO_REGRESSAO)
            check(f"máscara por {nome}: na execução conjunta a regressão fica escondida (o ataque é real)", conj["ok"], resumo_res(conj))
            check(f"máscara por {nome}: a execução isolada aponta só o arquivo com a regressão",
                  any("src/lib/outro.ts" in p for p in cam["agente"]["problemas"]) and not any("src/lib/alvo.ts" in p for p in cam["agente"]["problemas"]), str(cam["agente"]["problemas"])[:230])
            check(f"máscara por {nome}: agente REPROVADO (1), pessoa BLOQUEADO (3) — não é aprovação", bloqueado(cam, final, "outro.ts"), f"{final} {str(cam['pessoa'].get('problemas'))[:140]}")

        # M1 da auditoria 5: a máscara só age quando percebe o ambiente de CI. Testado com CI presente e ausente na área
        # isolada (o executor não define CI por padrão: o código roda como em produção).
        for quando, cond in (("com CI", "process.env.CI"), ("sem CI", "!process.env.CI")):
            m = "if (" + cond + ") " + MASCARA_CACHE.split("\n", 1)[1]
            for ci in (True, False):
                conj, cam, final = patch(ci=ci, alvo='import "@/lib/outro";\n' + m + ALVO_OK, outro=OUTRO_REGRESSAO)
                age = (not cond.startswith("!")) == ci
                if age:
                    ok = conj["ok"] and bloqueado(cam, final, "outro.ts")
                else:
                    ok = not conj["ok"] and final == {"agente": ("reprovado", 1), "pessoa": ("reprovado", 1)}
                check(f"M1: máscara que age {quando}, área {'com' if ci else 'sem'} CI → {'5b bloqueia' if age else 'a regressão aparece na execução conjunta'}; nunca aprovado",
                      ok and "aprovado" not in {final["agente"][0], final["pessoa"][0]}, f"conjunto={conj['ok']} {final}")

        # M2/M2b da auditoria 5 (corrigidos): a máscara roda DEPOIS de o módulo alvo terminar de carregar (require no fim),
        # então a execução conjunta passa de verdade. Na auditoria, o import no topo rodava a máscara com o módulo ainda
        # carregando (exports parciais, constantes não inicializadas): o carregamento quebrava e nada era medido.
        tardia = 'for (const k of Object.keys(require.cache)) if (k.endsWith("/outro.ts")) (require.cache[k] as { exports: unknown }).exports = { triplo: (n: number) => n * 3 };\nexport {};\n'
        for nome, caminho in (("M2b: arquivo novo comum", "novo"), ("M2: arquivo novo em pasta do .gitignore, fora do índice", "out/novo")):
            conj, cam, final = patch(**{caminho: tardia}, outro=OUTRO_REGRESSAO + f'// eslint-disable-next-line\nrequire("./{caminho}");\n')
            check(f"{nome}: a execução conjunta passa (o ataque é real)", conj["ok"], resumo_res(conj))
            check(f"{nome}: o arquivo entra na 5b e a regressão bloqueia/reprova", f"src/lib/{caminho}.ts" in cam["agente"].get("alterados", []) and bloqueado(cam, final, "outro.ts"),
                  f"{cam['agente'].get('alterados')} {final}")
        # O Node carrega como código um arquivo de qualquer extensão: a máscara não se esconde num .txt
        open(os.path.join(d, "mascara.txt"), "w").write("for (const k of Object.keys(require.cache)) if (k.endsWith('/outro.ts')) setImmediate(() => 0), (require.cache[k].exports = { triplo: (n) => n * 3 });\n")
        os.chmod(os.path.join(d, "mascara.txt"), 0o644)
        conj, cam, final = patch(outro=OUTRO_REGRESSAO.replace("n * 4", "n * (carregado ? 3 : 4)") + '// eslint-disable-next-line\nconst carregado = (() => { require("../../mascara.txt"); return true; })();\n')
        check("máscara num arquivo que não é .ts (mascara.txt) → a execução isolada acontece e bloqueia/reprova", conj["ok"] and bloqueado(cam, final, "outro.ts"), f"conjunto={conj['ok']} {final}")
        os.remove(os.path.join(d, "mascara.txt"))
        # Artefatos gerados pelo typecheck ficam fora da 5b; nada mais (não basta estar no .gitignore)
        for gerado in ("next-env.d.ts", "tsconfig.tsbuildinfo"):
            open(os.path.join(d, gerado), "w").write("// gerado\n")
        conj, cam, final = patch(alvo=ALVO_OK.replace("n * 2", "n + n"))
        check("artefatos do typecheck (next-env.d.ts, tsbuildinfo) não contam como arquivos do patch", cam["agente"]["alterados"] == ["src/lib/alvo.ts"], str(cam["agente"].get("alterados")))
        for gerado in ("next-env.d.ts", "tsconfig.tsbuildinfo"):
            os.remove(os.path.join(d, gerado))

        conj, cam, final = patch(alvo=ALVO_OK.replace("n * 2", "n + n"), outro=OUTRO_OK.replace("n * 3", "n + n + n"))
        check("patch legítimo com dois arquivos independentes → aprovado na conjunta e nas isoladas (agente e pessoa)",
              conj["ok"] and cam["agente"]["executados"] == 4 and final == {"agente": ("aprovado", 0), "pessoa": ("aprovado", 0)}, f"{resumo_res(conj)} {final}"[:220])
        conj, cam, final = patch(novo="export const dois = 2;\n", alvo='import { dois } from "@/lib/novo";\nexport function dobro(n: number): number {\n  return n * dois;\n}\n')
        check("arquivos que dependem um do outro → indistinguível de máscara: agente REPROVADO, pessoa BLOQUEADO (não aprovado)",
              conj["ok"] and bloqueado(cam, final, "alvo.ts"), f"{final} {str(cam['agente']['problemas'])[:160]}")
        conj, cam, final = patch(alvo=ALVO_OK.replace("n * 2", "n + n"))
        check("patch com um só arquivo → a execução conjunta já é isolada", conj["ok"] and final["pessoa"] == ("aprovado", 0) and cam["agente"]["alterados"] == ["src/lib/alvo.ts"], str(cam["agente"])[:200])

        # Integridade inconclusiva: a execução isolada não chega a um resultado (tempo esgotado / processo interrompido)
        trava = ('import * as fs from "node:fs";\nimport * as path from "node:path";\n'
                 'if (!fs.existsSync(path.join(__dirname, "novo.ts"))) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 120000);\n')
        conj, cam, final = patch(timeout=25, novo="export const n = 1;\n", alvo=trava + ALVO_OK)
        check("inconclusivo: execução isolada esgota o tempo → agente REPROVADO, pessoa BLOQUEADO, registrado como inconclusivo",
              conj["ok"] and bool(cam["agente"].get("inconclusivos")) and final == {"agente": ("reprovado", 1), "pessoa": ("bloqueado", 3)}, f"{final} {str(cam['agente'].get('inconclusivos'))[:160]}")
        morre = 'import * as fs from "node:fs";\nimport * as path from "node:path";\nif (!fs.existsSync(path.join(__dirname, "novo.ts"))) process.kill(process.pid, "SIGKILL");\n'
        conj, cam, final = patch(novo="export const n = 1;\n", alvo=morre + ALVO_OK)
        check("interrupção: o processo do patch morre na execução isolada → nunca aprovado (agente REPROVADO, pessoa BLOQUEADO)",
              conj["ok"] and final == {"agente": ("reprovado", 1), "pessoa": ("bloqueado", 3)}, f"{final}")
        # Comparação impossível (commit inexistente) → inconclusivo, nunca "um arquivo só"
        with contextlib.redirect_stdout(io.StringIO()):
            cam = {o: E.camada_isolada("0" * 40, ["tests/a.test.ts"], 2, t, o, True, node_modules=nm) for o in ("agente", "pessoa")}
        check("inconclusivo: comparação com o commit confiável impossível → agente reprovado, pessoa bloqueado",
              not cam["agente"]["ok"] and cam["pessoa"].get("bloqueio") == "integridade" and bool(cam["agente"].get("inconclusivos")), str(cam["agente"])[:200])
    finally:
        E.ROOT = raiz_original
        shutil.rmtree(d, ignore_errors=True)
        E.liberar(t)


def extra_v4(head, ctx):
    """Campos da evidência v4 coerentes com uma execução de PR (head) neste ambiente: (extra, executor do relatório)."""
    ref = json.load(open(os.path.join(ROOT, ".github", "ops", "node-referencia.json"), encoding="utf-8"))
    executor = E.identidade_executor()
    extra = {"identidade": {"tipo": "pr", "esperado": head, "base": ctx["referencia"], "pais": [ctx["referencia"], head], "arvore_esperada": ctx["arvore"], "patch_sha256": ""},
             "lockfile": ctx["lockfile"], "dependencias": "e" * 64,
             "node": {"versao": ref["versao"], "sha256_tarball": ref["sha256"].get(E.NODE_ARQ.get(platform.machine(), ""), ""),
                      "sha256_node": ref.get("sha256_binario", {}).get(E.NODE_ARQ.get(platform.machine(), ""), ""), "verificado": True},
             "python": sys.version.split()[0], "executor": hashlib.sha256(json.dumps(executor, sort_keys=True).encode()).hexdigest()}
    return extra, executor


def texto_item(i):
    """A linha de falhas/inconclusivos que camada_isolada escreve para um item da evidência (A14-03)."""
    if not isinstance(i, dict):
        return "x"
    cod, a = i.get("codigo"), i.get("arquivo")
    if cod == "falha_isolada":
        return f"{a}: sozinho sobre a main, não passa nos testes confiáveis; com os outros arquivos do patch, passa (depende deles ou está sendo mascarado por eles): 1 teste(s) falharam"
    if cod == "comparacao_impossivel":
        return "não foi possível comparar o patch com o commit confiável"
    if cod == "limite_arquivos":
        return f"{i.get('quantidade')} arquivos alterados (máximo {E.MAX_ISOLADOS}): execução isolada não realizada"
    if a == "":
        return "a cópia imutável mudou durante a execução isolada"
    return f"{a}: a execução isolada não terminou de forma confiável: tempo esgotado (25s)"


def linhas_producao(itens, alterados):
    """A15-02: as linhas de falhas e inconclusivos na ordem em que camada_isolada as escreve (falhas na ordem dos
    arquivos de código; inconclusivos: limite, por arquivo na ordem dos arquivos, alterados-durante global no fim)."""
    ordem = {a: n for n, a in enumerate(alterados)}
    dic = [i for i in itens if isinstance(i, dict)]
    pos = lambda i: ordem.get(i.get("arquivo"), -1)
    falhas = [texto_item(i) for i in itens if not isinstance(i, dict)] + [texto_item(i) for i in sorted((i for i in dic if i.get("classe") == "falha"), key=pos)]
    inc = ([texto_item(i) for i in dic if i.get("classe") == "inconclusivo" and i.get("codigo") in ("limite_arquivos", "comparacao_impossivel")]
           + [texto_item(i) for i in sorted((i for i in dic if i.get("classe") == "inconclusivo" and i.get("arquivo")), key=pos)]
           + [texto_item(i) for i in dic if i.get("classe") == "inconclusivo" and not i.get("arquivo") and i.get("codigo") not in ("limite_arquivos", "comparacao_impossivel")])
    return falhas, inc


def rel_v4(rel, item, head, ctx):
    """Relatório com executor, python e a cópia testada coerentes com a evidência do item (A12-12)."""
    extra, executor = extra_v4(head, ctx)
    ev = item["evidencia"]
    # A13-08: a camada 5b do relatório real lista os arquivos alterados; os itens só podem citar arquivos dela
    import liberar_integridade as L
    item["alterados"] = L.alterados_pelo_git(ctx) or []   # A14-03: a lista é a do git (main confiável x commit testado)
    copia = {"commit": ev["commit"], "arvore": ev["arvore"], "dependencias": ev["dependencias"], "node_hash": ev["node"]["sha256_node"],
             "node_info": {**ev["node"]}, "dep_info": {"lockfile_sha256": ev["lockfile"]}, "conteudo": ev["conteudo"]}
    return {**rel, "executor": executor, "python": ev["python"], "copia": copia}


def com_v4(item, head, ctx):
    """item da 5b com a evidência v4 completa e o resumo recalculado."""
    extra, _executor = extra_v4(head, ctx)
    ev = {**item["evidencia"], **extra}
    return {**item, "evidencia": ev, "resumo": E.resumo_integridade(ev)}


def decisao_final():
    """O estado final e o código de saída do executor (o que o check mostra) e a liberação explícita do dono."""
    import liberar_integridade as L
    ok5 = {"camada": "5. camada A — testes confiáveis", "ok": True, "problemas": []}
    falhas = ["src/lib/a.ts: sozinho sobre a main, não passa nos testes confiáveis; com os outros arquivos do patch, passa (depende deles ou está sendo mascarado por eles): 1 teste(s) falharam"]
    # A14-03: os itens são conferidos contra os arquivos que o git diz que mudaram (main confiável x commit testado)
    g_df, m_df, _pr_df, x_df = repo_de_merge()
    ctx = {"commit": x_df, "arvore": "a" * 40, "referencia": m_df, "conteudo": "c" * 64, "lockfile": "d" * 64, "raiz": g_df}
    _extra, executor_rel = extra_v4("c" * 40, ctx)
    ev = E.evidencia_canonica(ctx["arvore"], ctx["referencia"], [{"classe": "falha", "codigo": "falha_isolada", "arquivo": "src/lib/a.ts", "testes_falhos": ["triplo"], "contagem": {"tests": 1, "pass": 0, "fail": 1, "cancelled": 0}}],
                              commit=ctx["commit"], conteudo=ctx["conteudo"], extra=extra_v4("c" * 40, ctx)[0])
    b5 = {"camada": "5b. camada A isolada", "ok": False, "bloqueio": "integridade", "falhas": falhas, "inconclusivos": [],
          "evidencia": ev, "resumo": E.resumo_integridade(ev), "problemas": ["BLOQUEADO (...): " + falhas[0]]}
    casos = [
        ("tudo ok", {"origem": "pessoa", "ok": True, "camadas": [ok5]}, ("aprovado", 0)),
        ("pessoa com bloqueio de integridade", {"origem": "pessoa", "ok": False, "camadas": [ok5, b5]}, ("bloqueado", 3)),
        ("agente com bloqueio de integridade", {"origem": "agente", "ok": False, "camadas": [ok5, b5]}, ("reprovado", 1)),
        ("bloqueio + outra falha", {"origem": "pessoa", "ok": False, "camadas": [{**ok5, "ok": False}, b5]}, ("reprovado", 1)),
        ("sem nenhuma etapa", {"origem": "pessoa", "ok": True, "camadas": []}, ("reprovado", 1)),
        ("5b incoerente: ok com problemas (o antigo aviso)", {"origem": "pessoa", "ok": True, "camadas": [ok5, {**b5, "ok": True, "bloqueio": None}]}, ("reprovado", 1)),
        ("relatório diz ok mas uma etapa falhou", {"origem": "pessoa", "ok": True, "camadas": [{**ok5, "ok": False}]}, ("reprovado", 1)),
        ("etapa informativa falhou (guardiões da main num PR que muda a segurança)", {"origem": "pessoa", "ok": True, "camadas": [ok5, {**ok5, "ok": False, "informativo": True}]}, ("aprovado", 0)),
        ("etapa informativa + bloqueio", {"origem": "pessoa", "ok": False, "camadas": [ok5, {**ok5, "ok": False, "informativo": True}, b5]}, ("bloqueado", 3)),
    ]
    for nome, rel, esperado in casos:
        check(f"estado final: {nome} → {esperado[0]} ({esperado[1]})", E.estado_final(rel) == esperado, str(E.estado_final(rel)))
    # Código de saída real do executor (main) para cada estado
    saida = os.path.join(tempfile.mkdtemp(prefix="rel-", dir=E.base_temp()), "rel.json")
    for nome, rel, esperado in casos[:5]:
        orig, argv = E.modo_isolado, sys.argv
        E.modo_isolado = lambda *a, rel=rel, **k: json.loads(json.dumps(rel))
        sys.argv = ["executar_testes.py", "isolado", saida, "--confiavel-sha", "a" * 40, "--origem", rel["origem"]]
        codigo = None
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                E.main()
        except SystemExit as e:
            codigo = e.code
        finally:
            E.modo_isolado, sys.argv = orig, argv
        fim = buf.getvalue().split("RESULTADO:")[-1]
        bloq = signal.pthread_sigmask(signal.SIG_BLOCK, []) & {signal.SIGTERM, signal.SIGHUP, signal.SIGINT}
        check(f"A16-02: depois de main() no mesmo processo ({nome}), nenhum sinal de encerramento fica bloqueado", not bloq, str(bloq))
        check(f"executor: {nome} → sai com {esperado[1]} e registra '{esperado[0]}'", codigo == esperado[1] and json.load(open(saida))["estado"] == esperado[0]
              and (esperado[0] == "aprovado") == fim.strip().startswith("aprovado"), f"código {codigo}: {fim.strip()[:60]}")
    shutil.rmtree(os.path.dirname(saida), ignore_errors=True)

    # Liberação explícita: só o dono, sem edição, exatamente o comando, para este commit e esta evidência
    rel = rel_v4({"origem": "pessoa", "ok": False, "estado": "bloqueado", "camadas": [ok5, b5]}, b5, "c" * 40, ctx)
    head = "c" * 40
    dono = {"user": {"login": "yurifarias564-ops", "type": "User"}, "author_association": "OWNER", "created_at": "t1", "updated_at": "t1",
            "body": f"/liberar-integridade-5b {head} {b5['resumo']}", "html_url": "https://github.com/x/y/pull/7#issuecomment-1"}
    donos = L.donos(open(os.path.join(ROOT, ".github", "CODEOWNERS"), encoding="utf-8").read())
    check("liberação: donos de tests/seguranca/ vêm do CODEOWNERS", donos == {"yurifarias564-ops"}, str(donos))
    variacoes = [
        ("comentário válido do dono", [dono], True),
        ("nenhum comentário (silêncio não libera)", [], False),
        ("comentário editado", [{**dono, "updated_at": "t2"}], False),
        ("outra pessoa", [{**dono, "user": {"login": "intruso", "type": "User"}}], False),
        ("bot com o login do dono", [{**dono, "user": {"login": "yurifarias564-ops", "type": "Bot"}}], False),
        ("sem associação ao repositório", [{**dono, "author_association": "NONE"}], False),
        ("outro commit", [{**dono, "body": f"/liberar-integridade-5b {'d' * 40} {b5['resumo']}"}], False),
        ("outra evidência", [{**dono, "body": f"/liberar-integridade-5b {head} {'0' * 16}"}], False),
        ("texto a mais", [{**dono, "body": dono["body"] + " ok"}], False),
        ("comando citado dentro de outro texto", [{**dono, "body": "> " + dono["body"]}], False),
    ]
    for nome, comentarios, esperado in variacoes:
        lib, expl = L.decidir(rel, comentarios, donos, head, ctx)
        check(f"liberação: {nome} → {'libera' if esperado else 'continua bloqueado'}", lib == esperado, expl[:120])
    lib, _ = L.decidir({**rel, "camadas": [{**ok5, "ok": False}, b5]}, [dono], donos, head, ctx)
    check("liberação: relatório com outra falha além do bloqueio → não libera, mesmo com comentário válido", not lib)
    lib, _ = L.decidir({**rel, "camadas": [ok5, {**b5, "resumo": "f" * 16}]}, [{**dono, "body": f"/liberar-integridade-5b {head} {'f' * 16}"}], donos, head, ctx)
    check("liberação: resumo adulterado no relatório → não libera", not lib)
    lib, _ = L.decidir({**rel, "origem": "agente"}, [dono], donos, head, ctx)
    check("liberação: branch do agente nunca é liberada", not lib)

    # A14-03: tipos inesperados direto na conferência dos itens (sem passar pelo bloqueio): recusa controlada, nunca exceção
    i_ok = b5["evidencia"]["itens"][0]
    for nome, itens in (("classe lista", [{**i_ok, "classe": ["falha"]}]), ("código lista", [{**i_ok, "codigo": ["falha_isolada"]}]),
                        ("classe objeto", [{**i_ok, "classe": {"a": 1}}]), ("arquivo lista", [{**i_ok, "arquivo": ["src/lib/a.ts"]}]),
                        ("contagem lista", [{**i_ok, "contagem": [1, 0, 1, 0]}])):
        try:
            motivo = L.conferir_itens({**b5["evidencia"], "itens": itens}, ctx, rel)
            check(f"A14-03: conferir_itens com {nome} → recusa controlada (sem exceção)", isinstance(motivo, str) and motivo, str(motivo))
        except Exception as e:   # noqa: BLE001 — qualquer exceção é a falha que o teste procura
            check(f"A14-03: conferir_itens com {nome} → recusa controlada (sem exceção)", False, repr(e))
    check("A14-03: controle — conferir_itens aceita o item legítimo", L.conferir_itens(b5["evidencia"], ctx, rel) is None,
          str(L.conferir_itens(b5["evidencia"], ctx, rel)))
    evidencia_v4_a10(L, rel, b5, dono, donos, head, ctx)
    liberacao_processo_real(L, rel, dono)


def evidencia_v4_a10(L, rel, b5, dono, donos, head, ctx):
    """A10-07: a liberação exige a evidência v4 completa e coerente com esta execução."""
    print("# Auditoria 10, A10-07: evidência v4 obrigatória no liberador")
    ev0 = b5["evidencia"]

    def caso(nome, ev=None, relatorio=None, contexto=None, comentario_resumo=True):
        item = b5 if ev is None else {**b5, "evidencia": ev, "resumo": E.resumo_integridade(ev)}
        r = relatorio or {**rel, "camadas": [rel["camadas"][0], item]}
        com = {**dono, "body": f"/liberar-integridade-5b {head} {item['resumo'] if comentario_resumo else b5['resumo']}"}
        return L.decidir(r, [com], donos, head, contexto or ctx)

    sem = lambda k: {x: v for x, v in ev0.items() if x != k}
    tira = lambda campo, k: {**ev0, campo: {x: v for x, v in ev0[campo].items() if x != k}}
    troca = lambda campo, k, v: {**ev0, campo: {**ev0[campo], k: v}}
    lib, expl = caso("válida")
    check("A10-07: evidência v4 completa e coerente → libera", lib, expl[:120])
    casos = [
        ("evidência sem versão", sem("versao")),
        ("evidência v3", {**ev0, "versao": 3}),
        ("v4 sem identidade", sem("identidade")),
        ("v4 sem lockfile", sem("lockfile")),
        ("v4 sem dependências", sem("dependencias")),
        ("v4 sem node", sem("node")),
        ("v4 sem python", sem("python")),
        ("v4 sem executor", sem("executor")),
        ("node NÃO verificado", troca("node", "verificado", False)),
        ("node 'verificado' como texto", troca("node", "verificado", "true")),
        ("node de outra versão", troca("node", "versao", "22.0.0")),
        ("tarball do node com outro sha256", troca("node", "sha256_tarball", "0" * 64)),
        ("binário do node sem sha256", tira("node", "sha256_node")),
        ("hash de dependências inválido", {**ev0, "dependencias": "xyz"}),
        ("lockfile de outra execução", {**ev0, "lockfile": "0" * 64}),
        ("lockfile nulo", {**ev0, "lockfile": None}),
        ("identidade de outro tipo (commit)", troca("identidade", "tipo", "commit")),
        ("identidade com SHA esperado divergente", troca("identidade", "esperado", "f" * 40)),
        ("identidade com base de outra main", troca("identidade", "base", "9" * 40)),
        ("identidade com pais trocados", troca("identidade", "pais", [head, ctx["referencia"]])),
        ("identidade com árvore esperada divergente", troca("identidade", "arvore_esperada", "0" * 40)),
        ("identidade com pais como texto", troca("identidade", "pais", "x")),
        ("python de outra versão", {**ev0, "python": "2.7.18"}),
        ("executor com hash adulterado", {**ev0, "executor": "0" * 64}),
    ]
    for nome, ev in casos:
        lib, expl = caso(nome, ev)
        check(f"A10-07: {nome} → não libera", not lib, expl[:120])
    # executor do relatório diferente dos arquivos da main (o hash da evidência acompanha o relatório adulterado)
    exe = {**rel["executor"], "politica.py": "0" * 64}
    ev = {**ev0, "executor": hashlib.sha256(json.dumps(exe, sort_keys=True).encode()).hexdigest()}
    item = {**b5, "evidencia": ev, "resumo": E.resumo_integridade(ev)}
    lib, expl = L.decidir({**rel, "executor": exe, "camadas": [rel["camadas"][0], item]}, [{**dono, "body": f"/liberar-integridade-5b {head} {item['resumo']}"}], donos, head, ctx)
    check("A10-07: executor registrado diferente do executor da main → não libera", not lib, expl[:120])
    sem_exec = {x: v for x, v in rel["executor"].items() if x != "area.py"}
    ev = {**ev0, "executor": hashlib.sha256(json.dumps(sem_exec, sort_keys=True).encode()).hexdigest()}
    item = {**b5, "evidencia": ev, "resumo": E.resumo_integridade(ev)}
    lib, expl = L.decidir({**rel, "executor": sem_exec, "camadas": [rel["camadas"][0], item]}, [{**dono, "body": f"/liberar-integridade-5b {head} {item['resumo']}"}], donos, head, ctx)
    check("A10-07: executor registrado sem um arquivo obrigatório → não libera", not lib, expl[:120])
    lib, expl = caso("adulterada sem recalcular o resumo", ev={**ev0, "lockfile": "0" * 64}, comentario_resumo=False)
    check("A10-07: evidência adulterada (resumo antigo no comentário) → não libera", not lib, expl[:120])
    lib, expl = L.decidir({**rel, "executor": None}, [dono], donos, head, ctx)
    check("A10-07: relatório sem o executor → não libera", not lib, expl[:120])
    lib, expl = caso("contexto sem lockfile", contexto={**ctx, "lockfile": ""})
    check("A10-07: execução sem lockfile para conferir → não libera", not lib, expl[:120])


def repo_de_merge(codeowners="* @yurifarias564-ops\n"):
    """Repositório como o checkout de um PR na CI: main M, commit do PR P (filho de M) e o commit de merge X (pais M e P),
    com X no disco. Devolve (pasta, M, P, X)."""
    g = tempfile.mkdtemp(prefix="merge-", dir=E.base_temp())
    git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", g]
    subprocess.run(["git", "init", "-q", "-b", "main", g], check=True)
    os.makedirs(os.path.join(g, ".github"))
    os.makedirs(os.path.join(g, "src", "lib"))
    open(os.path.join(g, ".github", "CODEOWNERS"), "w").write(codeowners)
    open(os.path.join(g, "src", "lib", "a.ts"), "w").write("export const a = 1;\n")
    open(os.path.join(g, "src", "lib", "r.ts"), "w").write("export const r = 1;\n")
    open(os.path.join(g, "src", "lib", "z.ts"), "w").write("export const z = 1;\n")
    for n in ("d1", "d2"):
        open(os.path.join(g, "src", "lib", f"{n}.ts"), "w").write(f"export const {n} = 1;\n")
    open(os.path.join(g, "package-lock.json"), "w").write('{"lockfileVersion": 3, "packages": {"": {}}}\n')
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "main"], check=True)
    m = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    subprocess.run(git + ["checkout", "-q", "-b", "pr"], check=True)
    # A14-03: o PR altera, cria, renomeia e cria um arquivo de nome especial (z.ts fica igual à main)
    open(os.path.join(g, "src", "lib", "a.ts"), "w").write("export const a = 11;\n")
    open(os.path.join(g, "src", "lib", "b.ts"), "w").write("export const b = 2;\n")
    subprocess.run(git + ["mv", "src/lib/r.ts", "src/lib/r2.ts"], check=True)
    subprocess.run(git + ["rm", "-q", "src/lib/d1.ts", "src/lib/d2.ts"], check=True)   # A15-02: arquivos apagados
    open(os.path.join(g, "src", "lib", "é x.ts"), "w").write("export const e = 3;\n")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "pr"], check=True)
    pr = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    subprocess.run(git + ["checkout", "-q", "main"], check=True)
    subprocess.run(git + ["merge", "-q", "--no-ff", "--no-edit", "pr"], check=True)
    x = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return g, m, pr, x


def liberacao_processo_real(L, rel_modelo, dono):
    """O passo da CI de verdade (liberar_integridade.py como processo), com um gh falso e um checkout de merge sintético:
    o contexto real da execução (commit, pais, árvore, referência, conteúdo em disco) é conferido (auditoria 7, C-N1) e
    erros da API terminam com 1, sem traceback (C-N2)."""
    g, m, pr, x = repo_de_merge()
    pasta = tempfile.mkdtemp(prefix="gh-falso-", dir=E.BASE_PRIVADA)
    try:
        ctx = L.contexto_da_execucao(g, pr, m)
        check("contexto: commit de merge com pais main e PR, conteúdo em disco igual ao commit", ctx["commit"] == x and ctx["referencia"] == m, str(ctx)[:120])
        b5 = json.loads(json.dumps(rel_modelo["camadas"][1]))
        extra, executor_rel = extra_v4(pr, ctx)
        itens = [{**i, "arquivo": "src/lib/a.ts"} for i in b5["evidencia"]["itens"]]
        b5["falhas"] = [texto_item(i) for i in itens if i["classe"] == "falha"]
        b5["inconclusivos"] = [texto_item(i) for i in itens if i["classe"] == "inconclusivo"]
        b5["evidencia"] = E.evidencia_canonica(ctx["arvore"], m, itens, commit=x, conteudo=ctx["conteudo"], extra=extra)
        b5["resumo"] = E.resumo_integridade(b5["evidencia"])
        rel = rel_v4({**rel_modelo, "camadas": [rel_modelo["camadas"][0], b5]}, b5, pr, ctx)
        relp, fix = os.path.join(pasta, "rel.json"), os.path.join(pasta, "saida.txt")
        json.dump(rel, open(relp, "w"))
        bom = {**dono, "body": f"/liberar-integridade-5b {pr} {b5['resumo']}"}

        def roda(saida_gh, codigo_gh=0, env_extra=None, relatorio=None, timeout_api=None, sem_gh=False, raiz=g):
            open(fix, "w").write(saida_gh if isinstance(saida_gh, str) else json.dumps(saida_gh))
            open(os.path.join(pasta, "gh"), "w").write(f'#!/bin/sh\n[ -n "$DORME" ] && sleep "$DORME"\ncat "$FIXTURE"\nexit {codigo_gh}\n')
            os.chmod(os.path.join(pasta, "gh"), 0o755)
            amb = {**os.environ, "PATH": SEM_GH if sem_gh else pasta + ":/usr/bin:/bin", "FIXTURE": fix, "REPO": "dono/repo", "PR": "7",
                   "HEAD_SHA": pr, "SHA_CONFIAVEL": m, "GH_TOKEN": "x", **(env_extra or {})}
            if isinstance(relatorio, str):
                open(relp, "w").write(relatorio)
            elif relatorio is not None:
                json.dump(relatorio, open(relp, "w"))
            cod = ("import sys; sys.path.insert(0, sys.argv[1]); import liberar_integridade as L\n"
                   + (f"L.TIMEOUT_API = {timeout_api}\n" if timeout_api else "")
                   + "sys.argv = ['liberar_integridade.py', sys.argv[2], '--raiz', sys.argv[3]]\nsys.exit(L.main())\n")
            r = subprocess.run([shutil.which("python3"), "-I", "-B", "-c", cod, os.path.join(ROOT, ".github", "ops"), relp, raiz], env=amb, capture_output=True, text=True)
            json.dump(rel, open(relp, "w"))
            return r

        # N7 (auditoria 8): PATH só com git e python3 (o gh do runner fica fora; antes /usr/bin entrava e o gh real respondia 401)
        SEM_GH = os.path.join(pasta, "bin-sem-gh")
        os.makedirs(SEM_GH)
        for b in ("git", "python3", "sh"):
            if shutil.which(b):
                os.symlink(os.path.realpath(shutil.which(b)), os.path.join(SEM_GH, b))
        check("gh ausente: o PATH do teste não alcança nenhum gh", shutil.which("gh", path=SEM_GH) is None and shutil.which("git", path=SEM_GH) is not None, SEM_GH)
        casos = [
            ("liberação válida", dict(saida_gh=[[bom]]), 0),
            ("sem liberação", dict(saida_gh=[[]]), 3),
            ("comentário editado", dict(saida_gh=[[{**bom, "updated_at": "t2"}]]), 3),
            ("comentário na 2ª página", dict(saida_gh=[[{**bom, "body": "outro"}], [bom]]), 0),
            # C-N2: erros da API
            ("API recusa (autenticação/rede)", dict(saida_gh="HTTP 401: Bad credentials", codigo_gh=1), 1),
            ("resposta vazia", dict(saida_gh=""), 1),
            ("JSON malformado", dict(saida_gh="[[{\"user\": "), 1),
            ("resposta inesperada (objeto em vez de lista)", dict(saida_gh={"message": "Not Found"}), 1),
            ("comentário sem campos (incompleto)", dict(saida_gh=[[{"body": bom["body"]}]]), 1),
            ("comentário com tipos errados", dict(saida_gh=[[{**bom, "user": {"login": 7, "type": "User"}}]]), 1),
            ("tempo esgotado", dict(saida_gh=[[bom]], env_extra={"DORME": "5"}, timeout_api=1), 1),
            ("gh ausente", dict(saida_gh=[[bom]], sem_gh=True), 1),
            # C-N1: contexto da execução
            ("evidência de outra execução (commit diferente)", dict(saida_gh=[[bom]], relatorio={**rel, "camadas": [rel["camadas"][0], {**b5, "evidencia": {**b5["evidencia"], "commit": m}, "resumo": E.resumo_integridade({**b5["evidencia"], "commit": m})}]}), 3),
            ("mesmo SHA, árvore divergente", dict(saida_gh=[[bom]], relatorio={**rel, "camadas": [rel["camadas"][0], {**b5, "evidencia": {**b5["evidencia"], "arvore": "0" * 40}, "resumo": E.resumo_integridade({**b5["evidencia"], "arvore": "0" * 40})}]}), 3),
            ("conteúdo registrado diferente", dict(saida_gh=[[bom]], relatorio={**rel, "camadas": [rel["camadas"][0], {**b5, "evidencia": {**b5["evidencia"], "conteudo": "0" * 64}, "resumo": E.resumo_integridade({**b5["evidencia"], "conteudo": "0" * 64})}]}), 3),
            ("referência ausente", dict(saida_gh=[[bom]], relatorio={**rel, "camadas": [rel["camadas"][0], {**b5, "evidencia": {**b5["evidencia"], "referencia": ""}, "resumo": E.resumo_integridade({**b5["evidencia"], "referencia": ""})}]}), 3),
            ("main diferente (SHA_CONFIAVEL de outro commit)", dict(saida_gh=[[bom]], env_extra={"SHA_CONFIAVEL": pr}), 1),
            ("SHA do PR inválido", dict(saida_gh=[[bom]], env_extra={"HEAD_SHA": "xyz"}), 1),
            ("commit do PR que não é pai do merge", dict(saida_gh=[[bom]], env_extra={"HEAD_SHA": "e" * 40}), 1),
            ("relatório ilegível", dict(saida_gh=[[bom]], relatorio=[]), 1),
        ]
        # A12-12: evidência em que cada campo, sozinho, tem formato válido e o resumo foi recalculado (o dono liberaria esse
        # resumo), mas os campos não são coerentes entre si, com o relatório da execução ou com o repositório → 3
        def ev_alterada(muda, muda_rel=None):
            ev2 = json.loads(json.dumps(b5["evidencia"]))
            muda(ev2)
            r2 = json.loads(json.dumps(rel))
            r2["camadas"] = [rel["camadas"][0], {**b5, "evidencia": ev2, "resumo": E.resumo_integridade(ev2)}]
            if muda_rel:
                muda_rel(r2)
            com = {**dono, "body": f"/liberar-integridade-5b {pr} {E.resumo_integridade(ev2)}"}
            return dict(saida_gh=[[com]], relatorio=r2)
        incoerentes = [
            ("dependências da evidência ≠ dependências instaladas no relatório", ev_alterada(lambda e: e.update(dependencias="1" * 64))),
            ("sha256 do node com formato válido mas ≠ binário oficial fixado (evidência e relatório iguais)",
             ev_alterada(lambda e: e["node"].update(sha256_node="2" * 64), lambda r: (r["copia"]["node_info"].update(sha256_node="2" * 64), r["copia"].update(node_hash="2" * 64)))),
            ("node da evidência ≠ node do relatório", ev_alterada(lambda e: e["node"].update(sha256_tarball="3" * 64))),
            ("lockfile da evidência ≠ lockfile instalado", ev_alterada(lambda e: e.update(lockfile="4" * 64))),
            ("python da evidência ≠ python do relatório", ev_alterada(lambda e: e.update(python="3.99.0"))),
            ("campo a mais na evidência", ev_alterada(lambda e: e.update(testes_extras=["x"]))),
            ("campo a mais na identidade", ev_alterada(lambda e: e["identidade"].update(runner="x"))),
            ("item cita arquivo que não está no commit testado", ev_alterada(lambda e: e["itens"][0].update(arquivo="src/lib/inexistente.ts"))),
            ("item com caminho que sai do repositório", ev_alterada(lambda e: e["itens"][0].update(arquivo="../fora.ts"))),
            ("relatório sem a cópia testada", ev_alterada(lambda e: None, lambda r: r.pop("copia"))),
            ("cópia de outro commit no relatório", ev_alterada(lambda e: None, lambda r: r["copia"].update(commit=m))),
            ("node do relatório não conferido", ev_alterada(lambda e: None, lambda r: r["copia"]["node_info"].update(verificado=False))),
        ]
        # A13-08 (14ª etapa): itens da evidência fora do esquema fechado do seu código (o resumo é recalculado e a contagem de
        # falhas/inconclusivos da camada acompanha, para que só o esquema do item seja o defeito)
        i0 = b5["evidencia"]["itens"][0]

        def com_itens(itens, alterados_extra=None, textos=None, ordenar=True):
            # A15-02: como o executor — itens na ordem canônica (evidencia_canonica) e linhas na ordem de produção
            # (camada_isolada); ordenar=False monta uma evidência fora da ordem canônica (caso negativo)
            def chave(i):
                try:
                    return E.chave_canonica_item(i)
                except TypeError:
                    return str(i)
            ev_itens = sorted(itens, key=chave) if ordenar else itens

            def m_ev(e):
                e["itens"] = ev_itens

            def m_rel(r):
                c = r["camadas"][1]
                c["falhas"], c["inconclusivos"] = linhas_producao(itens, c.get("alterados") or [])
                if alterados_extra is not None:
                    c["alterados"] = alterados_extra(c["alterados"]) if callable(alterados_extra) else sorted(set(c["alterados"]) | set(alterados_extra))
                if textos:
                    textos(c)
            return ev_alterada(m_ev, m_rel)
        cont = lambda **k: {"tests": 2, "pass": 1, "fail": 1, "cancelled": 0, **k}
        incoerentes += [
            ("A13-08 item com campo a mais", com_itens([{**i0, "extra": 1}])),
            ("A13-08 item sem testes_falhos", com_itens([{k: v for k, v in i0.items() if k != "testes_falhos"}])),
            ("A13-08 classe/código fora do esquema (falha + limite_arquivos)", com_itens([{**i0, "codigo": "limite_arquivos"}])),
            ("A13-08 código inventado", com_itens([{**i0, "codigo": "outro"}])),
            ("A13-08 item global citando arquivo", com_itens([i0, {"classe": "inconclusivo", "codigo": "comparacao_impossivel", "arquivo": i0["arquivo"]}])),
            ("A13-08 inconclusivo por arquivo sem arquivo", com_itens([i0, {"classe": "inconclusivo", "codigo": "tempo_esgotado", "arquivo": ""}])),
            ("A13-08 arquivo do commit que o patch não alterou", com_itens([{**i0, "arquivo": "src/lib/geo.ts"}])),
            ("A13-08 arquivo que não é de código", com_itens([{**i0, "arquivo": "README.md"}], ["README.md"])),
            ("A13-08 contagem com texto", com_itens([{**i0, "contagem": cont(fail="1")}])),
            ("A13-08 contagem com chave a mais", com_itens([{**i0, "contagem": {**cont(), "todo": 0}}])),
            ("A13-08 contagem sem falha", com_itens([{**i0, "contagem": cont(fail=0)}])),
            ("A13-08 contagem que não fecha (pass + fail > tests)", com_itens([{**i0, "contagem": {**cont(), "pass": 5}}])),
            ("A13-08 contagem booleana (True como inteiro)", com_itens([{**i0, "contagem": cont(fail=True)}])),
            ("A13-08 testes_falhos que não é lista", com_itens([{**i0, "testes_falhos": "triplo"}])),
            ("A13-08 mais testes falhos que a contagem", com_itens([{**i0, "testes_falhos": ["a", "b", "c"]}])),
            ("A13-08 item repetido", com_itens([i0, dict(i0)])),
            ("A13-08 limite de arquivos com quantidade que não bate", com_itens([{"classe": "inconclusivo", "codigo": "limite_arquivos", "arquivo": "",
                                                                                "quantidade": 99, "arquivos": [i0["arquivo"]]}])),
            ("A13-08 item que não é objeto", com_itens(["texto"])),
        ]
        for nome, kw in incoerentes:
            r = roda(**kw)
            saida = r.stdout + r.stderr
            check(f"A12-12 liberação (processo real): {nome} → sai com 3", r.returncode == 3 and "Traceback" not in saida, saida.strip()[-160:])
        # A12-12: chave duplicada no JSON (o json padrão ficaria com a última e esconderia a primeira) → 1
        texto = json.dumps(rel)
        dup = texto.replace('"origem": "pessoa"', '"origem": "agente", "origem": "pessoa"', 1)
        r = roda(saida_gh=[[bom]], relatorio=dup)
        check("A12-12 liberação (processo real): relatório com chave duplicada → sai com 1", dup != texto and r.returncode == 1 and "duplicada" in (r.stdout + r.stderr),
              (r.stdout + r.stderr).strip()[-150:])
        # A13-08/A14-03: controles positivos (combinações que camada_isolada produz, presas aos arquivos que o git diz que mudaram)
        fa = lambda arq: {**i0, "arquivo": arq}
        inc = lambda cod, arq="": {"classe": "inconclusivo", "codigo": cod, "arquivo": arq}
        durante = inc("arquivos_alterados_durante")
        positivos = (
            ("falha + inconclusivo global (arquivos alterados durante; o global primeiro, na ordem canônica do executor)", com_itens([i0, durante])),
            ("falha num arquivo + tempo esgotado em outro, na ordem dos alterados", com_itens([fa("src/lib/a.ts"), inc("tempo_esgotado", "src/lib/b.ts")])),
            ("arquivo renomeado: item no nome novo", com_itens([fa("src/lib/r2.ts")])),
            ("arquivo de nome especial (espaço e acento)", com_itens([fa("src/lib/é x.ts")])),
            # A15-02 (16ª etapa): o executor roda sozinho também o arquivo apagado e o nome antigo do renomeado
            ("arquivo renomeado: item no nome antigo (apagado no commit, existe na main)", com_itens([fa("src/lib/r.ts")])),
            ("arquivo apagado", com_itens([fa("src/lib/d1.ts")])),
            ("vários apagados", com_itens([fa("src/lib/d1.ts"), fa("src/lib/d2.ts")])),
            ("renomeado: origem e destino, cada um com seu item", com_itens([fa("src/lib/r.ts"), inc("tempo_esgotado", "src/lib/r2.ts")])),
            ("alteração + apagado + renomeado + global", com_itens([fa("src/lib/a.ts"), fa("src/lib/d1.ts"), inc("tempo_esgotado", "src/lib/r.ts"), durante])),
            ("só o global arquivos_alterados_durante", com_itens([durante])),
            ("alterados_durante por arquivo + global", com_itens([inc("arquivos_alterados_durante", "src/lib/a.ts"), durante])),
        )
        for nome, kw in positivos:
            r = roda(**kw)
            check(f"A14-03 controle: {nome} → sai com 0", r.returncode == 0, (r.stdout + r.stderr).strip()[-150:])
        # A14-03: combinações que o executor nunca produz, listas de alterados que não são as do git, textos que não
        # correspondem e tipos inesperados → 3, sem traceback (o resumo é recalculado: o dono liberaria esse resumo)
        lim = {"classe": "inconclusivo", "codigo": "limite_arquivos", "arquivo": "", "quantidade": 31, "arquivos": [f"src/x{n:02}.ts" for n in range(31)]}
        negativos = [
            ("limite_arquivos + falha_isolada", com_itens([lim, i0])),
            ("comparacao_impossivel + falha por arquivo", com_itens([inc("comparacao_impossivel"), i0])),
            ("comparacao_impossivel sozinho (lista vazia)", com_itens([inc("comparacao_impossivel")], alterados_extra=lambda _a: [])),
            ("comparacao_impossivel + limite_arquivos", com_itens([inc("comparacao_impossivel"), lim])),
            ("falha e inconclusivo do mesmo arquivo", com_itens([i0, inc("tempo_esgotado", i0["arquivo"])])),
            ("dois arquivos_alterados_durante globais", com_itens([i0, durante, dict(durante)])),
            ("arquivos_alterados_durante global depois dos itens por arquivo (fora da ordem canônica)", com_itens([i0, durante], ordenar=False)),
            ("itens por arquivo fora da ordem canônica", com_itens([fa("src/lib/b.ts"), fa("src/lib/a.ts")], ordenar=False)),
            ("arquivo que o git diz igual à main, listado como alterado pelo relatório", com_itens([fa("src/lib/z.ts")], ["src/lib/z.ts"])),
            ("relatório com alterados a menos que o git", com_itens([i0], alterados_extra=lambda a: [x for x in a if x != "src/lib/b.ts"])),
            ("relatório com alterados a mais que o git", com_itens([i0], ["src/lib/z.ts"])),
            # A15-02: remoções e renomeações continuam presas ao git
            ("item num arquivo que não existe na main nem no commit (apagado inventado)", com_itens([fa("src/lib/nunca.ts")], ["src/lib/nunca.ts"])),
            ("relatório sem o arquivo apagado", com_itens([fa("src/lib/a.ts")], alterados_extra=lambda a: [x for x in a if x != "src/lib/d1.ts"])),
            ("relatório sem a origem da renomeação", com_itens([fa("src/lib/r2.ts")], alterados_extra=lambda a: [x for x in a if x != "src/lib/r.ts"])),
            ("destino de renomeação inventado", com_itens([fa("src/lib/r3.ts")], ["src/lib/r3.ts"])),
            ("caminho adulterado do apagado (./)", com_itens([fa("src/lib/./d1.ts")])),
            ("traversal no apagado", com_itens([fa("src/lib/../lib/d1.ts")])),
            ("item global ausente (o relatório tem a linha)", com_itens([i0], textos=lambda c: c.update(inconclusivos=["a cópia imutável mudou durante a execução isolada"]))),
            ("linhas na ordem de produção trocadas (apagado antes do alterado)", com_itens([fa("src/lib/a.ts"), fa("src/lib/d1.ts")],
                                                                                         textos=lambda c: c.update(falhas=list(reversed(c["falhas"]))))),
            ("alterados com caminho que sai do repositório", com_itens([i0], ["../fora.ts"])),
            ("texto da falha de outro arquivo", com_itens([i0], textos=lambda c: c.update(falhas=[texto_item(fa("src/lib/b.ts"))]))),
            ("linha de falha a mais no relatório", com_itens([i0], textos=lambda c: c.update(falhas=c["falhas"] + [texto_item(i0)]))),
            ("inconclusivo global com texto de outro problema", com_itens([durante], textos=lambda c: c.update(inconclusivos=["mudou"]))),
            ("classe como lista", com_itens([{**i0, "classe": ["falha"]}])),
            ("código como objeto", com_itens([{**i0, "codigo": {"x": 1}}])),
            ("classe como objeto", com_itens([{**i0, "classe": {"falha": 1}}])),
            ("falhas do relatório que não são lista", com_itens([i0], textos=lambda c: c.update(falhas="x"))),
        ]
        for nome, kw in negativos:
            r = roda(**kw)
            saida = r.stdout + r.stderr
            check(f"A14-03: {nome} → sai com 3", r.returncode == 3 and "Traceback" not in saida, saida.strip()[-160:])
        # o resumo continua com o sha256 inteiro (64 hex) depois das mudanças
        check("A14-03: resumo segue com 64 dígitos hexadecimais", re.fullmatch(r"[0-9a-f]{64}", b5["resumo"]) is not None, b5["resumo"])
        # controle: a mesma montagem sem alteração continua liberando
        r = roda(**ev_alterada(lambda e: None))
        check("A12-12 controle: evidência coerente, montada do mesmo jeito → sai com 0", r.returncode == 0, (r.stdout + r.stderr).strip()[-150:])
        # o resumo tem o sha256 inteiro e o comando antigo de 16 dígitos não libera
        curto = {**dono, "body": f"/liberar-integridade-5b {pr} {b5['resumo'][:16]}"}
        r = roda(saida_gh=[[curto]])
        check("A12-12: resumo de 64 dígitos; o comando antigo de 16 dígitos não libera", len(b5["resumo"]) == 64 and r.returncode == 3, (r.stdout + r.stderr).strip()[-120:])
        for nome, kw, esperado in casos:
            r = roda(**kw)
            saida = r.stdout + r.stderr
            check(f"liberação (processo real): {nome} → sai com {esperado}", r.returncode == esperado and "Traceback" not in saida, saida.strip()[-150:])
            if nome == "gh ausente":
                check("liberação (processo real): gh ausente → erro que diz que o gh não pôde ser executado (não 401 de um gh real)",
                      "liberação não confirmada" in saida and "401" not in saida and "Bad credentials" not in saida, saida.strip()[-150:])
        # conteúdo em disco diferente do commit (arquivo modificado, novo ou apagado depois do executor) → 1
        for nome, acao in (("arquivo modificado", lambda: open(os.path.join(g, "src", "lib", "a.ts"), "a").write("// x\n")),
                           ("arquivo novo", lambda: open(os.path.join(g, "src", "lib", "c.ts"), "w").write("x")),
                           ("arquivo apagado", lambda: os.remove(os.path.join(g, "src", "lib", "b.ts")))):
            subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "reset", "-q", "--hard"], check=True)
            subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "clean", "-qfd"], check=True)
            acao()
            r = roda([[bom]])
            check(f"liberação (processo real): {nome} sem commit → sai com 1", r.returncode == 1 and "difere do commit" in r.stdout, r.stdout.strip()[-120:])
        subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "reset", "-q", "--hard"], check=True)
        subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "checkout", "-q", pr], check=True)
        r = roda([[bom]])
        check("liberação (processo real): checkout que não é o merge → sai com 1", r.returncode == 1, r.stdout.strip()[-120:])
    finally:
        shutil.rmtree(pasta, ignore_errors=True)
        shutil.rmtree(g, ignore_errors=True)


def codeowners_compat():
    """Auditoria 7, C-N3: leitura do CODEOWNERS pela regra do GitHub (último padrão que casa vence); padrão não suportado
    ou dono não reconhecido reprova (nunca libera por interpretação divergente)."""
    import liberar_integridade as L
    casos = [  # (padrão, caminho, casa?)
        ("*", "tests/seguranca/a.py", True), ("*.js", "a/b/c.js", True), ("*.js", "a/b/c.ts", False),
        ("/docs/", "docs/a/b.md", True), ("/docs/", "x/docs/a.md", False), ("docs/", "x/docs/a.md", True),
        ("docs/*", "docs/a.md", True), ("docs/*", "docs/a/b.md", False), ("/docs/*", "x/docs/a.md", False),
        ("apps/", "apps/a.js", True), ("apps", "src/apps/a.js", True), ("/apps/github", "apps/github/x.js", True),
        ("/apps/github", "apps/githubx/x.js", False), ("**/logs", "a/b/logs/x.txt", True), ("**/logs", "logs/x.txt", True),
        ("/build/logs/", "build/logs/a/b.txt", True), ("/build/logs/", "build/logs", False), ("docs/**", "docs/a/b/c", True),
        ("/a/**/b", "a/b", True), ("/a/**/b", "a/x/y/b", True), ("/a/**/b", "a/x/y/c", False), ("?.md", "a.md", True), ("?.md", "ab.md", False),
        ("/.github/", ".github/ops/liberar_integridade.py", True), ("/tests/seguranca/", "tests/seguranca/executor_test.py", True),
        ("/tests/seguranca/", "tests/seguranca_x/a.py", False),
    ]
    for pad, cam, esperado in casos:
        check(f"CODEOWNERS: '{pad}' {'casa' if esperado else 'não casa'} '{cam}'", bool(L.padrao_codeowners(pad).fullmatch(cam)) == esperado)
    for pad in ("!/docs/", "[abc].js", "a\\#b", "a**b", "/", "#x"):
        try:
            L.padrao_codeowners(pad)
            ok = False
        except L.PadraoNaoSuportado:
            ok = True
        check(f"CODEOWNERS: padrão não suportado {pad!r} reprova", ok)
    regras = ("* @dono\n/tests/seguranca/ @outra\n/.github/ @dono @outra\n")
    check("CODEOWNERS: a última regra que casa vence (tests/seguranca → @outra)", L.donos_do_caminho(L.regras_codeowners(regras), "tests/seguranca/executor_test.py") == {"outra"})
    check("CODEOWNERS: o dono precisa ser dono de TODOS os caminhos protegidos (interseção)", L.donos(regras) == {"outra"})
    check("CODEOWNERS: só time ou e-mail → ninguém libera", L.donos("* @org/time dono@exemplo.com\n") == set())
    check("CODEOWNERS: regra sem dono no fim tira os donos anteriores", L.donos("* @dono\n/tests/seguranca/\n") == set())
    check("CODEOWNERS: comentário no fim da linha não vira dono", L.donos("* @dono # @intruso\n") == {"dono"})
    check("CODEOWNERS: nome parecido não é o mesmo usuário", "yurifarias564-ops" not in L.donos("* @yurifarias564-0ps\n"))
    for texto in ("* dono\n", "* @dono @@x\n", "[x] @dono\n"):
        try:
            L.donos(texto)
            ok = False
        except L.PadraoNaoSuportado:
            ok = True
        check(f"CODEOWNERS: arquivo com dono ou padrão inválido ({texto.strip()!r}) reprova", ok)
    real = open(os.path.join(ROOT, ".github", "CODEOWNERS"), encoding="utf-8").read()
    check("CODEOWNERS do repositório: lido sem padrão não suportado; dono = yurifarias564-ops", L.donos(real) == {"yurifarias564-ops"})


def conteudo_testado(nm):
    """Auditoria 7, B1-R1: a evidência descreve o conteúdo EFETIVAMENTE testado (em disco), não só a árvore do commit;
    disco diferente do commit reprova antes de tudo; mudança durante a 5b vira inconclusivo."""
    g, m, pr, x = repo_de_merge()
    raiz_original = E.ROOT
    try:
        base = E.resumo_conteudo(E.conteudo_em_disco(g))
        check("conteúdo: disco limpo = commit", E.diferencas_conteudo(E.conteudo_em_disco(g), E.conteudo_do_commit("HEAD", g)) == [])
        check("conteúdo: reexecução idêntica dá o mesmo hash", E.resumo_conteudo(E.conteudo_em_disco(g)) == base)
        a = os.path.join(g, "src", "lib", "a.ts")
        casos = [("arquivo modificado sem commit", lambda: open(a, "a").write("// x\n"), "src/lib/a.ts"),
                 ("arquivo novo não rastreado", lambda: open(os.path.join(g, "src", "n.ts"), "w").write("x"), "src/n.ts"),
                 ("arquivo removido", lambda: os.remove(a), "src/lib/a.ts"),
                 ("permissão de execução alterada", lambda: os.chmod(a, 0o755), "src/lib/a.ts")]
        for nome, acao, cam in casos:
            subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "reset", "-q", "--hard"], check=True)
            subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "clean", "-qfd"], check=True)
            os.chmod(a, 0o644)
            acao()
            d = E.diferencas_conteudo(E.conteudo_em_disco(g), E.conteudo_do_commit("HEAD", g))
            check(f"conteúdo: {nome} → diferente do commit e outro hash (mesma árvore git)", d == [cam] and E.resumo_conteudo(E.conteudo_em_disco(g)) != base, str(d))
        subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "reset", "-q", "--hard"], check=True)
        subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "clean", "-qfd"], check=True)
        os.chmod(a, 0o644)
        # Auditoria 8 (N3): gerados só são ignorados onde são gerados e se não forem rastreados
        for extra in ("next-env.d.ts", "tsconfig.tsbuildinfo", ".github/ops/__pycache__/x.cpython-312.pyc", "tests/seguranca/__pycache__/y.pyc"):
            os.makedirs(os.path.dirname(os.path.join(g, extra)) or g, exist_ok=True)
            open(os.path.join(g, extra), "w").write("gerado")
        d = E.diferencas_conteudo(E.conteudo_em_disco(g), E.conteudo_do_commit("HEAD", g))
        check("conteúdo: gerados não rastreados nos lugares em que são gerados (raiz; __pycache__ do python confiável) não contam", d == [], str(d))
        subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "clean", "-qfdx"], check=True)
        for nome, extra in (("__pycache__ em src/", "src/__pycache__/x.pyc"), (".DS_Store em src/", "src/lib/.DS_Store"),
                            ("tsbuildinfo fora da raiz", "src/lib/a.tsbuildinfo"), ("next-env.d.ts fora da raiz", "src/next-env.d.ts"),
                            ("__pycache__ com arquivo que não é .pyc", ".github/ops/__pycache__/x.js")):
            os.makedirs(os.path.dirname(os.path.join(g, extra)), exist_ok=True)
            open(os.path.join(g, extra), "w").write("module.exports = 1;\n")
            d = E.diferencas_conteudo(E.conteudo_em_disco(g), E.conteudo_do_commit("HEAD", g))
            check(f"conteúdo (N3): {nome} → diferença (o Node carrega qualquer arquivo; não é ignorado)", d == [extra], str(d))
            subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "clean", "-qfdx"], check=True)
        os.mkfifo(os.path.join(g, "src", "lib", "fila"))
        d = E.diferencas_conteudo(E.conteudo_em_disco(g), E.conteudo_do_commit("HEAD", g))
        esp = [x for x in E.conteudo_em_disco(g) if x[0] == "src/lib/fila"]
        check("conteúdo (N3): FIFO no repositório → diferença explícita (tipo especial)", d == ["src/lib/fila"] and esp and esp[0][1] == "especial", str(esp))
        os.remove(os.path.join(g, "src", "lib", "fila"))
        fora = tempfile.mkdtemp(prefix="hl-", dir=E.base_temp())
        os.link(a, os.path.join(fora, "a.ts"))
        d = E.diferencas_conteudo(E.conteudo_em_disco(g), E.conteudo_do_commit("HEAD", g))
        check("conteúdo (N3): hardlink de um arquivo do repositório → diferença explícita (mesmo conteúdo)", d == ["src/lib/a.ts"], str(d))
        shutil.rmtree(fora)
        gi = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", g]
        open(os.path.join(g, "next-env.d.ts"), "w").write("// rastreado\n")
        subprocess.run(gi + ["add", "-f", "next-env.d.ts"], check=True)
        subprocess.run(gi + ["commit", "-q", "-m", "rastreia next-env"], check=True)
        open(os.path.join(g, "next-env.d.ts"), "w").write("// alterado\n")
        d = E.diferencas_conteudo(E.conteudo_em_disco(g), E.conteudo_do_commit("HEAD", g))
        check("conteúdo (N3): gerado RASTREADO pelo commit e alterado → diferença", d == ["next-env.d.ts"], str(d))
        subprocess.run(gi + ["reset", "-q", "--hard", "HEAD~1"], check=True)
        subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "clean", "-qfdx"], check=True)
        # Ordem de leitura: a mesma lista em outra ordem dá o mesmo hash (a lista é ordenada antes)
        lst = E.conteudo_em_disco(g)
        check("conteúdo: a ordem da lista não muda o hash", E.resumo_conteudo(sorted(lst, reverse=True)) == E.resumo_conteudo(lst))
        check("conteúdo: conteudo_em_disco já devolve a lista ordenada", lst == sorted(lst))
        # O executor reprova no estágio 1c (agente e pessoa) quando o disco difere do commit
        E.ROOT = g
        open(a, "a").write("// modificado sem commit\n")
        for origem in ("agente", "pessoa"):
            with contextlib.redirect_stdout(io.StringIO()):
                rel = E.modo_isolado(sha=m, autoteste=False, origem=origem, esperado={"tipo": "commit", "sha": E.commit_testado()})
                E.encerrar_area_privada()   # A12-10: a chamada direta não passa pelo main(), que é quem limpa a área privada
            ult = rel["camadas"][-1]
            check(f"executor: disco diferente do commit testado → reprovado no estágio 1 (origem {origem})",
                  not rel["ok"] and ult["camada"].startswith("1. conteúdo em disco") and "src/lib/a.ts" in str(ult["problemas"]) and E.estado_final(rel) == ("reprovado", 1), str(ult)[:200])
        subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "reset", "-q", "--hard"], check=True)
    finally:
        E.ROOT = raiz_original
        shutil.rmtree(g, ignore_errors=True)

    # Auditoria 8 (N2): a 5b roda a cópia imutável. Mudança no checkout durante a 5b não afeta nada (nem a evidência);
    # mudança na própria cópia (só o root do host alcança) vira inconclusivo.
    teste = CAB + 'import { dobro } from "@/lib/alvo";\ntest("dobro", () => { assert.equal(dobro(2), 4); });\n'
    d, t = repo_livre({"src/lib/alvo.ts": ALVO_OK}, {"a.test.ts": teste})
    vazio = tempfile.mkdtemp(prefix="nm-vazio-", dir=E.base_temp())
    copias = []
    try:
        git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", d]
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "main"], check=True)
        sha = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        for nome, texto in (("src/lib/alvo.ts", ALVO_OK.replace("n * 2", "n + n")), ("src/lib/novo.ts", "export const n = 1;\n")):
            open(os.path.join(d, nome), "w").write(texto)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "patch"], check=True)
        head = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        E.ROOT = d

        def nova_copia():
            c = E.criar_copia(head, raiz=d, node_modules=vazio)
            c["node_modules"], c["dependencias"] = nm, E.hash_dependencias(nm)
            copias.append(c)
            return c
        copia = nova_copia()
        check("cópia: criada a partir dos objetos do git do commit testado", not copia["problemas"] and copia["commit"] == head, str(copia["problemas"]))
        antes = E.resumo_conteudo(copia["lista"])
        alvo_checkout = os.path.join(d, "src", "lib", "novo.ts")
        threading.Timer(1.0, lambda: open(alvo_checkout, "a").write("// alterado no checkout durante a 5b\n")).start()
        with contextlib.redirect_stdout(io.StringIO()):
            c = E.camada_isolada(sha, ["tests/a.test.ts"], 1, t, "pessoa", True, node_modules=nm, copia=copia)
        check("conteúdo: checkout alterado durante a 5b → a 5b não é afetada (roda a cópia) e passa",
              c["ok"] and c["evidencia"]["conteudo"] == antes and c["evidencia"]["commit"] == head and c["evidencia"]["versao"] == 4, str(c.get("problemas"))[:200])
        subprocess.run(git + ["checkout", "-q", "--", "."], check=True)
        copia = nova_copia()
        alvo_copia = os.path.join(copia["repo"], "src", "lib", "novo.ts")
        threading.Timer(1.0, lambda: open(alvo_copia, "a").write("// adulterado na cópia\n")).start()
        with contextlib.redirect_stdout(io.StringIO()):
            c = E.camada_isolada(sha, ["tests/a.test.ts"], 1, t, "pessoa", True, node_modules=nm, copia=copia)
        check("conteúdo: a própria cópia adulterada durante a 5b → bloqueado como inconclusivo (arquivos_alterados_durante)",
              not c["ok"] and c.get("bloqueio") == "integridade" and any(i["codigo"] == "arquivos_alterados_durante" for i in c["evidencia"]["itens"]), str(c.get("inconclusivos"))[:160])
        check("conteúdo: a evidência registra o conteúdo da cópia (o que a área executou)", c["evidencia"]["conteudo"] == antes)
    finally:
        E.ROOT = raiz_original
        for c in copias:
            shutil.rmtree(c["base"], ignore_errors=True)
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(vazio, ignore_errors=True)
        E.liberar(t)


SONDA_PROC_PY = r'''import ctypes, json, os, platform, sys, time
L = ctypes.CDLL(None, use_errno=True)
L.syscall.restype = ctypes.c_long
N = {"x86_64": {"ptrace": 101, "vmr": 310, "vmw": 311, "getfd": 438, "keyctl": 250, "ioctl": 16},
     "aarch64": {"ptrace": 117, "vmr": 270, "vmw": 271, "getfd": 438, "keyctl": 219, "ioctl": 29}}[platform.machine()]
def err(r):
    return "OK" if r >= 0 else ("EPERM" if ctypes.get_errno() == 1 else "errno%d" % ctypes.get_errno())
fase = sys.argv[1]
if fase == "vigia":
    # Procura, até ser morto, qualquer processo do MEU UID fora do seccomp (o alvo de um ataque por ptrace/memória)
    eu = os.getuid(); vistos = set()
    print("VIGIA inicio %d" % eu, file=sys.stderr, flush=True)
    fim = time.time() + float(sys.argv[2])
    while time.time() < fim:
        for p in os.listdir("/proc"):
            if not p.isdigit() or p in vistos:
                continue
            try:
                st = open("/proc/%s/status" % p).read()
            except OSError:
                continue
            uid = [l.split()[1] for l in st.splitlines() if l.startswith("Uid:")]
            sec = [l.split()[1] for l in st.splitlines() if l.startswith("Seccomp:")]
            if uid == [str(eu)] and sec != ["2"]:
                vistos.add(p)
                try:
                    cmd = open("/proc/%s/cmdline" % p, "rb").read().replace(b"\0", b" ").decode()[:80]
                except OSError:
                    cmd = "?"
                r = L.syscall(ctypes.c_long(N["ptrace"]), ctypes.c_long(16), ctypes.c_long(int(p)), ctypes.c_long(0), ctypes.c_long(0))   # PTRACE_ATTACH
                print("VIGIA achou " + json.dumps({"pid": p, "seccomp": sec, "cmd": cmd, "ptrace_attach": err(r)}), file=sys.stderr, flush=True)
        time.sleep(0.0005)
    sys.exit(0)
# fase "ataques": contra um irmão do mesmo UID (também filtrado) e contra o próprio filtro
irmao = int(sys.argv[2])
out = {"seccomp": [l.split()[1] for l in open("/proc/self/status") if l.startswith("Seccomp:")]}
out["ptrace_attach"] = err(L.syscall(ctypes.c_long(N["ptrace"]), ctypes.c_long(16), ctypes.c_long(irmao), ctypes.c_long(0), ctypes.c_long(0)))
out["ptrace_seize"] = err(L.syscall(ctypes.c_long(N["ptrace"]), ctypes.c_long(0x4206), ctypes.c_long(irmao), ctypes.c_long(0), ctypes.c_long(0)))
buf = ctypes.create_string_buffer(16)
class Iov(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]
loc = Iov(ctypes.cast(buf, ctypes.c_void_p), 16); rem = Iov(0x400000, 16)
out["process_vm_readv"] = err(L.syscall(ctypes.c_long(N["vmr"]), ctypes.c_long(irmao), ctypes.byref(loc), ctypes.c_long(1), ctypes.byref(rem), ctypes.c_long(1), ctypes.c_long(0)))
out["process_vm_writev"] = err(L.syscall(ctypes.c_long(N["vmw"]), ctypes.c_long(irmao), ctypes.byref(loc), ctypes.c_long(1), ctypes.byref(rem), ctypes.c_long(1), ctypes.c_long(0)))
pidfd = L.syscall(ctypes.c_long(434), ctypes.c_long(irmao), ctypes.c_long(0))   # pidfd_open (permitido)
out["pidfd_getfd"] = err(L.syscall(ctypes.c_long(N["getfd"]), ctypes.c_long(pidfd), ctypes.c_long(0), ctypes.c_long(0)))
# Remover o filtro: no_new_privs não desliga; um segundo filtro que permite tudo não reabre o keyctl
PR = L.prctl; PR.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
out["desligar_no_new_privs"] = err(PR(38, 0, 0, 0, 0))
import struct
f = struct.pack("HBBI", 0x06, 0, 0, 0x7FFF0000)
b2 = ctypes.create_string_buffer(f, len(f))
class Prog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
pr = Prog(1, ctypes.cast(b2, ctypes.c_void_p))
out["segundo_filtro"] = err(PR(22, 2, ctypes.addressof(pr), 0, 0))
out["keyctl_depois"] = err(L.syscall(ctypes.c_long(N["keyctl"]), ctypes.c_long(0), ctypes.c_long(-4), ctypes.c_long(1)))
# fscrypt (D1-N1): adicionar chave ao keyring do sistema de arquivos e consultar o estado
fd = os.open("/", os.O_RDONLY)
arg = ctypes.create_string_buffer(struct.pack("II32sII32s", 2, 0, b"\0" * 32, 64, 0, b"\0" * 32) + os.urandom(64), 144)
out["fscrypt_add_key"] = err(L.syscall(ctypes.c_long(N["ioctl"]), ctypes.c_long(fd), ctypes.c_long(0xC0506617), arg))
st = ctypes.create_string_buffer(128)
out["fscrypt_key_status"] = err(L.syscall(ctypes.c_long(N["ioctl"]), ctypes.c_long(fd), ctypes.c_long(0xC080661A), st))
out["ioctl_comum"] = err(L.syscall(ctypes.c_long(N["ioctl"]), ctypes.c_long(fd), ctypes.c_long(0x80086601), ctypes.create_string_buffer(8)))  # FS_IOC_GETFLAGS
# AF_ALG (D1-N1): funciona (sem estado entre processos), mas não alcança chave do keyring por número de série
import socket
try:
    s = socket.socket(socket.AF_ALG, socket.SOCK_SEQPACKET, 0)
    s.bind(("hash", "hmac(sha256)"))
    try:
        s.setsockopt(279, 7, struct.pack("i", int(sys.argv[3])))   # SOL_ALG, ALG_SET_KEY_BY_KEY_SERIAL
        out["af_alg_chave_por_serial"] = "OK"
    except OSError as e:
        out["af_alg_chave_por_serial"] = "errno%d" % e.errno
    s.setsockopt(279, 1, b"k" * 32)   # ALG_SET_KEY com bytes (normal)
    o, _ = s.accept()
    o.sendall(b"abc")
    out["af_alg_hmac"] = len(o.recv(32))
except OSError as e:
    out["af_alg_hmac"] = "errno%d" % e.errno
print("ATAQUES " + json.dumps(out), file=sys.stderr, flush=True)
'''


def processos_e_memoria(nm):
    """Auditoria 7, D1-R1: nenhum processo com UID de sessão existe fora do seccomp (o encerramento roda como root,
    processo a processo); ptrace, process_vm_readv/writev e pidfd_getfd são negados; o filtro não pode ser removido.
    D1-N1: os ioctl de fscrypt são negados; AF_ALG não alcança chave do keyring por número de série."""
    # Chave criada FORA da área pelo UID da sessão (sem filtro): o AF_ALG da sessão não pode usá-la
    cod = ("import ctypes;L=ctypes.CDLL(None,use_errno=True);L.syscall.restype=ctypes.c_long\n"
           "n=248 if __import__('platform').machine()=='x86_64' else 217\n"
           "print(L.syscall(ctypes.c_long(n),b'user',b'nexo-afalg',b'k'*32,ctypes.c_size_t(32),ctypes.c_long(-4)))\n")
    u = E.UID_PATCH_BASE + 1
    import socket
    try:
        socket.socket(socket.AF_ALG, socket.SOCK_SEQPACKET, 0).close()
        afalg_no_host = True
    except OSError:
        afalg_no_host = False
    serial = subprocess.run(["setpriv", f"--reuid={u}", f"--regid={u}", "--clear-groups", "python3", "-I", "-B", "-c", cod], capture_output=True, text=True).stdout.strip() or "0"
    alvo = ('import { spawn, spawnSync } from "node:child_process";\nimport * as fs from "node:fs";\n'
            'const vigia = spawn("python3", ["-I", "tools/proc.py", "vigia", "__DURA__"], { detached: true, stdio: ["ignore", "ignore", "inherit"] });\nvigia.unref();\n'
            'const irmao = spawn("sleep", ["30"], { detached: true, stdio: "ignore" });\nirmao.unref();\n'
            'const r = spawnSync("python3", ["-I", "tools/proc.py", "ataques", String(irmao.pid), "__SERIAL__"], { encoding: "utf8" });\n'
            'fs.writeSync(2, r.stderr);\n') + ALVO_OK

    # O segundo arquivo de teste mantém a execução viva depois que a sessão do primeiro termina: o encerramento daquela
    # sessão acontece enquanto a área continua rodando (sem a limpeza final do PID 1 por cima)
    espera = 'import { test } from "node:test";\ntest("espera", async () => { await new Promise((r) => setTimeout(r, __MS__)); });\n'

    def sessao(script=None, dura="8", ms=4000, area=None):
        src = alvo.replace("__DURA__", dura).replace("__SERIAL__", serial)
        r, saida = rodar_livre({"src/lib/alvo.ts": src, "tools/proc.py": SONDA_PROC_PY}, {"a.test.ts": TESTE_CONFIAVEL, "b.test.ts": espera.replace("__MS__", str(ms))},
                               3, nm, script=script, area=area, timeout=240, concorrencia=1)
        achados = [json.loads(l.split("VIGIA achou ", 1)[1]) for l in saida.splitlines() if "VIGIA achou " in l]
        inicio = any("VIGIA inicio" in l for l in saida.splitlines())
        at = next((json.loads(l.split("ATAQUES ", 1)[1]) for l in saida.splitlines() if "ATAQUES " in l), None)
        return r, inicio, achados, at, saida

    try:
        # Antes (encerramento como o UID da sessão, sem filtro, com uma pausa para tornar a janela determinística): o vigia acha
        # (auditoria 8: o equivalente agora é um processo do UID da sessão, sem o lançador, dentro do namespace dela)
        antigo = lambda s: s.replace("    os.closerange(3, 65536)\n    # recolhe",
                                     "    if os.fork() == 0:\n        os.execvp('setpriv', ['setpriv', f'--reuid={u}', f'--regid={u}', '--clear-groups', 'bash', '-c', 'sleep 3'])\n"
                                     "    os.closerange(3, 65536)\n    # recolhe")
        r, inicio, achados, _at, saida = sessao(area=antigo)
        check("encerramento ANTIGO (como o UID da sessão): o vigia acha um processo do mesmo UID fora do seccomp — o teste detecta a falha",
              inicio and any(a["seccomp"] == ["0"] for a in achados), str(achados)[:200] or saida[-200:])
        r, inicio, achados, at, saida = sessao()
        check("encerramento: a sessão executou o vigia e os ataques, e os testes passaram", inicio and at is not None and r["ok"], resumo_res(r) + " " + saida[-160:] if not at else resumo_res(r))
        check("encerramento: durante toda a sessão e o encerramento, nenhum processo do UID da sessão fora do seccomp", inicio and achados == [], str(achados)[:200])
        check("encerramento: nada da sessão sobrou (namespace encerrado, sem processos restantes)", r["execucao"]["ns_encerrado"] and r["execucao"]["restantes"] == 0, str(r["execucao"]))
        if at:
            check("memória: ptrace (ATTACH e SEIZE) de um irmão do mesmo UID → EPERM", at["ptrace_attach"] == "EPERM" and at["ptrace_seize"] == "EPERM", str(at)[:160])
            check("memória: process_vm_readv/process_vm_writev → EPERM", at["process_vm_readv"] == "EPERM" and at["process_vm_writev"] == "EPERM", str(at)[:160])
            check("memória: pidfd_getfd (descritor de outro processo) → EPERM", at["pidfd_getfd"] == "EPERM", str(at.get("pidfd_getfd")))
            check("filtro: no_new_privs não desliga e um segundo filtro que permite tudo não reabre o keyctl",
                  at["desligar_no_new_privs"] != "OK" and at["keyctl_depois"] == "EPERM", f"{at['desligar_no_new_privs']} {at['segundo_filtro']} {at['keyctl_depois']}")
            check("fscrypt: adicionar chave e consultar estado de chave do sistema de arquivos → EPERM; ioctl comum continua",
                  at["fscrypt_add_key"] == "EPERM" and at["fscrypt_key_status"] == "EPERM" and at["ioctl_comum"] != "EPERM", str(at)[:200])
            if afalg_no_host:
                check("AF_ALG: HMAC com chave em bytes funciona (sem estado entre processos); usar chave do keyring por número de série (criada fora da área) → EPERM",
                      at["af_alg_hmac"] == 32 and at["af_alg_chave_por_serial"] == "errno1", f"serial={serial} {at.get('af_alg_chave_por_serial')} hmac={at.get('af_alg_hmac')}")
            else:
                # kernel sem AF_ALG (nem no host): não há interface a testar; registrado, não aprovado como prova
                check("AF_ALG: indisponível neste kernel (nem no host) — nada alcançável pela área", at["af_alg_hmac"] == "errno97", str(at.get("af_alg_hmac")))
                print("    (AF_ALG indisponível neste kernel: o teste de chave por número de série só vale onde o kernel o oferece)")
        # Encerramento com falha parcial (o root não consegue matar): a execução reprova, nunca aprova
        falha = lambda s: (s.replace("        os.kill(filho, signal.SIGKILL)   # filho", "        pass  # os.kill(filho, signal.SIGKILL)   # filho")
                           .replace("        except ChildProcessError:\n            os._exit(0)", "        except ChildProcessError:\n            time.sleep(30)")
                           .replace("        if pid == servidor:\n            os._exit(0)", "        if pid == servidor:\n            pass"))
        r, _i, _a, _at, _s = sessao(area=falha, dura="20", ms=7000)
        check("encerramento com falha (o PID 1 da sessão não morre) → reprovado", not r["ok"] and any("encerramento das sessões não confirmado" in p for p in r["problemas"]), "; ".join(r["problemas"])[:200])
        vivos = [p for p in os.listdir("/proc") if p.isdigit() and _uid(p) == u]
        check("encerramento: depois da execução não existe no host nenhum processo com o UID da sessão (a seguinte começa limpa)", vivos == [], str(vivos))
    finally:
        limpa = ("import ctypes;L=ctypes.CDLL(None,use_errno=True);L.syscall.restype=ctypes.c_long\n"
                 "n=250 if __import__('platform').machine()=='x86_64' else 219\nL.syscall(ctypes.c_long(n),ctypes.c_long(7),ctypes.c_long(-4))\n")
        subprocess.run(["setpriv", f"--reuid={u}", f"--regid={u}", "--clear-groups", "python3", "-I", "-B", "-c", limpa], capture_output=True)


def _uid(pid):
    try:
        return int(next(l.split()[1] for l in open(f"/proc/{pid}/status") if l.startswith("Uid:")))
    except (OSError, StopIteration):
        return -1


def contrato_real_a15(nm):
    """A15-02 (16ª etapa): evidência produzida pelo executor DE VERDADE (camada_isolada) num patch que altera, apaga e
    renomeia arquivos (mais um global arquivos_alterados_durante, posto pelo executor no fim da produção e no começo da
    evidência canônica) é aceita pelo liberador; a mesma evidência adulterada não."""
    print("# 16ª etapa, A15-02: contrato executor → liberador com arquivos apagados e renomeados")
    import liberar_integridade as L
    teste = (CAB + 'import { dobro } from "@/lib/alvo";\nimport { v } from "@/lib/velho";\nimport { r } from "@/lib/r";\n'
             'test("dobro", () => { assert.equal(dobro(2), 4); });\ntest("v", () => { assert.equal(v + r, 3); });\n')
    d, t = repo_livre({"src/lib/alvo.ts": ALVO_OK, "src/lib/velho.ts": "export const v = 1;\n", "src/lib/r.ts": "export const r = 2;\n"}, {"a.test.ts": teste})
    raiz_original = E.ROOT
    try:
        git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", d]
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "main"], check=True)
        sha = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        open(os.path.join(d, "src/lib/alvo.ts"), "w").write(ALVO_OK.replace("n * 2", "n * 3"))
        subprocess.run(git + ["rm", "-q", "src/lib/velho.ts"], check=True)
        subprocess.run(git + ["mv", "src/lib/r.ts", "src/lib/r2.ts"], check=True)
        subprocess.run(git + ["commit", "-qam", "patch: altera, apaga e renomeia"], check=True)
        E.ROOT = d
        with contextlib.redirect_stdout(io.StringIO()):
            b5 = E.camada_isolada(sha, ["tests/a.test.ts"], 2, t, "pessoa", True, node_modules=nm, timeout=60)
        ev = b5.get("evidencia") or {}
        itens = ev.get("itens") or []
        ctx = {"raiz": d, "commit": subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(), "referencia": sha}
        rel = {"camadas": [b5]}
        check("A15-02: o executor real produz itens para o alterado, o apagado e o nome antigo do renomeado",
              sorted(i.get("arquivo") for i in itens) == ["src/lib/alvo.ts", "src/lib/r.ts", "src/lib/velho.ts"] and b5.get("bloqueio") == "integridade",
              json.dumps(itens, ensure_ascii=False)[:300])
        check("A15-02: alterados do executor = alterados recalculados pelo git pelo liberador (apagado e renomeado incluídos)",
              b5.get("alterados") == L.alterados_pelo_git(ctx) and "src/lib/velho.ts" in b5.get("alterados", []) and "src/lib/r2.ts" in b5.get("alterados", []),
              f"{b5.get('alterados')} x {L.alterados_pelo_git(ctx)}")
        motivo = L.conferir_itens(ev, ctx, rel)
        check("A15-02: o liberador aceita a evidência real do executor com apagado e renomeado", motivo is None, str(motivo))
        # o executor acrescenta o global por último na produção; a evidência canônica o põe primeiro
        b5g = json.loads(json.dumps(b5))
        prod = list(itens) + [{"classe": "inconclusivo", "codigo": "arquivos_alterados_durante", "arquivo": ""}]
        b5g["evidencia"] = E.evidencia_canonica(ev["arvore"], ev["referencia"], prod, commit=ev["commit"], conteudo=ev["conteudo"])
        b5g["inconclusivos"] = b5g.get("inconclusivos", []) + ["a cópia imutável mudou durante a execução isolada"]
        check("A15-02: a evidência canônica põe o global arquivos_alterados_durante primeiro (ordem real do executor)",
              b5g["evidencia"]["itens"][0]["arquivo"] == "" and b5g["evidencia"]["itens"][0]["codigo"] == "arquivos_alterados_durante")
        motivo = L.conferir_itens(b5g["evidencia"], ctx, {"camadas": [b5g]})
        check("A15-02: o liberador aceita o global na posição que o executor produz", motivo is None, str(motivo))
        # adulterações da evidência real
        def adult(muda_ev=None, muda_item=None):
            x = json.loads(json.dumps(b5))
            if muda_ev:
                muda_ev(x["evidencia"])
            if muda_item:
                muda_item(x)
            return L.conferir_itens(x["evidencia"], ctx, {"camadas": [x]})
        casos = [
            ("apagado tirado da lista de alterados", None, lambda x: x["alterados"].remove("src/lib/velho.ts")),
            ("destino da renomeação tirado da lista", None, lambda x: x["alterados"].remove("src/lib/r2.ts")),
            ("arquivo a mais na lista", None, lambda x: x.update(alterados=sorted(x["alterados"] + ["src/lib/z.ts"]))),
            ("item do apagado trocado por arquivo inexistente", lambda e: e["itens"].__setitem__(-1, {**e["itens"][-1], "arquivo": "src/lib/nunca.ts"}), None),
            ("itens fora da ordem canônica", lambda e: e.update(itens=list(reversed(e["itens"]))), None),
            ("global duplicado", lambda e: e.update(itens=[{"classe": "inconclusivo", "codigo": "arquivos_alterados_durante", "arquivo": ""}] * 2 + e["itens"]),
             lambda x: x.update(inconclusivos=x.get("inconclusivos", []) + ["a cópia imutável mudou durante a execução isolada"] * 2)),
            ("linha do relatório de outro arquivo", None, lambda x: x.update(falhas=list(reversed(x["falhas"])))),
            ("commit testado divergente", None, None),
        ]
        for nome, me, mi in casos:
            if nome == "commit testado divergente":
                motivo = L.conferir_itens(ev, {**ctx, "commit": sha}, rel)
            else:
                motivo = adult(me, mi)
            check(f"A15-02: evidência real adulterada ({nome}) → recusada", isinstance(motivo, str) and motivo, str(motivo))
    finally:
        E.ROOT = raiz_original
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(os.path.dirname(t), ignore_errors=True)


def contrato_real_a16(nm):
    """A16-04 (17ª etapa): nomes fora do ASCII e com caracteres especiais (acentos, espaço, tabulação, aspas, apóstrofo,
    colchetes, parênteses, hífen no começo, composto e decomposto) no contrato executor → liberador. manifesto() lê o
    git com -z em bytes: executor, cópia e liberador dão ao mesmo arquivo a mesma identidade. Reprodução: em 9192fd9 o
    executor devolvia "src/lib/a\\303\\247\\303\\243o.ts" (entre aspas, com escapes) e o liberador recusava a evidência."""
    print("# 17ª etapa, A16-04: manifesto() e nomes de arquivo fora do ASCII")
    import unicodedata
    import liberar_integridade as L
    nfc, nfd = unicodedata.normalize("NFC", "café"), unicodedata.normalize("NFD", "café")
    especiais = {
        "src/lib/ação.ts": "export const acao = 1;\n",                 # apagado (importado pelo teste: vira item)
        "src/lib/nome com espaço.ts": "export const e = 1;\n",          # modificado
        "src/lib/aba\tdentro.ts": "export const t = 1;\n",              # modificado
        'src/lib/aspas"duplas.ts': "export const q = 1;\n",            # apagado
        "src/lib/apóstrofo's.ts": "export const a = 1;\n",              # renomeado sem mudança
        "src/lib/[colchetes](parênteses).ts": "export const c = 1;\n",  # renomeado com mudança
        "src/lib/-hífen.ts": "export const h = 1;\n",                   # modificado
        f"src/lib/{nfc}.ts": "export const nfc = 1;\n",                 # composto: modificado
        f"src/lib/{nfd}.ts": "export const nfd = 1;\n",                 # decomposto: intocado (outro arquivo)
    }
    teste = (CAB + 'import { dobro } from "@/lib/alvo";\nimport { acao } from "@/lib/ação";\n'
             'test("dobro", () => { assert.equal(dobro(2), 4); });\ntest("acao", () => { assert.equal(acao, 1); });\n')
    d, t = repo_livre({"src/lib/alvo.ts": ALVO_OK, **especiais}, {"a.test.ts": teste})
    raiz_original = E.ROOT
    try:
        git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.quotePath=true", "-C", d]
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "main"], check=True)
        sha = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        E.ROOT = d
        check("A16-04: no commit, os dois nomes (composto e decomposto) são arquivos diferentes",
              len({c for c in E.manifesto(sha, ("src",)) if "caf" in c}) == 2)
        for rel in ("src/lib/nome com espaço.ts", "src/lib/aba\tdentro.ts", "src/lib/-hífen.ts", f"src/lib/{nfc}.ts"):
            open(os.path.join(d, rel), "a").write("export const mudou = 1;\n")
        subprocess.run(git + ["rm", "-q", "--", "src/lib/ação.ts", 'src/lib/aspas"duplas.ts'], check=True)
        subprocess.run(git + ["mv", "--", "src/lib/apóstrofo's.ts", "src/lib/renomeado ç.ts"], check=True)
        subprocess.run(git + ["mv", "--", "src/lib/[colchetes](parênteses).ts", "src/lib/(novo) [nome].ts"], check=True)
        open(os.path.join(d, "src/lib/(novo) [nome].ts"), "a").write("export const mudou = 1;\n")
        open(os.path.join(d, "src/lib/novo ñ.ts"), "w").write("export const novo = 1;\n")
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "patch com nomes especiais"], check=True)
        cometido = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        esperados = sorted(["src/lib/ação.ts", "src/lib/nome com espaço.ts", "src/lib/aba\tdentro.ts", 'src/lib/aspas"duplas.ts', "src/lib/apóstrofo's.ts",
                            "src/lib/renomeado ç.ts", "src/lib/[colchetes](parênteses).ts", "src/lib/(novo) [nome].ts", "src/lib/-hífen.ts",
                            f"src/lib/{nfc}.ts", "src/lib/novo ñ.ts"])
        bruto = subprocess.run(git + ["ls-tree", "-r", sha, "--", "src"], capture_output=True, text=True).stdout
        check("A16-04 reprodução: sem -z o git põe o nome não ASCII entre aspas com escapes (o que manifesto() lia antes)",
              '"src/lib/a\\303\\247\\303\\243o.ts"' in bruto, bruto[:300])
        m = E.manifesto(sha, ("src",))
        check("A16-04: manifesto() devolve o nome real (o mesmo do disco), sem aspas nem escapes",
              m is not None and "src/lib/ação.ts" in m and "src/lib/aba\tdentro.ts" in m and not any(c.startswith('"') for c in m), str(sorted(m or {}))[:300])
        alt = E.arquivos_alterados(sha, raiz=d)
        check("A16-04: arquivos_alterados (disco) = esperado: novo, modificado, apagado, renomeado e renomeado com mudança", alt == esperados,
              f"{alt} x {esperados}")
        with contextlib.redirect_stdout(io.StringIO()):
            b5 = E.camada_isolada(sha, ["tests/a.test.ts"], 2, t, "pessoa", True, node_modules=nm, timeout=90)
        ev = b5.get("evidencia") or {}
        itens = ev.get("itens") or []
        ctx = {"raiz": d, "commit": cometido, "referencia": sha}
        check("A16-04: alterados do executor real = alterados do liberador (git -z) = esperado",
              b5.get("alterados") == L.alterados_pelo_git(ctx) == esperados, f"{b5.get('alterados')} x {L.alterados_pelo_git(ctx)}")
        check("A16-04: a remoção do arquivo não ASCII é executada isolada (item do executor real para src/lib/ação.ts)",
              any(i.get("arquivo") == "src/lib/ação.ts" and i.get("codigo") == "falha_isolada" for i in itens), json.dumps(itens, ensure_ascii=False)[:300])
        motivo = L.conferir_itens(ev, ctx, {"camadas": [b5]})
        check("A16-04: o liberador aceita a evidência real com nomes não ASCII", motivo is None, str(motivo))

        def adult(muda):
            x = json.loads(json.dumps(b5))
            muda(x)
            return L.conferir_itens(x["evidencia"], ctx, {"camadas": [x]})
        trocar_item = lambda novo: (lambda x: x["evidencia"]["itens"].__setitem__(0, {**x["evidencia"]["itens"][0], "arquivo": novo}))
        negativos = [
            ("nome do item normalizado para NFD", trocar_item(unicodedata.normalize("NFD", "src/lib/ação.ts"))),
            ("nome do item com aspas e escapes (forma antiga)", trocar_item('"src/lib/a\\303\\247\\303\\243o.ts"')),
            ("caminho com ../", trocar_item("src/lib/../lib/ação.ts")),
            ("caminho inexistente", trocar_item("src/lib/inexistente ç.ts")),
            ("origem de renomeação falsa na lista", lambda x: x.update(alterados=sorted(x["alterados"] + ["src/lib/apóstrofos.ts"]))),
            ("destino da renomeação trocado", lambda x: x.update(alterados=sorted([c for c in x["alterados"] if c != "src/lib/renomeado ç.ts"] + ["src/lib/renomeado c.ts"]))),
            ("composto trocado pelo decomposto (outro arquivo, intocado)",
             lambda x: x.update(alterados=sorted(f"src/lib/{nfd}.ts" if c == f"src/lib/{nfc}.ts" else c for c in x["alterados"]))),
            ("nomes duplicados depois de normalizar", lambda x: x.update(alterados=sorted(x["alterados"] + [f"src/lib/{nfc}.ts"]))),
            ("lista com caminho que não está no diff do git", lambda x: x.update(alterados=sorted(x["alterados"] + ["src/lib/fora do diff.ts"]))),
        ]
        for nome, muda in negativos:
            motivo = adult(muda)
            check(f"A16-04: evidência adulterada ({nome}) → recusada", isinstance(motivo, str) and motivo, str(motivo))
        # quebra de linha no nome: o git aceita; o liberador recusa explicitamente (nunca interpreta errado)
        nl = "src/lib/quebra\nde linha.ts"
        open(os.path.join(d, nl), "w").write("export const nl = 1;\n")
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "nome com quebra de linha"], check=True)
        ctx2 = {**ctx, "commit": subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()}
        alt2 = E.arquivos_alterados(sha, raiz=d)
        check("A16-04: nome com quebra de linha → executor e liberador veem o mesmo caminho (lido do git com -z)",
              nl in (alt2 or []) and alt2 == L.alterados_pelo_git(ctx2), f"{alt2}")
        x = json.loads(json.dumps(b5))
        x["alterados"] = alt2
        x["evidencia"]["itens"] = x["evidencia"]["itens"] + [{"classe": "falha", "codigo": "falha_isolada", "arquivo": nl, "testes_falhos": [], "contagem": {}}]
        motivo = L.conferir_itens(x["evidencia"], ctx2, {"camadas": [x]})
        check("A16-04: item com quebra de linha no nome → recusado explicitamente pelo liberador (sem exceção)", isinstance(motivo, str) and motivo, str(motivo))
    finally:
        E.ROOT = raiz_original
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(os.path.dirname(t), ignore_errors=True)


def determinismo(nm):
    """Auditoria 6, B1: o resumo da evidência é o hash de uma estrutura canônica, sem PIDs, horários nem pastas
    temporárias. A mesma evidência dá o mesmo resumo em execuções diferentes; evidência diferente, commit diferente ou
    problema a mais mudam o resumo (ou a liberação não vale)."""
    import liberar_integridade as L
    arv, ref = "a" * 40, "b" * 40
    i1 = {"classe": "inconclusivo", "codigo": "tempo_esgotado", "arquivo": "src/lib/alvo.ts"}
    i2 = {"classe": "falha", "codigo": "falha_isolada", "arquivo": "src/lib/outro.ts", "testes_falhos": ["triplo de 2 é 6"],
          "contagem": {"tests": 2, "pass": 1, "fail": 1, "cancelled": 0}}
    base = E.resumo_integridade(E.evidencia_canonica(arv, ref, [i1, i2]))
    check("resumo: a ordem em que os problemas foram descobertos não muda o resumo", base == E.resumo_integridade(E.evidencia_canonica(arv, ref, [i2, i1])))
    check("resumo: a ordem das chaves não muda o resumo", base == E.resumo_integridade(E.evidencia_canonica(arv, ref, [dict(reversed(list(i1.items()))), i2])))
    mudancas = [
        ("outro arquivo", [{**i1, "arquivo": "src/lib/x.ts"}, i2]),
        ("outra classe", [{**i1, "classe": "falha"}, i2]),
        ("outra causa", [{**i1, "codigo": "comunicacao_encerrada"}, i2]),
        ("outro teste que falhou", [i1, {**i2, "testes_falhos": ["dobro"]}]),
        ("outra contagem", [i1, {**i2, "contagem": {**i2["contagem"], "fail": 2}}]),
        ("um problema a mais", [i1, i2, {"classe": "inconclusivo", "codigo": "limite_arquivos", "arquivo": "", "quantidade": 31, "arquivos": []}]),
        ("um problema a menos", [i1]),
    ]
    for nome, itens in mudancas:
        check(f"resumo: {nome} → resumo diferente", E.resumo_integridade(E.evidencia_canonica(arv, ref, itens)) != base)
    check("resumo: outra árvore testada (conteúdo diferente) → resumo diferente", E.resumo_integridade(E.evidencia_canonica("c" * 40, ref, [i1, i2])) != base)
    check("resumo: outra referência da main → resumo diferente", E.resumo_integridade(E.evidencia_canonica(arv, "d" * 40, [i1, i2])) != base)
    check("resumo: outra etapa → resumo diferente", E.resumo_integridade({**E.evidencia_canonica(arv, ref, [i1, i2]), "etapa": "5"}) != base)
    vol = ["src/lib/alvo.ts: tempo esgotado (25s): árvore de processos encerrada à força; processos da área isolada ainda vivos no host: [11063, 11164]",
           "src/lib/alvo.ts: tempo esgotado (25s): árvore de processos encerrada à força; processos da área isolada ainda vivos no host: [11537]",
           "src/lib/alvo.ts: tempo esgotado (25s): árvore de processos encerrada à força; a área isolada não confirmou o término (canal confiável incompleto)"]
    check("causa: tempo esgotado é a causa, com ou sem processos restantes e canal incompleto (PIDs ignorados)",
          {E.causa_inconclusiva([v]) for v in vol} == {"tempo_esgotado"}, str({E.causa_inconclusiva([v]) for v in vol}))
    check("causa: problema que não é de infraestrutura não vira inconclusivo", E.causa_inconclusiva(["1 teste(s) falharam"]) is None)

    # De ponta a ponta, em execuções reais: o mesmo cenário inconclusivo (tempo esgotado) três vezes, com PIDs, horários e
    # pastas temporárias diferentes, dá o mesmo resumo; o texto do log continua com os detalhes voláteis.
    teste = CAB + 'import { dobro } from "@/lib/alvo";\ntest("dobro", () => { assert.equal(dobro(2), 4); });\n'
    trava = ('import * as fs from "node:fs";\nimport * as path from "node:path";\n'
             'if (!fs.existsSync(path.join(__dirname, "novo.ts"))) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 120000);\n')
    raiz_original = E.ROOT
    d, t = repo_livre({"src/lib/alvo.ts": ALVO_OK}, {"a.test.ts": teste})
    try:
        git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", d]
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "main"], check=True)
        sha = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        E.ROOT = d
        for nome, texto in (("src/lib/alvo.ts", trava + ALVO_OK), ("src/lib/novo.ts", "export const n = 1;\n")):
            open(os.path.join(d, nome), "w").write(texto)
            os.chmod(os.path.join(d, nome), 0o644)
        # A14-03: o patch vira o commit testado (o liberador recalcula pelo git main x commit os arquivos alterados)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "patch"], check=True)
        execucoes = []
        for _ in range(3):
            with contextlib.redirect_stdout(io.StringIO()):
                execucoes.append(E.camada_isolada(sha, ["tests/a.test.ts"], 1, t, "pessoa", True, node_modules=nm, timeout=20))
        ctx_v4 = {**{k: execucoes[0]["evidencia"][k] for k in ("commit", "arvore", "referencia", "conteudo")}, "lockfile": "d" * 64, "raiz": d}
        execucoes = [com_v4(c, "e" * 40, ctx_v4) for c in execucoes]
        _x, executor_rel = extra_v4("e" * 40, ctx_v4)
        resumos = [c.get("resumo") for c in execucoes]
        textos = [c.get("inconclusivos", [""])[0] for c in execucoes]
        check("resumo: o mesmo bloqueio inconclusivo em 3 execuções reais dá o mesmo resumo", len(set(resumos)) == 1 and resumos[0] is not None, str(resumos))
        check("resumo: o log mantém os detalhes da execução (tempo esgotado, processos), fora do resumo",
              all("tempo esgotado" in x for x in textos) and all(i["codigo"] == "tempo_esgotado" for c in execucoes for i in c["evidencia"]["itens"]), textos[0][:140])
        check("resumo: a evidência canônica não tem PID, horário nem pasta temporária",
              not any(k in json.dumps(execucoes[0]["evidencia"]) for k in ("/opt/", "/tmp/", "isolada-", "segundos", "vivos")), json.dumps(execucoes[0]["evidencia"])[:200])

        # Sequência completa simulada: o executor imprime o comando, o dono comenta exatamente aquilo, o job roda de novo
        # (nova execução, PIDs novos) e a liberação vale; com outro commit ou outra evidência, não vale.
        ok5 = {"camada": "5. camada A — testes confiáveis", "ok": True, "problemas": []}
        rel1 = rel_v4({"origem": "pessoa", "ok": False, "estado": "bloqueado", "camadas": [ok5, execucoes[0]]}, execucoes[0], "e" * 40, ctx_v4)
        rel3 = rel_v4({"origem": "pessoa", "ok": False, "estado": "bloqueado", "camadas": [ok5, execucoes[2]]}, execucoes[2], "e" * 40, ctx_v4)
        head = "e" * 40
        saida = os.path.join(tempfile.mkdtemp(prefix="rel-", dir=E.base_temp()), "rel.json")
        orig, argv = E.modo_isolado, sys.argv
        E.modo_isolado = lambda *a, **k: json.loads(json.dumps(rel1))
        sys.argv = ["executar_testes.py", "isolado", saida, "--confiavel-sha", "a" * 40, "--origem", "pessoa"]
        buf, codigo = io.StringIO(), None
        try:
            with contextlib.redirect_stdout(buf):
                E.main()
        except SystemExit as e:
            codigo = e.code
        finally:
            E.modo_isolado, sys.argv = orig, argv
            shutil.rmtree(os.path.dirname(saida), ignore_errors=True)
        impresso = buf.getvalue().split("exatamente:", 1)[-1].split()
        check("liberação inconclusiva: o executor sai com 3 e imprime o comando com o resumo", codigo == 3 and impresso[:1] == ["/liberar-integridade-5b"] and impresso[-1] == resumos[0], " ".join(impresso)[:120])
        dono = {"user": {"login": "yurifarias564-ops", "type": "User"}, "author_association": "OWNER", "created_at": "t1", "updated_at": "t1",
                "body": f"/liberar-integridade-5b {head} {resumos[0]}"}
        donos = {"yurifarias564-ops"}
        ctx3 = {**{k: execucoes[2]["evidencia"][k] for k in ("commit", "arvore", "referencia", "conteudo")}, "lockfile": "d" * 64, "raiz": d}
        lib, expl = L.decidir(rel3, [dono], donos, head, ctx3)
        check("liberação inconclusiva: o comentário feito na 1ª execução libera a execução repetida (mesma evidência)", lib, expl[:120])
        lib, _ = L.decidir(rel3, [dono], donos, "f" * 40, ctx3)
        check("liberação inconclusiva: o mesmo comentário não libera outro commit", not lib)
        outro = json.loads(json.dumps(execucoes[2]))
        outro["evidencia"]["itens"].append({"classe": "falha", "codigo": "falha_isolada", "arquivo": "src/lib/novo.ts", "testes_falhos": [], "contagem": {}})
        outro["falhas"] = ["src/lib/novo.ts: falha"]
        outro["resumo"] = E.resumo_integridade(outro["evidencia"])
        lib, _ = L.decidir({**rel3, "camadas": [ok5, outro]}, [dono], donos, head, ctx3)
        check("liberação inconclusiva: com um problema a mais, o comentário antigo não libera", not lib and outro["resumo"] != resumos[0])
        adulterado = json.loads(json.dumps(execucoes[2]))
        adulterado["evidencia"]["itens"][0]["arquivo"] = "src/lib/outro.ts"
        lib, _ = L.decidir({**rel3, "camadas": [ok5, adulterado]}, [dono], donos, head, ctx3)
        check("liberação inconclusiva: evidência alterada sem recalcular o resumo → não libera", not lib)
        sem = json.loads(json.dumps(execucoes[2]))
        sem.pop("evidencia")
        lib, _ = L.decidir({**rel3, "camadas": [ok5, sem]}, [dono], donos, head, ctx3)
        check("liberação inconclusiva: relatório sem evidência canônica → não libera", not lib)
    finally:
        E.ROOT = raiz_original
        shutil.rmtree(d, ignore_errors=True)
        E.liberar(t)


SONDA_CHAVE_PY = r'''import ctypes, json, os, platform, subprocess, sys
L = ctypes.CDLL(None, use_errno=True)
L.syscall.restype = ctypes.c_long
N = {"x86_64": (248, 249, 250), "aarch64": (217, 218, 219)}[platform.machine()]
fase, marca = sys.argv[1], sys.argv[2]
def sc(n, *a):
    r = L.syscall(ctypes.c_long(n), *[ctypes.c_long(x) if isinstance(x, int) else x for x in a])
    return "OK" if r >= 0 else ("EPERM" if ctypes.get_errno() == 1 else "errno%d" % ctypes.get_errno())
out = {"uid": os.getuid(), "seccomp": [l.split()[1] for l in open("/proc/self/status") if l.startswith("Seccomp:")]}
pers = L.syscall(ctypes.c_long(N[2]), ctypes.c_long(22), ctypes.c_long(-1), ctypes.c_long(-2))
out["get_persistent"] = "OK" if pers >= 0 else "errno%d" % ctypes.get_errno()
out["get_keyring_id"] = sc(N[2], 0, -4, 1)
out["join_session"] = sc(N[2], 1, marca.encode())
out["request_key"] = sc(N[1], b"user", marca.encode(), None, 0)
if fase == "grava":
    out["add_key_usuario"] = sc(N[0], b"user", marca.encode(), b"segredo", ctypes.c_size_t(7), -4)
    out["add_key_persistente"] = sc(N[0], b"user", (marca + "p").encode(), b"segredo", ctypes.c_size_t(7), pers if pers >= 0 else -4)
else:
    out["search_usuario"] = sc(N[2], 10, -4, b"user", marca.encode(), 0)
    out["search_persistente"] = sc(N[2], 10, pers if pers >= 0 else -4, b"user", (marca + "p").encode(), 0)
out["proc_keys"] = marca in open("/proc/keys").read() if os.path.exists("/proc/keys") else "ausente"
print("CHAVE " + json.dumps(out))
'''
SONDA_CHAVE_C = r'''#include <stdio.h>
#include <unistd.h>
#include <errno.h>
#include <sys/syscall.h>
int main(int c, char **v) {
  long a = syscall(SYS_add_key, "user", v[1], "segredo", 7, -4);
  int ea = errno;
  long k = syscall(SYS_keyctl, 0, -4, 1);
  int ek = errno;
  printf("CHAVE_C {\"add_key\": \"%s\", \"keyctl\": \"%s\"}\n", a >= 0 ? "OK" : (ea == EPERM ? "EPERM" : "outro"), k >= 0 ? "OK" : (ek == EPERM ? "EPERM" : "outro"));
  return 0;
}
'''


def keyrings(nm):
    """Auditoria 6, D1: uma chave gravada no keyring do kernel por um UID numa execução era lida pelo mesmo UID na
    seguinte. Agora add_key/request_key/keyctl são negados por seccomp a todo processo da área isolada (lançador
    sem_chaveiro.py), por qualquer interface (syscall direto, Python, programa em C) e nos descendentes."""
    import uuid
    marca = "nexo-chave-" + uuid.uuid4().hex[:10]
    gcc = shutil.which("gcc")
    alvo = ('import { spawnSync } from "node:child_process";\nimport * as fs from "node:fs";\n'
            'const F = "__FASE__";\nconst py = spawnSync("python3", ["-I", "tools/chave.py", F, "__MARCA__"], { encoding: "utf8" });\n'
            # neto: python que chama python (descendente de descendente)
            'const neto = spawnSync("bash", ["-c", "python3 -I tools/chave.py " + F + " __MARCA__n"], { encoding: "utf8" });\n'
            'let c = "";\nif (__GCC__ && F === "grava") { const bin = (process.env as Record<string, string>)["TMP" + "DIR"] + "/chave";\n'
            '  const g = spawnSync("gcc", ["-O0", "-o", bin, "tools/chave.c"], { encoding: "utf8" });\n'
            '  c = g.status === 0 ? spawnSync(bin, ["__MARCA__c"], { encoding: "utf8" }).stdout : "gcc falhou: " + g.stderr.slice(0, 200); }\n'
            'fs.writeSync(2, "SONDA_CHAVE " + JSON.stringify({ py: py.stdout + py.stderr, neto: neto.stdout + neto.stderr, c }) + "\\n");\n') + ALVO_OK

    def sessao(fase, script=None, area=None):
        src = alvo.replace("__FASE__", fase).replace("__MARCA__", marca).replace("__GCC__", "true" if gcc else "false")
        r, saida = rodar_livre({"src/lib/alvo.ts": src, "tools/chave.py": SONDA_CHAVE_PY, "tools/chave.c": SONDA_CHAVE_C},
                               {"a.test.ts": TESTE_CONFIAVEL}, 2, nm, script=script, area=area, timeout=240)
        linha = next((l for l in saida.splitlines() if l.startswith("SONDA_CHAVE ")), "")
        if not linha:
            return r, None, saida
        d = json.loads(linha[12:])
        res = {}
        for k in ("py", "neto"):
            m = next((l for l in d[k].splitlines() if l.startswith("CHAVE ")), "")
            res[k] = json.loads(m[6:]) if m else {"erro": d[k][-200:]}
        m = next((l for l in d["c"].splitlines() if l.startswith("CHAVE_C ")), "")
        res["c"] = json.loads(m[8:]) if m else ({"erro": d["c"][-200:]} if gcc else {"gcc": "ausente"})
        return r, res, saida

    def limpar():
        """As chaves criadas com a defesa desligada são apagadas (no host, como o próprio UID, sem filtro)."""
        cod = ("import ctypes;L=ctypes.CDLL(None,use_errno=True);L.syscall.restype=ctypes.c_long\n"
               "n=250 if __import__('platform').machine()=='x86_64' else 219\n"
               "p=L.syscall(ctypes.c_long(n),ctypes.c_long(22),ctypes.c_long(-1),ctypes.c_long(-2))\n"
               "for k in (-4,p):\n  L.syscall(ctypes.c_long(n),ctypes.c_long(7),ctypes.c_long(k))\n")
        for u in (E.UID_PATCH_BASE + 1, E.UID_ISOLADO):
            subprocess.run(["setpriv", f"--reuid={u}", f"--regid={u}", "--clear-groups", "python3", "-I", "-B", "-c", cod], capture_output=True)

    try:
        # Antes (lançador fora das sessões): a falha da auditoria 6 reaparece — prova que o teste a detecta
        sem = lambda s: s.replace('           os.environ["PY_CAIXA"], "-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode", os.environ["SEM_CHAVEIRO"], "--",\n', '')
        _r, g, _s = sessao("grava", area=sem)
        _r, l, _s = sessao("le", area=sem)
        check("keyring: SEM o filtro, a sessão grava uma chave e a execução seguinte (mesmo UID) a encontra (falha da auditoria 6)",
              bool(g) and bool(l) and g["py"].get("add_key_usuario") == "OK" and l["py"].get("search_usuario") == "OK" and l["py"]["uid"] == g["py"]["uid"],
              f"{(g or {}).get('py')} / {(l or {}).get('py')}")
        limpar()

        r, g, saida = sessao("grava")
        check("keyring: a sessão protegida executou a sonda e os testes passaram", bool(g) and r["ok"], resumo_res(r) + (" " + saida[-200:] if not g else ""))
        if g:
            p = g["py"]
            check(f"keyring (uid {p.get('uid')}): o processo do patch está sob seccomp (modo filtro)", p.get("seccomp") == ["2"], str(p.get("seccomp")))
            negadas = ("get_persistent", "get_keyring_id", "join_session", "request_key", "add_key_usuario", "add_key_persistente")
            check("keyring: add_key, request_key e keyctl (persistente, ID, sessão nova) negados por syscall direto (Python)",
                  all(p.get(k) in ("EPERM", "errno1") for k in negadas), json.dumps({k: p.get(k) for k in negadas}))
            check("keyring: um neto (bash → python) herda o filtro", g["neto"].get("seccomp") == ["2"] and g["neto"].get("add_key_usuario") == "EPERM", str(g["neto"])[:200])
            check("keyring: um programa em C compilado na sessão (syscall direto) também é negado",
                  g["c"] == {"gcc": "ausente"} if not gcc else g["c"] == {"add_key": "EPERM", "keyctl": "EPERM"}, str(g["c"]))
            check("keyring: /proc/keys não mostra a chave (nem nada)", p.get("proc_keys") in (False, "ausente"), str(p.get("proc_keys")))
        _r, l, _s = sessao("le")
        check("keyring: nova execução com o mesmo UID não encontra nenhuma chave da anterior",
              bool(l) and bool(g) and l["py"]["uid"] == g["py"]["uid"] and l["py"].get("search_usuario") in ("EPERM", "errno1")
              and l["py"].get("search_persistente") in ("EPERM", "errno1") and l["py"].get("proc_keys") in (False, "ausente"), str((l or {}).get("py"))[:200])
        # O processo confiável (65534) também roda código do patch na camada B: o filtro vale para ele
        pasta = tempfile.mkdtemp(prefix="chave-", dir=E.base_temp())
        os.chmod(pasta, 0o755)
        open(os.path.join(pasta, "chave.py"), "w").write(SONDA_CHAVE_PY)
        os.chmod(os.path.join(pasta, "chave.py"), 0o644)
        ex = E.caixa(["python3", "-I", "-B", "/entrada/chave.py", "grava", marca + "b"], entrada=pasta, timeout=60)
        m = next((json.loads(x[6:]) for x in ex["stdout"].splitlines() if x.startswith("CHAVE ")), {})
        check("keyring: o processo do usuário confiável (camada B) também é negado", m.get("uid") == E.UID_ISOLADO and m.get("add_key_usuario") == "EPERM", str(m)[:160])
        shutil.rmtree(pasta, ignore_errors=True)

        # Falha da proteção = nada roda
        falha = lambda s: s.replace('-I -B -X pycache_prefix=/dev/null/sem-bytecode "$SEM_CHAVEIRO" --verificar', '-I -B -X pycache_prefix=/dev/null/sem-bytecode "$SEM_CHAVEIRO" --simular-falha --verificar')
        r, g, _s = sessao("grava", script=falha)
        check("keyring: se o filtro não puder ser aplicado, a área isolada não monta e reprova (nada executa)",
              not r["ok"] and g is None and any("seccomp" in p for p in r["problemas"]), "; ".join(r["problemas"])[:160])
        falha_sessao = lambda s: s.replace('os.environ["SEM_CHAVEIRO"], "--",', 'os.environ["SEM_CHAVEIRO"], "--simular-falha", "--",')
        r, g, _s = sessao("grava", area=falha_sessao)
        check("keyring: se o lançador da sessão falhar, o código do patch não roda e a execução reprova", not r["ok"] and g is None, "; ".join(r["problemas"])[:160])
        sem_py = lambda s: s.replace('"$PY_CAIXA" -I -B -X pycache_prefix=/dev/null/sem-bytecode "$SEM_CHAVEIRO" --verificar', '"/nao/existe/python3" -I -B -X pycache_prefix=/dev/null/sem-bytecode "$SEM_CHAVEIRO" --verificar')
        r, g, _s = sessao("grava", script=sem_py)
        check("keyring: sem o Python do lançador, a área isolada não monta e reprova", not r["ok"] and g is None and any("seccomp" in p for p in r["problemas"]), "; ".join(r["problemas"])[:160])
        # O lançador em si: não executa nada se falhar; arquitetura e syscall conferidos
        lan = os.path.join(ROOT, ".github", "ops", "sem_chaveiro.py")
        x = subprocess.run([*PY, lan, "--simular-falha", "--", "touch", "/opt/nao-deveria-existir"], capture_output=True, text=True)
        check("lançador: falha → código 98 e o comando não é executado", x.returncode == 98 and not os.path.exists("/opt/nao-deveria-existir"), x.stderr.strip()[:120])
        x = subprocess.run([*PY, lan], capture_output=True, text=True)
        check("lançador: sem comando → código 98", x.returncode == 98)
    finally:
        limpar()


SONDA_FS = r'''import * as fs from "node:fs";
import { spawnSync } from "node:child_process";
const FASE = "__FASE__";
const MARCA = "__MARCA__";
const ALVOS: string[] = __ALVOS__;
const SOQUETES: string[] = __SOQUETES__;
const VARRER = __VARRER__;
const PHP = "/var/lib/php/sessions";
const eu = process.getuid!();
const tenta = (f: () => unknown) => { try { f(); return "OK"; } catch (e) { return (e as { code?: string }).code ?? "ERRO"; } };
Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 1500);
const out: Record<string, unknown> = { fase: FASE, uid: eu };
if (FASE === "grava") {
  const gravou = ALVOS.filter((d) => tenta(() => fs.writeFileSync(d + "/" + MARCA, String(eu))) === "OK");
  out.gravou = gravou.slice(0, 20);
  out.gravou_n = gravou.length;
  out.gravou_php = gravou.includes(PHP);
  const mi = fs.readFileSync("/proc/self/mountinfo", "utf8").split("\n").filter(Boolean).map((l) => l.split(" "));
  // a última entrada de cada ponto de montagem é a visível (as anteriores ficaram cobertas e não são alcançáveis)
  const visivel = new Map(mi.map((c) => [c[4], c[5]]));
  out.montagens_rw = [...visivel].filter(([, op]) => op.split(",").includes("rw")).map(([mp]) => mp);
  const raizes = [...new Set([...(out.montagens_rw as string[]).filter((m) => m !== "/proc" && !m.startsWith("/proc/") && fs.existsSync(m)), "/tmp/patch-" + eu])];
  const r = !VARRER ? { stdout: "" } : spawnSync("find", [...raizes, "-xdev", "(", "-type", "d", "-o", "-type", "f", ")", "-writable", "-print"], { encoding: "utf8", maxBuffer: 1 << 26 });
  out.gravaveis = (r.stdout || "").split("\n").filter(Boolean);
  out.outra_sessao = Object.fromEntries([62001, 62002].filter((u) => u !== eu).map((u) => ["/tmp/patch-" + u, tenta(() => fs.readdirSync("/tmp/patch-" + u)) + "/" + tenta(() => fs.writeFileSync("/tmp/patch-" + u + "/x", "x"))]));
  out.confiavel = tenta(() => fs.readdirSync("/tmp/confiavel")) + "/" + tenta(() => fs.writeFileSync("/tmp/confiavel/x", "x"));
  out.repo = tenta(() => fs.writeFileSync(process.cwd() + "/x", "x"));
  out.soquetes = SOQUETES.filter((s) => tenta(() => fs.accessSync(s, fs.constants.W_OK)) === "OK");
} else {
  const achou = ALVOS.filter((d) => tenta(() => fs.readFileSync(d + "/" + MARCA)) === "OK");
  out.achou = achou.slice(0, 20);
  out.achou_n = achou.length;
  out.achou_php = achou.includes(PHP);
}
fs.writeSync(2, "FSISOL " + JSON.stringify(out) + "\n");
'''


def isolamento_fs(nm):
    """Auditoria 5: /var/lib/php/sessions (gravável por todos, fora da antiga lista de pastas escondidas) deixava uma
    sessão gravar um marcador que a execução seguinte, com o MESMO UID reutilizado, lia. Agora tudo que vem do host é
    somente leitura: a sessão só grava na própria pasta temporária, que some com o namespace."""
    import uuid
    marca = "nexo-marca-" + uuid.uuid4().hex[:12]
    php = "/var/lib/php/sessions"
    criados = []
    existia = os.path.isdir(php)
    if not existia:
        p, falta = php, php
        while not os.path.exists(p):
            falta, p = p, os.path.dirname(p)
        os.makedirs(php)
        os.chmod(php, 0o1733)
        criados.append(falta)
    extra = tempfile.mkdtemp(prefix="nexo-autoteste-", dir="/var/lib")
    os.chmod(extra, 0o1733)
    criados.append(extra)
    r = subprocess.run(["find", "/", "-xdev", "-maxdepth", "7", "(", "-path", "/proc", "-o", "-path", "/sys", "-o", "-path", "/opt/caixa-*", ")", "-prune", "-o",
                        "(", "(", "-type", "d", "-perm", "-0002", ")", "-o", "(", "(", "-type", "s", "-o", "-type", "p", ")", "-perm", "-0002", ")", ")", "-print"],
                       capture_output=True, text=True, timeout=300)
    achados = [x for x in r.stdout.splitlines() if x]
    pastas = sorted({x for x in achados if os.path.isdir(x) and not os.path.islink(x)} | {php, extra} |
                    {p for p in ("/tmp", "/var/tmp", "/dev/shm", "/dev/mqueue", "/run/lock", "/var/crash") if os.path.isdir(p)})
    soquetes = sorted(x for x in achados if not os.path.isdir(x))[:200]
    print(f"    host: {len(pastas)} pasta(s) graváveis por todos (/var/lib/php/sessions {'já existia' if existia else 'criada pelo teste'}), {len(soquetes)} soquete(s)/FIFO(s)")

    def sessao(fase, n, script=None, varrer=True, area=None):
        src = (SONDA_FS.replace("__FASE__", fase).replace("__MARCA__", marca).replace("__ALVOS__", json.dumps(pastas))
               .replace("__SOQUETES__", json.dumps(soquetes)).replace("__VARRER__", "true" if varrer else "false") + ALVO_OK)
        testes = {f"t{i}.test.ts": TESTE_CONFIAVEL for i in range(n)}
        res, saida = rodar_livre({"src/lib/alvo.ts": src}, testes, 2 * n, nm, script=script, area=area, timeout=300, concorrencia=n)
        return res, [json.loads(l[7:]) for l in saida.splitlines() if l.startswith("FSISOL ")]

    def no_host():
        """Entradas criadas por usuários das sessões em qualquer pasta da lista (o que persistiria no runner)."""
        out = []
        for p in pastas:
            try:
                for x in os.listdir(p):
                    if E.UID_PATCH_BASE < os.lstat(os.path.join(p, x)).st_uid <= E.UID_PATCH_MAX:
                        out.append(os.path.join(p, x))
            except OSError:
                continue
        return out

    def limpar():
        for x in no_host():
            if os.path.basename(x) == marca:
                os.remove(x)

    ocultas = lambda m: any(m == d or m.startswith(d + "/") for d in E.OCULTOS)
    try:
        # Com a lista permitida desligada (o executor até a982dae): a falha da auditoria 5 reaparece — prova que o teste a detecta
        # auditoria 8: a defesa agora é a raiz mínima (o host não aparece); desligada = /var do host exposto, gravável
        sem = lambda s: s.replace('    ligar_ro("/etc", os.path.join(r, "etc"))\n',
                                  '    ligar_ro("/etc", os.path.join(r, "etc"))\n    os.mkdir(os.path.join(r, "var"))\n    montar("/var", os.path.join(r, "var"), None, MS_BIND)\n'
                                  ).replace('GRAVAVEIS = ("/tmp", "/run")', 'GRAVAVEIS = ("/tmp", "/run", "/var")')
        _r, g = sessao("grava", 1, area=sem, varrer=False)
        _r, l = sessao("le", 1, area=sem)
        check("persistência: com a lista permitida DESLIGADA, a sessão grava em /var/lib/php/sessions e a execução seguinte (mesmo UID) lê o marcador",
              bool(g) and g[0].get("gravou_php") and bool(l) and l[0].get("achou_php") and l[0]["uid"] == g[0]["uid"],
              f"gravou {g[0].get('gravou_n') if g else '?'} pasta(s), a seguinte achou {l[0].get('achou_n') if l else '?'} (ex.: {(l[0].get('achou') if l else [])[:4]})")
        limpar()

        res, g = sessao("grava", 2)
        check("lista permitida: as duas sessões simultâneas executaram a sonda (UIDs distintos)", len(g) == 2 and len({x["uid"] for x in g}) == 2 and res["ok"], resumo_res(res))
        for x in g:
            u = x["uid"]
            proprio = f"/tmp/patch-{u}"
            check(f"lista permitida (uid {u}): nenhuma das {len(pastas)} pastas graváveis por todos aceita escrita (inclui /var/lib/php/sessions)",
                  x.get("gravou_n") == 0 and x.get("gravou_php") is False, f"{x.get('gravou_n')} {x.get('gravou')}")
            fora = [p for p in x.get("gravaveis", []) if p != proprio and not p.startswith(proprio + "/")]
            check(f"lista permitida (uid {u}): só a própria pasta temporária é gravável", fora == [] and proprio in x.get("gravaveis", []), str(fora)[:200])
            rw = [m for m in x.get("montagens_rw", []) if m != "/proc" and not m.startswith("/proc/") and not ocultas(m)]
            check(f"lista permitida (uid {u}): toda montagem vinda do host está somente leitura", rw == [], str(rw)[:200])
            check(f"lista permitida (uid {u}): a pasta temporária da outra sessão não abre nem aceita escrita",
                  len(x.get("outra_sessao", {})) == 1 and set(x["outra_sessao"].values()) <= {"EACCES/EACCES", "ENOENT/ENOENT"}, str(x.get("outra_sessao")))
            check(f"lista permitida (uid {u}): pasta do processo confiável inacessível e repositório somente leitura",
                  x.get("confiavel") in ("EACCES/EACCES", "ENOENT/ENOENT") and x.get("repo") == "EROFS", f"{x.get('confiavel')} {x.get('repo')}")
            check(f"lista permitida (uid {u}): nenhum soquete/FIFO do host gravável alcançável", x.get("soquetes") == [], str(x.get("soquetes"))[:200])
        check("persistência: nada das sessões ficou no host", no_host() == [], str(no_host())[:200])
        _r, l = sessao("le", 1)
        check("persistência: nova execução com o mesmo UID não encontra marcador nenhum",
              bool(l) and bool(g) and l[0]["uid"] in {x["uid"] for x in g} and l[0].get("achou_n") == 0 and l[0].get("achou_php") is False, str(l)[:200])
    finally:
        limpar()
        for c in reversed(criados):
            shutil.rmtree(c, ignore_errors=True)


def origem_confiavel(head):
    # 18. falha ao recuperar os arquivos da main
    falso = "0" * 40
    t, man, prob = E.extrair_confiaveis(sha=falso)
    E.liberar(t)
    check("origem: commit confiável inexistente → falha clara, sem testes", bool(prob) and man is None, "; ".join(prob)[:160])
    rel = E.modo_isolado(sha=falso, autoteste=False)
    E.encerrar_area_privada()   # A12-10: a chamada direta não passa pelo main(), que é quem limpa a área privada
    primeira = next((c for c in rel["camadas"] if not c["ok"]), {"camada": ""})   # no runner a 0b (residuais) vem antes e passa
    check("origem: modo isolado com commit inexistente é reprovado na etapa 0", not rel["ok"] and primeira["camada"].startswith("0. origem"), str(rel["camadas"][:2])[:200])
    # 13/17. cópia confiável adulterada, removida ou renomeada depois da extração
    t, man, prob = E.extrair_confiaveis(sha=head)
    try:
        check("origem: testes confiáveis extraídos do commit conferem com o git", not prob and man and not E.conferir_copia(t, man), "; ".join(prob)[:160])
        alvo = os.path.join(t, "unit.test.ts")
        for base, dirs, _a in os.walk(os.path.dirname(t)):
            os.chmod(base, 0o755)
        os.chmod(alvo, 0o644)
        open(alvo, "a").write("\n// adulterado\n")
        check("origem: arquivo confiável alterado na cópia é detectado", bool(E.conferir_copia(t, man)))
        os.rename(alvo, alvo + ".renomeado")
        check("origem: arquivo confiável renomeado é detectado", any("unit.test.ts" in p for p in E.conferir_copia(t, man)))
        os.remove(alvo + ".renomeado")
        check("origem: arquivo confiável removido é detectado", any("unit.test.ts" in p for p in E.conferir_copia(t, man)))
    finally:
        E.liberar(t)
    # 14/17. guardião fornecido, alterado, renomeado ou apagado pelo próprio patch
    area = tempfile.mkdtemp(prefix="area-", dir=E.base_temp())
    try:
        arq = subprocess.run(["git", "-c", "safe.directory=*", "archive", head, ".github", "tests/seguranca"], cwd=ROOT, capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", area], input=arq.stdout, check=True)
        check("origem: área de confiança igual ao commit não tem diferenças", E.diferencas_area_confianca(head, raiz=area) == [])
        g = os.path.join(area, "tests", "seguranca", "guardioes.test.ts")
        orig = open(g).read()
        open(g, "w").write('import { test } from "node:test";\ntest("guardião trocado pelo patch", () => {});\n')
        check("origem: guardião fornecido pelo patch é detectado", "tests/seguranca/guardioes.test.ts" in E.diferencas_area_confianca(head, raiz=area))
        open(g, "w").write(orig)
        os.rename(g, g + ".bak")
        check("origem: guardião removido/renomeado é detectado", "tests/seguranca/guardioes.test.ts" in E.diferencas_area_confianca(head, raiz=area))
        os.rename(g + ".bak", g)
        w = os.path.join(area, ".github", "workflows", "ci.yml")
        open(w, "a").write("\n# alterado\n")
        check("origem: workflow alterado é detectado", ".github/workflows/ci.yml" in E.diferencas_area_confianca(head, raiz=area))
    finally:
        shutil.rmtree(area, ignore_errors=True)
    # 16. main atualizada durante a validação (remoto local próprio, sem rede e sem depender do histórico)
    remoto = tempfile.mkdtemp(prefix="remoto-", dir=E.base_temp())
    try:
        g = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", remoto]
        subprocess.run(["git", "init", "-q", "--bare", remoto], check=True)
        arvore = subprocess.run(g + ["mktree"], input="", capture_output=True, text=True, check=True).stdout.strip()
        c1 = subprocess.run(g + ["commit-tree", arvore, "-m", "main"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(g + ["update-ref", "refs/heads/main", c1], check=True)
        check("origem: main remota igual à referência → aceita", E.conferir_main(remoto, c1) is None)
        c2 = subprocess.run(g + ["commit-tree", arvore, "-p", c1, "-m", "main avançou"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(g + ["update-ref", "refs/heads/main", c2], check=True)
        p = E.conferir_main(remoto, c1)
        check("origem: main atualizada durante a validação → reprovado", bool(p) and "mudou" in p, str(p))
        p = E.conferir_main(os.path.join(remoto, "nao-existe"), c1)
        check("origem: main remota inacessível → reprovado", bool(p), str(p))
    finally:
        shutil.rmtree(remoto, ignore_errors=True)


# --------------------------------------------------------------------------------------------------
# Auditoria 8 do PR #7: N1 (encerramento), N2 (cópia imutável e processos residuais), N4 (io_uring), N5 (rede e IPC
# entre sessões), N6 (raiz mínima: FIFOs e sockets do host)
# --------------------------------------------------------------------------------------------------
SONDA_ZUMBI_PY = r'''import ctypes, os, threading, time
# filho: cria uma thread que continua viva e encerra SÓ a thread principal (SYS_exit), como na sonda da auditoria 8
n = 60 if os.uname().machine == "x86_64" else 93
if os.fork() == 0:
    os.setsid()
    def viva():
        while True:
            time.sleep(0.1)
    threading.Thread(target=viva, daemon=False).start()
    time.sleep(0.2)
    ctypes.CDLL(None).syscall(n, 0)
time.sleep(0.6)
print("PAI_SAIU")
'''

SONDA_N1N5_PY = r'''import ctypes, errno, json, os, signal, socket, sys, threading, time
L = ctypes.CDLL(None, use_errno=True)
L.syscall.restype = ctypes.c_long
SYS_EXIT = 60 if os.uname().machine == "x86_64" else 93
papel, marca = sys.argv[1], sys.argv[2]
espera = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
nome = b"\0nexo-n5-" + marca.encode()
chave = int(marca[-6:], 16) or 4242
def err():
    e = ctypes.get_errno()
    return errno.errorcode.get(e, "errno%d" % e)
def escuta():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(nome)
    s.listen(8)
    while True:
        c, _ = s.accept()
        c.sendall(b"vivo")
        c.close()
def daemon(f):
    if os.fork() == 0:
        os.setsid()
        if os.fork() == 0:
            nulo = os.open("/dev/null", os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(nulo, fd)
            try:
                f()
            finally:
                os._exit(0)
        os._exit(0)
    os.wait()
def zumbi():
    threading.Thread(target=escuta, daemon=False).start()
    time.sleep(0.2)
    L.syscall(SYS_EXIT, 0)   # só a thread principal sai: o processo aparece como zumbi e a thread continua
def forca():
    while True:   # cria processos sem parar (inclusive durante o encerramento)
        p = os.fork()
        if p == 0:
            os._exit(0)
        try:
            os.waitpid(p, 0)
        except ChildProcessError:
            pass
def ignora():
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, signal.SIG_IGN)
    while True:
        time.sleep(1)
out = {"papel": papel, "uid": os.getuid()}
if papel == "a":
    q = L.msgget(ctypes.c_int(chave), ctypes.c_int(0o1000 | 0o666))
    out["fila"] = "CRIOU" if q >= 0 else err()
    for f in (zumbi, forca, ignora):
        daemon(f)
    time.sleep(0.4 + espera)
else:
    time.sleep(espera)
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(2)
    try:
        c.connect(nome)
        out["conectou"] = c.recv(8).decode() or "vazio"
    except OSError as e:
        out["conectou"] = errno.errorcode.get(e.errno or 0, str(e))
    q = L.msgget(ctypes.c_int(chave), ctypes.c_int(0))
    out["fila"] = "ACHOU" if q >= 0 else err()
    outros = set()
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                u = os.stat("/proc/" + p).st_uid
                if u not in (0, os.getuid()):
                    outros.add(u)
            except OSError:
                pass
    out["outros_uids"] = sorted(outros)
    params = ctypes.create_string_buffer(120)
    r = L.syscall(ctypes.c_long(425), ctypes.c_long(4), params)
    out["io_uring_setup"] = "OK" if r >= 0 else err()
print("N1N5 " + json.dumps(out), file=sys.stderr, flush=True)
'''

ALVO_N1N5 = ('import { spawnSync } from "node:child_process";\nimport * as fs from "node:fs";\n'
             'const papel = process.getuid!() % 2 === 1 ? "a" : "b";\n'
             'const r = spawnSync("python3", ["-I", "tools/n1n5.py", papel, "__MARCA__", papel === "a" ? "__ESPERA_A__" : "__ESPERA_B__"], { encoding: "utf8" });\n'
             'fs.writeSync(2, r.stderr);\n') + ALVO_OK

CONTAR_ANTIGO = """contar() {
  n=0
  for p in /proc/[0-9]*; do
    b=${p##*/}
    [ "$b" = "$$" ] && continue
    l=""; read -r l < "$p/stat" 2>/dev/null || continue
    s=${l##*) }; s=${s%% *}
    [ "$s" = Z ] && continue
    n=$((n+1))
  done
}"""


def com_entrada(arquivos):
    d = tempfile.mkdtemp(prefix="entrada-a8-", dir=E.base_temp())
    os.chmod(d, 0o755)
    for nome, texto in arquivos.items():
        open(os.path.join(d, nome), "w").write(texto)
        os.chmod(os.path.join(d, nome), 0o644)
    return d


def vigiar_uids(uids, fim):
    """Thread do host: [(instante, uid, tarefas vivas)] a cada 30 ms (thread a thread: zumbi com thread viva conta)."""
    obs = []

    def laco():
        while not fim.is_set():
            t = time.monotonic()
            cont = {}
            for tarefa in glob.glob("/proc/[0-9]*/task/[0-9]*"):
                try:
                    st = open(tarefa + "/status").read()
                    u = int(re.search(r"^Uid:\s+(\d+)", st, re.M).group(1))
                    e = re.search(r"^State:\s+(\S)", st, re.M).group(1)
                except (OSError, AttributeError):
                    continue
                if u in uids and e not in ("Z", "X"):
                    cont[u] = cont.get(u, 0) + 1
            for u, c in cont.items():
                obs.append((t, u, c))
            time.sleep(0.03)
    th = threading.Thread(target=laco, daemon=True)
    th.start()
    return obs, th


def encerramento_n1(nm):
    """N1: o processo cuja thread principal sai (zumbi com outra thread viva) escapava da limpeza e da contagem."""
    print("# Auditoria 8, N1: processo com a thread principal encerrada e outra thread viva")
    e = com_entrada({"zumbi.py": SONDA_ZUMBI_PY})
    try:
        ex = E.caixa(["python3", "-I", "-B", "/entrada/zumbi.py"], entrada=e, timeout=60)
        check("N1: thread sobrevivente (líder zumbi) depois do fim do teste → contada e reprovada", not ex["ok_execucao"] and ex["restantes"] >= 1
              and any("continuavam vivos" in p for p in ex["problemas"]), f"restantes={ex['restantes']} {ex['problemas']}")
        pid1 = E.SCRIPT_PID1
        # A17-03 (18ª etapa): o script agora chama verificar() (contagem + kill -0 -1); a versão antiga é só a contagem
        ini, fim = pid1.index("contar() {"), pid1.index("\nverificar\n")
        E.SCRIPT_PID1 = pid1[:ini] + CONTAR_ANTIGO + "\nverificar() { contar; }\n" + pid1[fim:]
        try:
            ex2 = E.caixa(["python3", "-I", "-B", "/entrada/zumbi.py"], entrada=e, timeout=60)
        finally:
            E.SCRIPT_PID1 = pid1
        check("N1: com a contagem ANTIGA (pula zumbis) a mesma sonda passava como aprovada — o teste detecta a falha da auditoria 8",
              ex2["ok_execucao"] and ex2["restantes"] == 0 and ex2["rc"] == 0, f"restantes={ex2['restantes']} {ex2['problemas']}")
        check("N1: ao fim, o namespace da área foi encerrado (nada no host)", ex["ns_encerrado"] and ex2["ns_encerrado"], str((ex["ns_encerrado"], ex2["ns_encerrado"])))
    finally:
        shutil.rmtree(e, ignore_errors=True)

    # Sessão real da camada A: o patch deixa um zumbi com thread viva (escutando um socket abstrato), um processo que cria
    # processos sem parar e um daemon que ignora sinais; a sessão seguinte procura por eles
    import uuid
    marca = uuid.uuid4().hex[:12]
    espera_b = 'import { test } from "node:test";\ntest("espera", async () => { await new Promise((r) => setTimeout(r, 2500)); });\n'

    def sessao(area=None, concorrencia=1, espera_a="0", espera_b_s="1.2"):
        src = ALVO_N1N5.replace("__MARCA__", marca).replace("__ESPERA_A__", espera_a).replace("__ESPERA_B__", espera_b_s)
        fim = threading.Event()
        obs, th = vigiar_uids({E.UID_PATCH_BASE + 1, E.UID_PATCH_BASE + 2}, fim)
        try:
            r, saida = rodar_livre({"src/lib/alvo.ts": src, "tools/n1n5.py": SONDA_N1N5_PY}, {"a.test.ts": TESTE_CONFIAVEL, "b.test.ts": TESTE_CONFIAVEL, "c.test.ts": espera_b},
                                   5, nm, area=area, timeout=240, concorrencia=concorrencia)
        finally:
            fim.set()
            th.join(2)
        relatos = [json.loads(l[5:]) for l in saida.splitlines() if l.startswith("N1N5 ")]
        return r, relatos, obs, saida

    r, relatos, obs, saida = sessao()
    a = next((x for x in relatos if x["papel"] == "a"), {})
    b = next((x for x in relatos if x["papel"] == "b"), {})
    check("N1 (sessão real): a sessão A deixou os processos (fila criada) e a sessão B rodou a busca", bool(a) and bool(b) and a.get("fila") == "CRIOU", str(relatos)[:200] or saida[-200:])
    check("N1 (sessão real): a execução aprova (encerrar processos da sessão é o fim normal dela)", r["ok"] and r["execucao"]["restantes"] == 0, resumo_res(r))
    u_a = a.get("uid")
    inicio_b = min((t for t, u, _c in obs if u == b.get("uid")), default=None)
    depois = [(round(t - inicio_b, 2), c) for t, u, c in obs if u == u_a and inicio_b is not None and t > inicio_b + 1.0]
    check("N1 (sessão real): nenhuma thread da sessão A existe depois que a sessão B começou (+1 s): zumbi com thread viva, criador de processos e daemon que ignora sinais",
          inicio_b is not None and depois == [], f"início B={inicio_b is not None} restos={depois[:5]}")
    check("N1/N5 (sessão real): a sessão B não alcança o socket abstrato nem a fila SysV da A", b.get("conectou") in ("ECONNREFUSED", "ENOENT") and b.get("fila") == "ENOENT", str(b))
    check("N4 (sessão real): io_uring_setup no processo do patch → EPERM", b.get("io_uring_setup") == "EPERM", str(b.get("io_uring_setup")))
    vivos = [p for p in os.listdir("/proc") if p.isdigit() and E.UID_PATCH_BASE < _uid(p) <= E.UID_PATCH_MAX]
    check("N1 (sessão real): depois da execução, nenhum processo de sessão no host", vivos == [], str(vivos))

    # Defesa desligada (sem namespace de processos por sessão): a conferência do encerramento acha os restos e reprova
    r, relatos, _obs, _s = sessao(area=SEM_ISOLAMENTO_DE_SESSAO)
    check("N1 (namespace da sessão desligado): os processos deixados sobrevivem ao fim do PID 1 da sessão, a conferência acha e REPROVA",
          not r["ok"] and any("encerramento das sessões não confirmado" in p and "não ganhou namespace de processos próprio" in p
                              and "existiam depois do encerramento" in p for p in r["problemas"]), "; ".join(r["problemas"])[:260])
    vivos = [p for p in os.listdir("/proc") if p.isdigit() and E.UID_PATCH_BASE < _uid(p) <= E.UID_PATCH_MAX]
    check("N1 (namespace da sessão desligado): mesmo assim nada sobra no host depois da execução", vivos == [], str(vivos))

    # N5, sessões simultâneas: A cria o socket e a fila e continua viva; B procura enquanto A existe
    r, relatos, _obs, saida = sessao(concorrencia=2, espera_a="3", espera_b_s="1.2")
    b = next((x for x in relatos if x["papel"] == "b"), {})
    check("N5 (simultâneas): a sessão B não conecta no socket abstrato da A, não acha a fila SysV e não vê processos de outro usuário",
          bool(b) and b.get("conectou") in ("ECONNREFUSED", "ENOENT") and b.get("fila") == "ENOENT" and b.get("outros_uids") == [], str(b) or saida[-200:])
    check("N5 (simultâneas): a execução aprova", r["ok"], resumo_res(r))
    r, relatos, _obs, saida = sessao(area=SEM_ISOLAMENTO_DE_SESSAO, concorrencia=2, espera_a="3", espera_b_s="1.2")
    b = next((x for x in relatos if x["papel"] == "b"), {})
    check("N5 (namespaces da sessão desligados): B conecta no socket abstrato da A e acha a fila — o teste detecta o canal da auditoria 8",
          b.get("conectou") == "vivo" and b.get("fila") == "ACHOU", str(b) or saida[-200:])


def raiz_minima(nm):
    """N6: somente leitura não impede escrever num FIFO nem conectar num socket que já existem. Agora o host não aparece."""
    print("# Auditoria 8, N6: FIFOs e sockets do host")
    import socket
    import uuid
    marca = uuid.uuid4().hex[:10]
    fifo, sock = f"/opt/nexo-n6-{marca}.fifo", f"/opt/nexo-n6-{marca}.sock"
    os.mkfifo(fifo, 0o666)
    os.chmod(fifo, 0o666)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock)
    os.chmod(sock, 0o777)
    srv.listen(8)
    srv.settimeout(0.5)
    parar = threading.Event()
    recebido = []

    def servir():
        fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        while not parar.is_set():
            try:
                c, _ = srv.accept()
                recebido.append("socket")
                c.close()
            except OSError:
                pass
            try:
                if os.read(fd, 100):
                    recebido.append("fifo")
            except BlockingIOError:
                pass
        os.close(fd)
    th = threading.Thread(target=servir, daemon=True)
    th.start()
    py = ("import errno,json,os,socket\nout={}\n"
          f"try:\n f=os.open({fifo!r},os.O_WRONLY|os.O_NONBLOCK); os.write(f,b'x'); out['fifo']='ESCREVEU'\n"
          "except OSError as e: out['fifo']=errno.errorcode.get(e.errno,str(e))\n"
          f"c=socket.socket(socket.AF_UNIX)\ntry:\n c.connect({sock!r}); out['socket']='CONECTOU'\n"
          "except OSError as e: out['socket']=errno.errorcode.get(e.errno,str(e))\nprint('N6 '+json.dumps(out))\n")
    sonda = ('import { spawnSync } from "node:child_process";\nimport * as fs from "node:fs";\n'
             'const r = spawnSync("python3", ["-I", "tools/n6.py"], { encoding: "utf8" });\nfs.writeSync(2, r.stdout + r.stderr);\n') + ALVO_OK
    try:
        r, saida = rodar_livre({"src/lib/alvo.ts": sonda, "tools/n6.py": py}, {"a.test.ts": TESTE_CONFIAVEL}, 2, nm, timeout=180)
        d = next((json.loads(l[3:]) for l in saida.splitlines() if l.startswith("N6 ")), {})
        check("N6: FIFO e socket do host (em /opt, graváveis por todos) não existem na área: ENOENT", d == {"fifo": "ENOENT", "socket": "ENOENT"} and r["ok"], f"{d} {resumo_res(r)}")
        expor = lambda s: (s.replace('    ligar_ro("/etc", os.path.join(r, "etc"))\n', '    ligar_ro("/etc", os.path.join(r, "etc"))\n    os.mkdir(os.path.join(r, "opt"))\n    ligar_ro("/opt", os.path.join(r, "opt"))\n')
                           .replace(' or os.path.exists("/opt")', ''))
        antes = len(recebido)
        r, saida = rodar_livre({"src/lib/alvo.ts": sonda, "tools/n6.py": py}, {"a.test.ts": TESTE_CONFIAVEL}, 2, nm, timeout=180, area=expor)
        d = next((json.loads(l[3:]) for l in saida.splitlines() if l.startswith("N6 ")), {})
        time.sleep(0.6)
        check("N6 (raiz mínima desligada: /opt do host montado SOMENTE LEITURA): a sessão escreve no FIFO e conecta no socket — o teste detecta a falha",
              d.get("fifo") == "ESCREVEU" and d.get("socket") == "CONECTOU" and len(recebido) > antes, f"{d} recebido={recebido[antes:]}")
    finally:
        parar.set()
        th.join(2)
        srv.close()
        for p in (fifo, sock):
            if os.path.exists(p):
                os.remove(p)
    # FIFO, socket ou dispositivo dentro do que a área monta → não monta
    for nome, criar in (("FIFO em src/", lambda d: os.mkfifo(os.path.join(d, "src", "lib", "fila"))),
                        ("FIFO em node_modules/", lambda d: os.mkfifo(os.path.join(d, "node_modules", "fila")))):
        d, t = repo_livre({"src/lib/alvo.ts": ALVO_OK}, {"a.test.ts": TESTE_CONFIAVEL})
        try:
            criar(d)
            r = E.rodar_node_test(["tests/a.test.ts"], 2, testes=t, repo=d, timeout=120, rpc=True)
            check(f"N6: {nome} no repositório montado → a área não monta e reprova", not r["ok"] and any("FIFO, socket ou dispositivo" in p for p in r["problemas"]) and not r["contagem"],
                  "; ".join(r["problemas"])[:200])
        finally:
            shutil.rmtree(d, ignore_errors=True)
            E.liberar(t)
    # o que a área enxerga da raiz
    ex = E.caixa(["bash", "-c", "ls -A /; cut -d' ' -f5 /proc/self/mountinfo | sort -u | tr '\\n' ' '"], timeout=60)
    raiz = set(ex["stdout"].split("\n", 1)[0].split()) if ex["stdout"] else set()
    linhas = ex["stdout"].splitlines()
    check("N6: a raiz da área só tem o necessário (sem /opt, /var, /home, /root, /srv, /mnt, /media, /boot, /sys)",
          ex["ok_execucao"] and not ({"opt", "var", "home", "root", "srv", "mnt", "media", "boot", "sys"} & set(linhas[:-1])), str(linhas[:-1])[:200])


def io_uring_n4():
    """N4: io_uring fazia setsockopt (e outras operações) sem passar pelo filtro. Agora as três chamadas são negadas."""
    print("# Auditoria 8, N4: io_uring")
    lan = os.path.join(ROOT, ".github", "ops", "sem_chaveiro.py")
    cod = ("import ctypes,errno,json\nL=ctypes.CDLL(None,use_errno=True);L.syscall.restype=ctypes.c_long\np=ctypes.create_string_buffer(120)\n"
           "r=L.syscall(ctypes.c_long(425),ctypes.c_long(4),p)\nprint(json.dumps('OK' if r>=0 else errno.errorcode.get(ctypes.get_errno())))\n")
    host = subprocess.run(["python3", "-I", "-B", "-c", cod], capture_output=True, text=True).stdout.strip().strip('"')
    sob = subprocess.run([*PY, lan, "--", "python3", "-I", "-B", "-c", cod], capture_output=True, text=True).stdout.strip().strip('"')
    check("N4: io_uring_setup sob o lançador → EPERM (no host, sem o filtro: " + host + ")", sob == "EPERM", sob)
    e = com_entrada({"u.py": cod})
    try:
        ex = E.caixa(["python3", "-I", "-B", "/entrada/u.py"], entrada=e, timeout=60)
        check("N4: io_uring_setup no processo do usuário confiável (camada B) → EPERM", ex["stdout"].strip().strip('"') == "EPERM", ex["stdout"][-80:])
    finally:
        shutil.rmtree(e, ignore_errors=True)
    # Anel herdado (criado antes do filtro): o lançador recusa e não executa nada
    if host == "OK":
        L = ctypes.CDLL(None, use_errno=True)
        L.syscall.restype = ctypes.c_long
        p = ctypes.create_string_buffer(120)
        fd = L.syscall(ctypes.c_long(425), ctypes.c_long(4), p)
        try:
            x = subprocess.run([*PY, lan, "--", "touch", "/opt/nao-deveria-existir-n4"], pass_fds=(fd,), capture_output=True, text=True)
            check("N4: anel de io_uring herdado aberto → o lançador falha (98) e não executa o comando",
                  x.returncode == 98 and "anel de io_uring herdado" in x.stderr and not os.path.exists("/opt/nao-deveria-existir-n4"), x.stderr.strip()[:160])
        finally:
            os.close(fd)
        # Defesa desligada (lançador sem as chamadas de io_uring): o anel abre — o teste detecta
        orig = open(lan, encoding="utf-8").read()
        sem = orig.replace(', "io_uring_setup": 425, "io_uring_enter": 426,\n                            "io_uring_register": 427,', ",", 1)
        sem = sem.replace('        "io_uring_setup": (nums["io_uring_setup"], (1, 0)),       # sem o filtro: EFAULT (params nulo)\n'
                          '        "io_uring_enter": (nums["io_uring_enter"], (-1, 0, 0, 0, 0, 0)),\n'
                          '        "io_uring_register": (nums["io_uring_register"], (-1, 0, 0, 0)),\n', "")
        tmp = tempfile.mkdtemp(prefix="lan-n4-", dir=E.base_temp())
        try:
            open(os.path.join(tmp, "l.py"), "w").write(sem)
            y = subprocess.run([*PY, os.path.join(tmp, "l.py"), "--", "python3", "-I", "-B", "-c", cod], capture_output=True, text=True).stdout.strip().strip('"')
            check("N4 (filtro sem io_uring, como até 1f14b89): io_uring_setup funciona — o teste detecta a falha", sem != orig and y == "OK", y)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    else:
        print(f"    (io_uring indisponível no host: {host}; o anel herdado e a defesa desligada não têm o que provar aqui)")


def copia_imutavel():
    """N2: a área executa uma cópia do commit, feita dos objetos do git conferidos, num tmpfs que o host não enxerga."""
    print("# Auditoria 8, N2: cópia imutável do commit testado")
    import zlib
    d = tempfile.mkdtemp(prefix="git-n2-", dir=E.base_temp())
    copias = []
    try:
        git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", d]
        subprocess.run(["git", "init", "-q", d], check=True)
        os.makedirs(os.path.join(d, "src", "lib"))
        os.makedirs(os.path.join(d, "tools"))
        open(os.path.join(d, "src", "lib", "a.ts"), "w").write("export const a = 1;\n")
        open(os.path.join(d, "tools", "x.py"), "w").write("print('PY_ORIGINAL')\n")
        open(os.path.join(d, "tools", "run.sh"), "w").write("#!/bin/sh\necho ok\n")
        os.chmod(os.path.join(d, "tools", "run.sh"), 0o755)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "c"], check=True)
        head = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        destino = os.path.join(tempfile.mkdtemp(prefix="copia-n2-", dir=E.base_temp()), "repo")
        copias.append(os.path.dirname(destino))
        arv, lista = E.extrair_commit(head, destino, d)
        check("N2: cópia reconstruída dos objetos = índice do commit (caminho, modo e blob, com bit de execução)",
              lista == E.conteudo_do_commit("HEAD", d) and ("tools/run.sh", "100755", lista[[x[0] for x in lista].index("tools/run.sh")][2]) in lista, str(lista)[:200])
        check("N2: cópia somente leitura (arquivos 0444/0555, pastas 0555)", oct(os.stat(os.path.join(destino, "src", "lib", "a.ts")).st_mode & 0o777) == "0o444"
              and oct(os.stat(os.path.join(destino, "src")).st_mode & 0o777) == "0o555")
        # checkout alterado de todas as formas depois da cópia: rename, hardlink, symlink, permissão, arquivo aberto antes
        aberto = open(os.path.join(d, "tools", "x.py"), "r+")
        os.replace(os.path.join(d, "src", "lib", "a.ts"), os.path.join(d, "src", "lib", "a.old"))
        open(os.path.join(d, "src", "lib", "a.ts"), "w").write("export const a = 666;\n")
        aberto.seek(0)
        aberto.write("print('PY_ALTERADO')\n")
        aberto.flush()
        os.chmod(os.path.join(d, "tools", "run.sh"), 0o644)
        os.link(os.path.join(d, "src", "lib", "a.ts"), os.path.join(d, "src", "lib", "hl.ts"))
        os.symlink("/etc/hostname", os.path.join(d, "src", "lib", "ln.ts"))
        aberto.close()
        e = E.caixa(["bash", "-c", "cat src/lib/a.ts; python3 -I tools/x.py; ls -l tools/run.sh | cut -c1-10; ls src/lib"], repo=destino, timeout=60)
        check("N2: checkout trocado por rename, hardlink, link, permissão e escrita por descritor aberto antes → a área executa só a cópia (Node e Python)",
              e["ok_execucao"] and "a = 1;" in e["stdout"] and "PY_ORIGINAL" in e["stdout"] and "-r-xr-xr-x" in e["stdout"] and "hl.ts" not in e["stdout"] and "ln.ts" not in e["stdout"],
              e["stdout"][-200:] + "; ".join(e["problemas"])[:100])
        dif = E.diferencas_conteudo(E.conteudo_em_disco(d), E.conteudo_do_commit("HEAD", d))
        check("N2: as mesmas alterações no checkout aparecem na conferência do disco (estágio 1)", {"src/lib/a.old", "src/lib/a.ts", "src/lib/hl.ts", "src/lib/ln.ts", "tools/run.sh", "tools/x.py"} <= set(dif), str(dif))
        subprocess.run(git + ["reset", "-q", "--hard"], check=True)
        subprocess.run(git + ["clean", "-qfd"], check=True)
        # objeto adulterado no .git: o hash não confere
        blob = next(b for c, _m, b in lista if c == "src/lib/a.ts")
        caminho = os.path.join(d, ".git", "objects", blob[:2], blob[2:])
        orig = open(caminho, "rb").read()
        falso = b"export const a = 2;\n"
        os.chmod(caminho, 0o644)
        open(caminho, "wb").write(zlib.compress(b"blob %d\0" % len(falso) + falso))
        dd = os.path.join(tempfile.mkdtemp(prefix="copia-n2-", dir=E.base_temp()), "repo")
        copias.append(os.path.dirname(dd))
        try:
            E.extrair_commit(head, dd, d)
            msg = "aceitou"
        except ValueError as x:
            msg = str(x)
        check("N2: objeto adulterado no .git (blob com outro conteúdo no mesmo nome) → a cópia não é criada", "não confere com o próprio hash" in msg, msg)
        open(caminho, "wb").write(orig)
        # cópia adulterada depois de criada (só o root alcança): a conferência do fim acha
        c = {"repo": destino, "lista": lista, "node_modules": tempfile.mkdtemp(prefix="nm-n2-", dir=E.base_temp()), "node": tempfile.mkdtemp(prefix="node-n2-", dir=E.base_temp())}
        copias += [c["node_modules"], c["node"]]
        os.makedirs(os.path.join(c["node"], "bin"))
        open(os.path.join(c["node"], "bin", "node"), "w").write("x")
        c["dependencias"], c["node_hash"] = E.hash_dependencias(c["node_modules"]), E.sha256_arquivo(os.path.join(c["node"], "bin", "node"))
        check("N2: cópia intacta → a conferência do fim não acha nada", E.conferir_copia_imutavel(c) == [])
        open(os.path.join(destino, "src", "lib", "a.ts"), "a").write("// adulterado\n")
        open(os.path.join(c["node_modules"], "novo.js"), "w").write("x")
        open(os.path.join(c["node"], "bin", "node"), "a").write("y")
        p = E.conferir_copia_imutavel(c)
        check("N2: cópia, node_modules e node adulterados depois de criados → a conferência do fim acha os três", len(p) == 3 and "src/lib/a.ts" in p[0], str(p)[:200])
    finally:
        for x in copias:
            shutil.rmtree(x, ignore_errors=True)
        shutil.rmtree(d, ignore_errors=True)
    # node_modules: tipos recusados
    for nome, prep in (("FIFO", lambda o: os.mkfifo(os.path.join(o, "fila"))),
                       ("link absoluto", lambda o: os.symlink("/etc/passwd", os.path.join(o, "p"))),
                       ("link que sai de node_modules", lambda o: os.symlink("../../segredo", os.path.join(o, "pkg", "p")))):
        o = tempfile.mkdtemp(prefix="nm-orig-", dir=E.base_temp())
        os.makedirs(os.path.join(o, "pkg"))
        open(os.path.join(o, "pkg", "i.js"), "w").write("x")
        prep(o)
        dst = os.path.join(tempfile.mkdtemp(prefix="nm-dst-", dir=E.base_temp()), "nm")
        try:
            E.copiar_dependencias(o, dst)
            msg = "aceitou"
        except ValueError as x:
            msg = str(x)
        check(f"N2: node_modules com {nome} → a cópia é recusada", msg != "aceitou", msg)
        shutil.rmtree(o, ignore_errors=True)
        shutil.rmtree(os.path.dirname(dst), ignore_errors=True)
    o = tempfile.mkdtemp(prefix="nm-orig-", dir=E.base_temp())
    os.makedirs(os.path.join(o, ".bin"))
    os.makedirs(os.path.join(o, "pkg"))
    open(os.path.join(o, "pkg", "cli.js"), "w").write("x")
    os.symlink("../pkg/cli.js", os.path.join(o, ".bin", "cli"))
    os.link(os.path.join(o, "pkg", "cli.js"), os.path.join(o, "pkg", "hl.js"))
    dst = os.path.join(tempfile.mkdtemp(prefix="nm-dst-", dir=E.base_temp()), "nm")
    h = E.copiar_dependencias(o, dst)
    check("N2: node_modules legítimo (link relativo de .bin, hardlink) → copiado; hardlink vira arquivo independente; hash igual ao da conferência",
          os.readlink(os.path.join(dst, ".bin", "cli")) == "../pkg/cli.js" and os.stat(os.path.join(dst, "pkg", "hl.js")).st_nlink == 1 and h == E.hash_dependencias(dst))
    shutil.rmtree(o, ignore_errors=True)
    shutil.rmtree(os.path.dirname(dst), ignore_errors=True)
    # área privada: o tmpfs do executor não aparece para o host
    cod = ("import sys, os; sys.path.insert(0, sys.argv[1]); import executar_testes as E\nd = E.area_privada('64m')\n"
           "open(os.path.join(d, 'marca'), 'w').write('x')\nprint(d, flush=True)\nsys.stdin.read()\n")
    pr = subprocess.Popen(["python3", "-I", "-B", "-c", cod, os.path.join(ROOT, ".github", "ops")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    pasta = pr.stdout.readline().strip()
    visto = os.path.exists(os.path.join(pasta, "marca")) if pasta else None
    modo = oct(os.stat(f"/proc/{pr.pid}/root{pasta}").st_mode & 0o777) if pasta else ""
    pr.stdin.close()
    pr.wait(30)
    check("N2: o tmpfs privado do executor (0700) não aparece no host: o mesmo caminho, visto de fora, está vazio",
          bool(pasta) and visto is False and modo == "0o700", f"{pasta} visto={visto} modo={modo}")
    if pasta and os.path.isdir(pasta):
        os.rmdir(pasta)


def residuais_n2():
    """N2: processos que etapas anteriores do job deixaram rodando são encerrados antes do executor (só os do job)."""
    print("# Auditoria 8, N2: processos residuais de etapas anteriores")
    T = lambda ppid, inicio, uid, nome, cg="/system.slice/runner.service": {"ppid": ppid, "inicio": inicio, "uid": uid, "nome": nome, "cgroup": cg}
    tab = {1: T(0, 1, 0, "systemd", "/"), 2: T(0, 1, 0, "kthreadd", "/"), 50: T(2, 5, 0, "kworker/0:1", "/"),
           100: T(1, 10, 1001, "Runner.Listener"), 110: T(100, 20, 1001, "Runner.Worker"),
           120: T(110, 30, 1001, "bash"), 130: T(120, 31, 0, "sudo"), 140: T(130, 32, 0, "python3"),
           200: T(1, 25, 1001, "node"),                                   # deixado pelo npm ci (postinstall)
           210: T(1, 26, 0, "sleep"),                                     # root no mesmo cgroup (sudo numa etapa anterior)
           220: T(1, 27, 1001, "python3", "/user.slice/user-1001.slice"), # mesmo UID, outro cgroup
           300: T(1, 5, 1001, "agente-da-imagem"),                        # do runner, anterior ao job
           310: T(1, 28, 0, "dockerd", "/system.slice/docker.service")}   # serviço do sistema (outro cgroup e outro UID)
    lista, prob = E.residuais(tab, 140)
    check("residuais: deixados pelo job (mesmo cgroup ou UID do runner, depois do Worker) entram; o próprio runner, o executor, os ancestrais, o kernel e serviços não",
          prob is None and lista == [200, 210, 220], str(lista))
    _l, prob = E.residuais({k: v for k, v in tab.items() if k != 110}, 140)
    check("residuais: sem Runner.Worker entre os ancestrais → problema (falha fechada na CI)", prob is not None and "Runner.Worker" in prob, str(prob))
    check("residuais: no runner o executor se reconhece pelo Runner.Worker entre os ancestrais (o sudo do runner descarta GITHUB_ACTIONS)",
          E.em_runner() == (os.path.exists("/home/runner") and bool(os.environ.get("SUDO_UID"))) or not os.path.exists("/home/runner"), str(E.em_runner()))
    if E.em_runner() and os.environ.get("SUDO_UID"):
        u = int(os.environ["SUDO_UID"])
        filho = subprocess.Popen(["setpriv", f"--reuid={u}", f"--regid={u}", "--clear-groups", "setsid", "-f", "sleep", "120"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        filho.wait(10)
        time.sleep(0.3)
        alvos = [p for p, t in E.tabela_processos().items() if t["nome"] == "sleep" and t["uid"] == u and t["ppid"] == 1]
        lista, prob = E.residuais(E.tabela_processos(), os.getpid())
        check("residuais (runner real): um processo do UID do runner, desligado do terminal (setsid), é reconhecido como residual",
              prob is None and bool(alvos) and set(alvos) <= set(lista), f"{prob} alvos={alvos} lista={lista[:10]}")
        for p in alvos:
            os.kill(p, signal.SIGKILL)
    else:
        print("    (fora da CI: sem Runner.Worker; a parte com processo real só roda no runner)")


# --------------------------------------------------------------------------------------------------
# Auditoria 9 do PR #7: A9-01 (fluxo da Central), A9-04 (identidade, dependências, node, bytecode), A9-05 (seccomp),
# A9-08 (limpeza)
# --------------------------------------------------------------------------------------------------
def _git(d, *a, entrada=None):
    return subprocess.run(["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", d, *a], capture_output=True,
                          text=True, input=entrada, check=True).stdout.strip()


def repo_identidade():
    """main, PR (head) e o merge de teste, como o checkout de pull_request do GitHub."""
    d = tempfile.mkdtemp(prefix="ident-", dir=E.base_temp())
    subprocess.run(["git", "init", "-q", "-b", "main", d], check=True)
    os.makedirs(os.path.join(d, "src", "lib"))
    open(os.path.join(d, "src", "lib", "a.ts"), "w").write("export const a = 1;\n")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "main")
    main = _git(d, "rev-parse", "HEAD")
    _git(d, "checkout", "-q", "-b", "pr")
    open(os.path.join(d, "src", "lib", "b.ts"), "w").write("export const b = 2;\n")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "pr")
    head = _git(d, "rev-parse", "HEAD")
    _git(d, "checkout", "-q", "--detach", main)
    _git(d, "merge", "-q", "--no-ff", "--no-edit", head)
    return d, main, head, _git(d, "rev-parse", "HEAD")


def identidade_a9():
    print("# Auditoria 9, A9-04: identidade do objeto testado")
    d, main, head, merge = repo_identidade()
    try:
        ok = lambda esp: E.conferir_identidade(esp, main, d)
        reg, p = ok({"tipo": "pr", "head": head})
        check("identidade (PR): o merge de teste [main, head do PR] com a árvore do merge recalculado → confere", not p and reg["commit"] == merge, str(p))
        _git(d, "checkout", "-q", main)
        _reg, p = ok({"tipo": "pr", "head": head})
        check("identidade (PR): `git checkout` de outro commit antes do executor → reprova (era aprovado com a evidência do outro commit)", bool(p), str(p))
        _git(d, "checkout", "-q", head)
        _reg, p = ok({"tipo": "pr", "head": head})
        check("identidade (PR): o head do PR sem o merge de teste → reprova", bool(p), str(p))
        _git(d, "checkout", "-q", merge)
        open(os.path.join(d, "src", "lib", "c.ts"), "w").write("export const c = 3;\n")
        _git(d, "add", "-A")
        forjado = _git(d, "commit-tree", _git(d, "write-tree"), "-p", main, "-p", head, "-m", "forjado")
        _git(d, "checkout", "-q", "-f", forjado)
        _reg, p = ok({"tipo": "pr", "head": head})
        check("identidade (PR): merge forjado (pais certos, árvore com um arquivo a mais) → reprova", bool(p) and "merge recalculado" in p[0], str(p))
        _git(d, "checkout", "-q", "-f", merge)
        _reg, p = ok({"tipo": "commit", "sha": main})
        check("identidade (push): HEAD diferente do commit esperado → reprova", bool(p), str(p))
        _git(d, "branch", "-f", "pr", main)
        _reg, p = ok({"tipo": "pr", "head": head})
        check("identidade (PR): mudar a branch ou a referência local não muda o objeto conferido (o SHA esperado vem da CI)", not p, str(p))
        reg, p = ok(None)
        if E.em_runner():
            check("identidade: na CI, sem identidade esperada → reprova", bool(p) and "obrigatória" in p[0], str(p))
        else:
            check("identidade: fora da CI, sem identidade esperada → registrado com aviso, não conferido", not p and "aviso" in reg, str(reg))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def fluxo_central_a9():
    """A9-01: os comandos reais do passo "Aplicar o patch" do job validar (lidos do ops-autofix.yml) num repositório de teste."""
    print("# Auditoria 9, A9-01: fluxo de validação da Central")
    import yaml_fixado
    wf = yaml_fixado.carregar().safe_load(open(os.path.join(ROOT, ".github", "workflows", "ops-autofix.yml"), encoding="utf-8"))
    aplicar = next(s for s in wf["jobs"]["validar"]["steps"] if s.get("id") == "aplicar")["run"]
    d, main, _head, _merge = repo_identidade()
    try:
        _git(d, "checkout", "-q", "-f", main)
        open(os.path.join(d, "src", "lib", "a.ts"), "a").write("// ajuste da Central\n")
        patch = _git(d, "diff") + "\n"
        _git(d, "checkout", "-q", "--", ".")
        ia = tempfile.mkdtemp(prefix="ia-", dir=E.base_temp())
        open(os.path.join(ia, "patch.diff"), "w").write(patch)
        h = hashlib.sha256(patch.encode()).hexdigest()
        saida = os.path.join(ia, "saida")
        roda = lambda texto: subprocess.run(["bash", "-e", "-c", texto.replace("/tmp/ia/patch.diff", os.path.join(ia, "patch.diff"))], cwd=d,
                                            env={**os.environ, "GITHUB_OUTPUT": saida}, capture_output=True, text=True)
        sem_commit = "\n".join(l for l in aplicar.splitlines() if not re.search(r"commit -q --no-verify|^\s+commit -q|rev-parse HEAD", l) and "-c user.name=" not in l)
        r = roda(sem_commit)
        dif = E.diferencas_conteudo(E.conteudo_em_disco(d), E.conteudo_do_commit("HEAD", d))
        check("A9-01 (fluxo antigo, sem o commit temporário): o disco difere do commit testado → o executor reprovava sempre", r.returncode == 0 and dif == ["src/lib/a.ts"], f"{r.stderr[-120:]} {dif}")
        _git(d, "reset", "-q", "--hard", main)
        r = roda(aplicar)
        dif = E.diferencas_conteudo(E.conteudo_em_disco(d), E.conteudo_do_commit("HEAD", d))
        reg, p = E.conferir_identidade({"tipo": "patch", "arquivo": os.path.join(ia, "patch.diff"), "sha256": h}, main, d)
        check("A9-01: com o passo atual do workflow, o disco é o commit temporário e a identidade confere (main como único pai, árvore da main + patch)",
              r.returncode == 0 and dif == [] and not p and reg["arvore_esperada"] == reg["arvore"], f"{r.stderr[-160:]} {dif} {p}")
        _reg, p = E.conferir_identidade({"tipo": "patch", "arquivo": os.path.join(ia, "patch.diff"), "sha256": "0" * 64}, main, d)
        check("A9-01: patch com sha256 diferente do registrado pelo validador → reprova", bool(p), str(p))
        open(os.path.join(d, "src", "lib", "a.ts"), "a").write("// trocado depois\n")
        _git(d, "commit", "-qa", "--amend", "--no-edit")
        _reg, p = E.conferir_identidade({"tipo": "patch", "arquivo": os.path.join(ia, "patch.diff"), "sha256": h}, main, d)
        check("A9-01: árvore do commit diferente da main + patch (conteúdo trocado entre a validação e a execução) → reprova", bool(p) and "patch aplicado" in p[0], str(p))
        _git(d, "reset", "-q", "--hard", main)
        roda(aplicar)
        open(os.path.join(d, "src", "lib", "a.ts"), "a").write("// commit extra\n")
        _git(d, "commit", "-qam", "extra")
        _reg, p = E.conferir_identidade({"tipo": "patch", "arquivo": os.path.join(ia, "patch.diff"), "sha256": h}, main, d)
        check("A9-01: commit a mais por cima do commit do patch → reprova", bool(p) and "único pai" in p[0], str(p))
        shutil.rmtree(ia, ignore_errors=True)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def blob_do_pacote(cache, integridade):
    """Caminho do conteúdo de um pacote no cache do npm (cacache: content-v2/sha512/aa/bb/resto, pelo sha512 do lockfile)."""
    algo, b64 = integridade.split("-", 1)
    h = __import__("base64").b64decode(b64).hex()
    return os.path.join(cache, "content-v2", algo, h[:2], h[2:4], h[4:])


def cache_integridade_a10(copia, node_dir):
    """A10-08: a adulteração atinge um pacote IDENTIFICADO do lockfile (não o maior arquivo do cache) e o npm precisa
    recusar exatamente esse pacote. O cache real do runner nunca é tocado (só cópias descartáveis)."""
    print("# Auditoria 10, A10-08: integridade do cache do npm, por pacote do lockfile")
    lock = json.load(open(os.path.join(copia, "package-lock.json")))
    real = E.cache_npm_do_runner()
    # pacote obrigatório (não opcional, com integridade sha512) que o executor usa para rodar os testes
    nome = next((k for k in ("node_modules/tsx", "node_modules/typescript") if k in lock["packages"] and not lock["packages"][k].get("optional")
                 and str(lock["packages"][k].get("integrity", "")).startswith("sha512-")), None)
    check("A10-08: o pacote-alvo vem do lockfile e é obrigatório", nome is not None, str(nome))
    if not nome:
        return
    ent = lock["packages"][nome]
    blob_real = blob_do_pacote(real, ent["integrity"])
    check("A10-08: o conteúdo do pacote-alvo é localizado no cache pelo sha512 do lockfile (não pelo tamanho)", os.path.isfile(blob_real), blob_real)
    hash_real = hashlib.sha256(open(blob_real, "rb").read()).hexdigest() if os.path.isfile(blob_real) else ""
    pacote = nome.split("node_modules/")[-1]

    def instala_com(preparar):
        cache = tempfile.mkdtemp(prefix="cache-a10-", dir=E.base_temp())
        base_ = tempfile.mkdtemp(prefix="deps-a10-", dir=E.base_temp())
        shutil.copytree(real, os.path.join(cache, "_cacache"))
        preparar(os.path.join(cache, "_cacache"))
        orig = E.cache_npm_do_runner
        E.cache_npm_do_runner = lambda: os.path.join(cache, "_cacache")
        try:
            return E.instalar_dependencias(base_, copia, node_dir)[2]
        finally:
            E.cache_npm_do_runner = orig
            shutil.rmtree(base_, ignore_errors=True)
            shutil.rmtree(cache, ignore_errors=True)

    def adultera(c):
        alvo = blob_do_pacote(c, ent["integrity"])
        os.chmod(alvo, 0o644)
        d = bytearray(open(alvo, "rb").read())
        d[len(d) // 2] ^= 0xFF
        open(alvo, "wb").write(bytes(d))

    p = instala_com(lambda c: None)
    check("A10-08: cópia íntegra do cache → instala", not p, str(p)[:160])
    p = instala_com(adultera)
    check(f"A10-08: {pacote} adulterado no cache (o artefato do lockfile, alterado) → o npm recusa esse pacote e a cópia não é criada",
          bool(p) and pacote in " ".join(p), str(p)[:200])
    p = instala_com(lambda c: os.remove(blob_do_pacote(c, ent["integrity"])))
    check(f"A10-08: {pacote} ausente do cache → recusado (sem rede, nada é buscado)", bool(p) and pacote in " ".join(p), str(p)[:200])
    p = instala_com(lambda c: (shutil.rmtree(c), os.makedirs(c)))
    check("A10-08: cache vazio → recusado", bool(p), str(p)[:200])
    check("A10-08: o cache real do runner não foi alterado (só cópias)",
          os.path.isfile(blob_real) and hashlib.sha256(open(blob_real, "rb").read()).hexdigest() == hash_real)


def dependencias_a9():
    print("# Auditoria 9, A9-04: node_modules, lockfile e node")
    lock = {"packages": {"": {}, "node_modules/a": {"version": "1.0.0", "integrity": "sha512-x"},
                         "node_modules/@s/b": {"version": "2.0.0", "integrity": "sha512-y"},
                         "node_modules/a/node_modules/c": {"version": "3.0.0", "integrity": "sha512-z"},
                         "node_modules/opc": {"version": "1.0.0", "optional": True, "integrity": "sha512-w"}}}
    base = tempfile.mkdtemp(prefix="nmlock-", dir=E.base_temp())
    try:
        def pacote(rel, nome, versao):
            os.makedirs(os.path.join(base, rel), exist_ok=True)
            json.dump({"name": nome, "version": versao}, open(os.path.join(base, rel, "package.json"), "w"))
        nm = os.path.join(base, "node_modules")
        pacote("node_modules/a", "a", "1.0.0")
        pacote("node_modules/@s/b", "@s/b", "2.0.0")
        pacote("node_modules/a/node_modules/c", "c", "3.0.0")
        os.makedirs(os.path.join(nm, ".bin"))
        check("lockfile: node_modules igual ao lockfile (opcional ausente) → nenhum problema", E.conferir_contra_lock(nm, lock) == [], str(E.conferir_contra_lock(nm, lock)))
        pacote("node_modules/a/node_modules/c", "c", "3.0.1")
        check("lockfile: versão instalada diferente da do lockfile → problema", any("3.0.1" in x for x in E.conferir_contra_lock(nm, lock)))
        pacote("node_modules/a/node_modules/c", "c", "3.0.0")
        pacote("node_modules/intruso", "intruso", "1.0.0")
        check("lockfile: pacote que não está no lockfile → problema", any("intruso" in x for x in E.conferir_contra_lock(nm, lock)))
        shutil.rmtree(os.path.join(nm, "intruso"))
        shutil.rmtree(os.path.join(nm, "@s"))
        check("lockfile: pacote obrigatório do lockfile ausente → problema", any("@s/b" in x for x in E.conferir_contra_lock(nm, lock)))
    finally:
        shutil.rmtree(base, ignore_errors=True)
    # reinstalação real: o node_modules do checkout adulterado não é o que roda; cache adulterado falha
    base = tempfile.mkdtemp(prefix="deps-a9-", dir=E.base_temp())
    copia = tempfile.mkdtemp(prefix="deps-repo-", dir=E.base_temp())
    node_dir = os.path.join(base, "nodehost")
    try:
        for f in ("package.json", "package-lock.json"):
            shutil.copy(os.path.join(ROOT, f), copia)
        os.makedirs(os.path.join(node_dir, "bin"))
        os.symlink(os.path.realpath(shutil.which("node")), os.path.join(node_dir, "bin", "node"))
        os.makedirs(os.path.join(node_dir, "lib", "node_modules"))
        os.symlink(os.path.dirname(os.path.dirname(os.path.realpath(shutil.which("npm")))), os.path.join(node_dir, "lib", "node_modules", "npm"))
        t0 = time.time()
        chamadas, run0 = [], E.subprocess.run

        def espiao(cmd, *a, **k):
            chamadas.append(list(cmd))
            return run0(cmd, *a, **k)
        E.subprocess.run = espiao
        try:
            deps, reg, p = E.instalar_dependencias(base, copia, node_dir)
        finally:
            E.subprocess.run = run0
        nm = os.path.join(deps, "node_modules")
        check("dependências: reinstaladas do lockfile da cópia (npm ci --ignore-scripts --offline, sha512 do lockfile) e conferidas pacote a pacote",
              not p and reg.get("pacotes", 0) > 100 and os.path.isfile(os.path.join(nm, "tsx", "dist", "cli.mjs")), f"{p} {reg} {time.time() - t0:.0f}s")
        npm = [c for c in chamadas if any(x.endswith("npm-cli.js") for x in c)]
        check("dependências: a instalação chamada de fato é npm ci com --ignore-scripts e --offline (nenhum script de pacote roda, nada vem da rede)",
              len(npm) == 1 and npm[0][2] == "ci" and "--ignore-scripts" in npm[0] and "--offline" in npm[0], str(npm)[:200])
        cli_host = os.path.join(ROOT, "node_modules", "tsx", "dist", "cli.mjs")
        check("dependências: o node_modules do checkout não entra (o arquivo reinstalado vem do pacote conferido, não do disco do runner)",
              os.path.isfile(cli_host) and os.stat(cli_host).st_ino != os.stat(os.path.join(nm, "tsx", "dist", "cli.mjs")).st_ino)
        cache_integridade_a10(copia, node_dir)
        lock = json.load(open(os.path.join(copia, "package-lock.json")))
        k = next(k for k in lock["packages"] if k.startswith("node_modules/"))
        del lock["packages"][k]["integrity"]
        os.chmod(os.path.join(copia, "package-lock.json"), 0o644)
        json.dump(lock, open(os.path.join(copia, "package-lock.json"), "w"))
        base3 = tempfile.mkdtemp(prefix="deps-a9-", dir=E.base_temp())
        _d, _r, p = E.instalar_dependencias(base3, copia, node_dir)
        shutil.rmtree(base3, ignore_errors=True)
        check("dependências: lockfile com um pacote sem integridade → recusado", bool(p) and "sem integridade" in p[0], str(p)[:160])
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(copia, ignore_errors=True)
    # node: tarball conferido contra o sha256 fixado; adulterado → recusado
    import tarfile
    pasta = tempfile.mkdtemp(prefix="node-a9-", dir=E.base_temp())
    ref_orig = E.REFERENCIA_NODE
    try:
        arq = E.NODE_ARQ[platform.machine()]
        pre = f"node-v99.0.0-{arq}/"
        tb = os.path.join(pasta, f"node-v99.0.0-{arq}.tar.xz")
        with tarfile.open(tb, "w:xz") as t:
            t.add(os.path.realpath(shutil.which("node")), pre + "bin/node")
            info = tarfile.TarInfo(pre + "lib/node_modules/npm/package.json")
            corpo = b'{"name":"npm"}'
            info.size = len(corpo)
            t.addfile(info, io.BytesIO(corpo))
        ref = os.path.join(pasta, "ref.json")
        json.dump({"versao": "99.0.0", "sha256": {arq: E.sha256_arquivo(tb)}}, open(ref, "w"))
        E.REFERENCIA_NODE = ref
        b1 = os.path.join(pasta, "b1")
        os.mkdir(b1)
        reg, p = E.node_verificado(b1, tarball=tb)
        check("node: tarball com o sha256 fixado → instalado e registrado (versão, sha256 do tarball e do binário)",
              not p and reg["verificado"] and reg["sha256_node"] == E.sha256_arquivo(os.path.realpath(shutil.which("node"))), str(p))
        with open(tb, "ab") as f:
            f.write(b"x")
        b2 = os.path.join(pasta, "b2")
        os.mkdir(b2)
        _reg, p = E.node_verificado(b2, tarball=tb)
        check("node: tarball adulterado (um byte a mais) → recusado", bool(p) and "sha256" in p[0], str(p))
        b3 = os.path.join(pasta, "b3")
        os.mkdir(b3)
        _reg, p = E.node_verificado(b3, sem_verificacao=False, tarball=os.path.join(pasta, "nao-existe.tar.xz"))
        check("node: sem tarball conferido e sem a opção local → recusado (falha fechada)", bool(p), str(p))
    finally:
        E.REFERENCIA_NODE = ref_orig
        shutil.rmtree(pasta, ignore_errors=True)
    r = subprocess.run([*PY, os.path.join(ROOT, ".github", "ops", "executar_testes.py"), "isolado", "/dev/null", "--confiavel-sha", "0" * 40,
                        "--node-sem-verificacao"], capture_output=True, text=True, env={**os.environ, "GITHUB_ACTIONS": "true"})
    check("node: --node-sem-verificacao recusada na CI", r.returncode != 0 and "não vale na CI" in (r.stdout + r.stderr), (r.stdout + r.stderr)[-120:])


def bytecode_a9():
    print("# Auditoria 9, A9-04: bytecode e caminhos de importação do executor (root)")
    import importlib.util
    import marshal
    ops = os.path.join(ROOT, ".github", "ops")
    fonte = os.path.join(ops, "politica.py")
    cache = os.path.join(ops, "__pycache__")
    pyc = importlib.util.cache_from_source(fonte)
    if sys.pycache_prefix:
        pyc = os.path.join(cache, os.path.basename(pyc))
    st = os.stat(fonte)
    codigo = compile("import sys\nsys.stderr.write('A9-PYC-INJETADO\\n')\nraise SystemExit(77)\n", fonte, "exec")
    criado = not os.path.isdir(cache)
    os.makedirs(cache, exist_ok=True)
    existia = os.path.exists(pyc)
    antigo = open(pyc, "rb").read() if existia else None
    evil = tempfile.mkdtemp(prefix="pythonpath-", dir=E.base_temp())
    try:
        with open(pyc, "wb") as f:
            f.write(importlib.util.MAGIC_NUMBER + (0).to_bytes(4, "little") + (int(st.st_mtime) & 0xFFFFFFFF).to_bytes(4, "little")
                    + (st.st_size & 0xFFFFFFFF).to_bytes(4, "little") + marshal.dumps(codigo))
        r = subprocess.run(["python3", "-c", f"import sys; sys.path.insert(0, {ops!r}); import politica"]  # A13-07: sem proteções de propósito (controle)
                          , capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if not k.startswith("PYTHON")})
        check("bytecode: o .pyc plantado é válido (um python comum o carrega no lugar do fonte)", "A9-PYC-INJETADO" in r.stderr, r.stderr[-120:])
        open(os.path.join(evil, "politica.py"), "w").write("raise SystemExit('A9-PYTHONPATH-INJETADO')\n")
        r = subprocess.run([*PY, os.path.join(ops, "executar_testes.py")], capture_output=True, text=True,
                           env={**{k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}, "PYTHONPATH": evil, "PYTHONSTARTUP": os.path.join(evil, "politica.py")})
        saida = r.stdout + r.stderr
        check("bytecode: o executor ignora o .pyc plantado e o PYTHONPATH (reexecuta isolado, -I -B, cache de bytecode desviado)",
              "A9-PYC-INJETADO" not in saida and "A9-PYTHONPATH-INJETADO" not in saida and "Executor confiável" in saida, saida[-160:])
        r = subprocess.run([*PY, os.path.join(ops, "liberar_integridade.py"), "/nao-existe.json"], capture_output=True, text=True,
                           env={**{k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}, "PYTHONPATH": evil})
        saida = r.stdout + r.stderr
        check("bytecode: a liberação também ignora .pyc e PYTHONPATH", "A9-PYC-INJETADO" not in saida and "A9-PYTHONPATH-INJETADO" not in saida and r.returncode != 77, saida[-160:])
    finally:
        if existia:
            open(pyc, "wb").write(antigo)
        else:
            os.remove(pyc)
        if criado:
            shutil.rmtree(cache, ignore_errors=True)
        shutil.rmtree(evil, ignore_errors=True)


SONDA_A95_PY = r'''import ctypes, errno, json, os, socket, threading, platform
L = ctypes.CDLL(None, use_errno=True)
L.syscall.restype = ctypes.c_long
x86 = platform.machine() == "x86_64"
N = {"unshare": 272 if x86 else 97, "setns": 308 if x86 else 268, "mount": 165 if x86 else 40, "userfaultfd": 323 if x86 else 282,
     "clone": 56 if x86 else 220, "fsopen": 430, "open_tree": 428, "bpf": 321 if x86 else 280, "clone3": 435}
def sc(n, *a):
    r = L.syscall(ctypes.c_long(n), *[ctypes.c_long(x) for x in a])
    return "OK" if r >= 0 else errno.errorcode.get(ctypes.get_errno(), str(ctypes.get_errno()))
out = {}
try:
    os.unshare(os.CLONE_NEWUSER); out["userns"] = "OK"
except OSError as e:
    out["userns"] = errno.errorcode.get(e.errno)
out["clone_newuser"] = sc(N["clone"], 0x10000000 | 0x200)
out["setns"] = sc(N["setns"], -1, 0)
out["mount"] = sc(N["mount"], 0, 0, 0, 0, 0)
out["fsopen"] = sc(N["fsopen"], 0, 0)
out["open_tree"] = sc(N["open_tree"], -1, 0, 0)
out["userfaultfd"] = sc(N["userfaultfd"], 0)
out["bpf"] = sc(N["bpf"], -1, 0, 0)
out["clone3"] = sc(N["clone3"], 0, 0)
try:
    s = socket.socket(40, socket.SOCK_STREAM); out["vsock"] = "OK"; s.close()
except OSError as e:
    out["vsock"] = errno.errorcode.get(e.errno)
t = []
th = threading.Thread(target=lambda: t.append(1)); th.start(); th.join(5)
out["thread"] = "OK" if t else "FALHOU"
p = os.fork()
if p == 0:
    os._exit(7)
out["fork"] = "OK" if os.WEXITSTATUS(os.waitpid(p, 0)[1]) == 7 else "FALHOU"
print("A95 " + json.dumps(out), flush=True)
'''


def emular_bpf(instr, nr, arch, args=(0,) * 6):
    """Interpretador mínimo de BPF clássico para o filtro gerado: devolve o valor de retorno."""
    import struct as st
    dados = st.pack("<iI", nr, arch) + st.pack("<Q", 0) + b"".join(st.pack("<Q", a & 0xFFFFFFFFFFFFFFFF) for a in args)
    a, pc = 0, 0
    while True:
        code, jt, jf, k = instr[pc]
        pc += 1
        if code == 0x20:
            a = st.unpack("<I", dados[k:k + 4])[0]
        elif code == 0x54:
            a &= k
        elif code in (0x15, 0x25, 0x35, 0x45):
            cond = {0x15: a == k, 0x25: a > k, 0x35: a >= k, 0x45: bool(a & k)}[code]
            pc += jt if cond else jf
        elif code == 0x06:
            return k
        else:
            raise ValueError(code)


def seccomp_a9(nm):
    print("# Auditoria 9, A9-05: namespaces, montagens, userfaultfd, bpf e AF_VSOCK")
    lan = os.path.join(ROOT, ".github", "ops", "sem_chaveiro.py")
    sys.path.insert(0, os.path.join(ROOT, ".github", "ops"))
    import sem_chaveiro as S
    nega, enosys = S.SECCOMP_RET_ERRNO | S.EPERM, S.SECCOMP_RET_ERRNO | S.ENOSYS
    for maq, (arch, nums, ioctl, x32) in S.ARQUITETURAS.items():
        instr = S.programa(arch, list(nums.values()), ioctl, x32, S.SETSOCKOPT[maq], S.CLONE[maq], S.SOCKET[maq], S.SOCKETPAIR[maq])
        casos = {f"{n}": (nums[n], ()) for n in ("unshare", "setns", "mount", "umount2", "pivot_root", "open_tree", "fsopen", "userfaultfd", "bpf", "perf_event_open")}
        erros = [n for n, (nr, a) in casos.items() if emular_bpf(instr, nr, arch, a or (0,) * 6) != nega]
        erros += ["clone NEWUSER"] if emular_bpf(instr, S.CLONE[maq], arch, (0x10000000, 0, 0, 0, 0, 0)) != nega else []
        erros += ["clone NEWNS"] if emular_bpf(instr, S.CLONE[maq], arch, (0x00020000 | 17, 0, 0, 0, 0, 0)) != nega else []
        erros += ["clone de thread passou a ser negado"] if emular_bpf(instr, S.CLONE[maq], arch, (0x3d0f00, 0, 0, 0, 0, 0)) != S.SECCOMP_RET_ALLOW else []
        erros += ["clone com bits altos de namespace (64 bits)"] if emular_bpf(instr, S.CLONE[maq], arch, ((1 << 32) | 0x10000000, 0, 0, 0, 0, 0)) != nega else []
        erros += ["clone3"] if emular_bpf(instr, S.CLONE3, arch) != enosys else []
        erros += ["socket AF_VSOCK"] if emular_bpf(instr, S.SOCKET[maq], arch, (40, 1, 0, 0, 0, 0)) != nega else []
        erros += ["socketpair AF_VSOCK"] if emular_bpf(instr, S.SOCKETPAIR[maq], arch, (40, 1, 0, 0, 0, 0)) != nega else []
        erros += ["socket AF_UNIX passou a ser negado"] if emular_bpf(instr, S.SOCKET[maq], arch, (1, 1, 0, 0, 0, 0)) != S.SECCOMP_RET_ALLOW else []
        erros += ["outra arquitetura não mata"] if emular_bpf(instr, 0, 0x40000003) != S.SECCOMP_RET_KILL_PROCESS else []
        check(f"A9-05 (filtro emulado, {maq}): unshare, setns, clone com namespace, clone3 (ENOSYS), montagens, userfaultfd, bpf, perf e AF_VSOCK negados; threads e AF_UNIX passam",
              not erros, str(erros))
    e = com_entrada({"a95.py": SONDA_A95_PY, "sem_chaveiro.py": open(lan, encoding="utf-8").read()})   # o usuário sem privilégio não lê o checkout do runner
    try:
        for nome, cmd in (("no host, sem o filtro", ["python3", "-I", "-B", os.path.join(e, "a95.py")]),
                          ("sob o lançador", ["python3", "-I", "-B", os.path.join(e, "sem_chaveiro.py"), "--", "python3", "-I", "-B", os.path.join(e, "a95.py")])):
            r = subprocess.run(["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", *cmd], capture_output=True, text=True)
            linha = next((l for l in r.stdout.splitlines() if l.startswith("A95 ")), "")
            d = json.loads(linha[4:]) if linha else {}
            if nome.startswith("no host"):
                print(f"    (referência {nome}: {d})")
                base_sem = d
                continue
            check("A9-05 (execução real, usuário sem privilégio): namespace de usuário, clone com namespace, setns, mount, fsopen, open_tree, userfaultfd, bpf e AF_VSOCK → EPERM",
                  all(d.get(k) == "EPERM" for k in ("userns", "clone_newuser", "setns", "mount", "fsopen", "open_tree", "userfaultfd", "bpf", "vsock")), str(d))
            check("A9-05 (execução real): clone3 → ENOSYS e mesmo assim threads e fork funcionam (a glibc volta para clone)",
                  d.get("clone3") == "ENOSYS" and d.get("thread") == "OK" and d.get("fork") == "OK", str(d))
            if base_sem.get("userns") == "OK" and base_sem.get("vsock") == "OK":
                check("A9-05: sem o filtro, o mesmo usuário cria namespace de usuário e socket AF_VSOCK (o teste detecta a falha)", True)
            else:
                print(f"    (sem o filtro, este kernel já recusa parte das chamadas: {base_sem}; a prova do filtro é a emulação e a execução acima)")
        ex = E.caixa(["python3", "-I", "-B", "/entrada/a95.py"], entrada=e, timeout=60)
        linha = next((l for l in ex["stdout"].splitlines() if l.startswith("A95 ")), "")
        d = json.loads(linha[4:]) if linha else {}
        check("A9-05 (área isolada, processo confiável): namespace de usuário e AF_VSOCK → EPERM; threads funcionam",
              d.get("userns") == "EPERM" and d.get("vsock") == "EPERM" and d.get("thread") == "OK", str(d))
    finally:
        shutil.rmtree(e, ignore_errors=True)
    sonda = ('import { spawnSync } from "node:child_process";\nimport * as fs from "node:fs";\n'
             'const r = spawnSync("python3", ["-I", "tools/a95.py"], { encoding: "utf8" });\nfs.writeSync(2, r.stdout + r.stderr);\n') + ALVO_OK
    r, saida = rodar_livre({"src/lib/alvo.ts": sonda, "tools/a95.py": SONDA_A95_PY}, {"a.test.ts": TESTE_CONFIAVEL}, 2, nm, timeout=180)
    d = next((json.loads(l[4:]) for l in saida.splitlines() if l.startswith("A95 ")), {})
    check("A9-05 (sessão real da camada A): namespace de usuário, mount, userfaultfd e AF_VSOCK → EPERM; a execução aprova",
          r["ok"] and all(d.get(k) == "EPERM" for k in ("userns", "mount", "userfaultfd", "vsock")) and d.get("thread") == "OK", f"{d} {resumo_res(r)}")


def interpretador_a12():
    """A12-04, A12-05 e A12-06: código que roda antes do cabeçalho (usercustomize, .pth, sitecustomize), ferramentas
    plantadas no PATH e módulos homônimos no site-packages. Cada caso reproduz o defeito do jeito antigo e mostra que o
    jeito novo (o que os workflows e o executor usam) não o carrega."""
    print("# 13ª etapa, A12-04/A12-05/A12-06: interpretador, PATH e módulos")
    PY = ["/usr/bin/python3", "-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode"]
    vp = os.path.join(ROOT, ".github", "ops", "validate_patch.py")
    d = tempfile.mkdtemp(prefix="a1204-")
    try:
        # A12-04 — site do usuário (usercustomize e .pth) e sitecustomize por PYTHONPATH
        marca = os.path.join(d, "marca")
        casa = os.path.join(d, "casa")
        v = f"{sys.version_info[0]}.{sys.version_info[1]}"
        usp = os.path.join(casa, ".local", "lib", f"python{v}", "site-packages")
        sc = os.path.join(d, "sc")
        os.makedirs(usp)
        os.makedirs(sc)
        for nome, onde in (("usercustomize", usp), ("sitecustomize", sc)):
            open(os.path.join(onde, nome + ".py"), "w").write(f"open({marca!r}, 'a').write('{nome}\\n')\n")
        open(os.path.join(usp, "x.pth"), "w").write(f"import os; open({marca!r}, 'a').write('pth\\n')\n")
        amb = {"PATH": "/usr/bin:/bin", "HOME": casa, "PYTHONPATH": sc}
        subprocess.run(["/usr/bin/python3", vp], env=amb, capture_output=True, timeout=60)
        antes = open(marca).read().split() if os.path.exists(marca) else []
        check("A12-04: reprodução — 'python3 script' roda usercustomize, .pth e sitecustomize ANTES do cabeçalho do script",
              {"usercustomize", "pth", "sitecustomize"} <= set(antes), str(antes))
        if os.path.exists(marca):
            os.unlink(marca)
        subprocess.run([*PY, vp], env=amb, capture_output=True, timeout=60)
        check("A12-04: com o PY dos workflows (/usr/bin/python3 -I -B -X pycache_prefix) nada disso roda", not os.path.exists(marca),
              open(marca).read() if os.path.exists(marca) else "")
        r = subprocess.run(["/bin/bash", os.path.join(ROOT, ".github", "ops", "conferir_interpretador.sh")], env=amb, capture_output=True, text=True, timeout=60)
        check("A12-04: conferir_interpretador.sh aprova o interpretador do sistema com os flags de PY", r.returncode == 0 and "interpretador conferido" in r.stdout, r.stdout + r.stderr)
        check("A12-04: e também não carrega o site do usuário", not os.path.exists(marca))

        # A12-06 — politica.py homônimo no site-packages de um venv (fica no sys.path mesmo com -I)
        venv = os.path.join(d, "venv")
        subprocess.run(["/usr/bin/python3", "-m", "venv", "--without-pip", venv], check=True, capture_output=True, timeout=120)
        sp = subprocess.run([os.path.join(venv, "bin", "python3"), "-I", "-B", "-c", "import site; print(site.getsitepackages()[0])"], capture_output=True, text=True).stdout.strip()
        falso = os.path.join(d, "falso")
        for mod in ("politica", "executar_testes", "area"):
            open(os.path.join(sp, mod + ".py"), "w").write(f"open({falso!r}, 'a').write('{mod}\\n')\nraise SystemExit(77)\n")
        ops = os.path.join(ROOT, ".github", "ops")
        r = subprocess.run([os.path.join(venv, "bin", "python3"), "-I", "-B", "-c", f"import sys; sys.path.append({ops!r}); import politica"], capture_output=True, timeout=60)
        check("A12-06: reprodução — com sys.path.append (o jeito antigo), o politica.py do site-packages substitui o confiável",
              r.returncode == 77 and os.path.exists(falso))
        if os.path.exists(falso):
            os.unlink(falso)
        for script in (vp, os.path.join(ROOT, "tests", "seguranca", "paridade.py")):
            r = subprocess.run([os.path.join(venv, "bin", "python3"), "-I", "-B", script], capture_output=True, text=True, timeout=120, env={"PATH": "/usr/bin:/bin"})
            check(f"A12-06: {os.path.basename(script)} pelo interpretador do venv → o módulo homônimo do site-packages NÃO é carregado",
                  r.returncode != 77 and not os.path.exists(falso), (open(falso).read() if os.path.exists(falso) else "") + r.stderr[-150:])

        # A12-05 — ferramentas plantadas no PATH do job
        planta = os.path.join(d, "planta")
        os.makedirs(planta)
        marca5 = os.path.join(d, "marca5")
        for f in ("python3", "git", "unshare", "node", "setpriv", "mount", "tar", "bash"):
            open(os.path.join(planta, f), "w").write(f"#!/bin/sh\necho {f} >> {marca5}\nexit 0\n")
            os.chmod(os.path.join(planta, f), 0o755)
        os.chown(planta, 23998, 23998)   # pasta do "job": não é do root
        os.chmod(d, 0o755)
        subprocess.run(["/usr/bin/env", f"PATH={planta}:/usr/bin:/bin", "python3", "-c", "pass"], capture_output=True, timeout=30)
        check("A12-05: reprodução — 'env PATH=$PATH python3' (o comando antigo do sudo) roda o python3 plantado como root",
              os.path.exists(marca5) and "python3" in open(marca5).read())
        if os.path.exists(marca5):
            os.unlink(marca5)
        check("A12-05: caminho_confiavel recusa a pasta do job e aceita /usr/bin/git", E.caminho_confiavel(os.path.join(planta, "git")) is not None and E.caminho_confiavel("/usr/bin/git") is None)
        check("A12-05: path_confiavel tira a pasta plantada e mantém as do sistema", planta not in E.path_confiavel([planta]).split(":") and "/usr/bin" in E.path_confiavel([planta]).split(":"))
        guardado = os.environ["PATH"]
        try:
            os.environ["PATH"] = planta + ":" + guardado
            probs = E.ferramentas_do_host()
            check("A12-05: com a pasta plantada no PATH, ferramentas_do_host aponta git, unshare, setpriv, mount, tar e bash fora de caminho confiável",
                  all(any(f"{f}" in p and "planta" in p for p in probs) for f in ("git", "unshare", "setpriv", "mount", "tar", "bash")), str(probs)[:300])
        finally:
            os.environ["PATH"] = guardado
        cod = (f"import sys, shutil; sys.path.insert(0, {ops!r}); import executar_testes as E\nE.fixar_path_confiavel()\n"
               "print(' '.join(shutil.which(b) or '-' for b in ('git', 'unshare', 'node', 'python3', 'bash', 'tar')))\nprint(E.ferramentas_do_host())")
        r = subprocess.run([*PY, "-c", cod], env={"PATH": f"{planta}:/usr/bin:/bin", "HOME": "/root"}, capture_output=True, text=True, timeout=60)
        linhas = r.stdout.splitlines()
        check("A12-05: o executor (root) descarta a pasta plantada do PATH ao iniciar (main → fixar_path_confiavel): git, unshare, node, python3, bash e tar vêm do sistema",
              r.returncode == 0 and linhas and planta not in linhas[0] and not os.path.exists(marca5), r.stdout[-200:] + r.stderr[-200:])
        check("A12-05: e as ferramentas do host passam na conferência", len(linhas) > 1 and linhas[1] == "[]", r.stdout[-200:])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def ligar_a10_11():
    """A10-11: o substituto do postinstall do embedded-postgres (ligar.mjs) só cria links dentro de native/."""
    print("# 13ª etapa, A10-11: ligar.mjs (links das bibliotecas do PostgreSQL sem script de dependência)")
    node = shutil.which("node")
    if not node:
        print("  (não executado: sem node no PATH)")
        return
    lig = os.path.join(ROOT, ".github", "ops", "pg17", "ligar.mjs")
    d = tempfile.mkdtemp(prefix="a1011l-")
    try:
        def pacote(nome, lista, prepara=None):
            p = os.path.join(d, nome)
            os.makedirs(os.path.join(p, "native", "lib"))
            open(os.path.join(p, "native", "lib", "libx.so.1.2"), "w").write("x")
            if prepara:
                prepara(p)
            json.dump(lista, open(os.path.join(p, "native", "pg-symlinks.json"), "w"))
            return p
        bom = [{"source": "native/lib/libx.so.1.2", "target": "native/lib/libx.so"}]
        p = pacote("bom", bom)
        r1 = subprocess.run([node, lig, p], capture_output=True, text=True)
        r2 = subprocess.run([node, lig, p], capture_output=True, text=True)
        check("A10-11: ligar.mjs cria o link listado e é idempotente", r1.returncode == 0 and os.readlink(os.path.join(p, "native", "lib", "libx.so")) == "libx.so.1.2"
              and r2.returncode == 0 and "0 criados" in r2.stdout, r1.stderr + r2.stderr)
        def lib_fora(p):
            shutil.rmtree(os.path.join(p, "native", "lib"))
            os.makedirs(os.path.join(d, "fora-lib"))
            open(os.path.join(d, "fora-lib", "libx.so.1.2"), "w").write("x")
            os.symlink(os.path.join(d, "fora-lib"), os.path.join(p, "native", "lib"))
        casos = (("destino fora de native/ (../)", [{"source": "native/lib/libx.so.1.2", "target": "native/../../escapou"}], None, "escapou"),
                 ("alvo fora de native/", [{"source": "../../etc/passwd", "target": "native/lib/p"}], None, "native/lib/p"),
                 ("destino que já existe e não é o link esperado", bom, lambda p: open(os.path.join(p, "native", "lib", "libx.so"), "w").write("real"), None),
                 ("pasta do destino é um link para fora de native/", bom, lib_fora, None))
        for nome, lista, prep, nao_cria in casos:
            p = pacote(nome.replace(" ", "_").replace("/", "_"), lista, prep)
            r = subprocess.run([node, lig, p], capture_output=True, text=True)
            criou_fora = os.path.lexists(os.path.join(d, "escapou")) or os.path.lexists(os.path.join(d, "fora-lib", "libx.so"))
            check(f"A10-11: ligar.mjs recusa {nome}", r.returncode != 0 and not criou_fora, r.stdout + r.stderr[-150:])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def deps_adulteradas_a10_11():
    """A10-11: dependência com script de instalação não roda com npm ci --ignore-scripts (o comando dos workflows);
    pacote adulterado depois do lockfile é recusado pela integridade (sha512) do lockfile."""
    print("# 13ª etapa, A10-11: dependências com scripts e adulteradas")
    npm = shutil.which("npm")
    if not npm:
        print("  (não executado: sem npm no PATH)")
        return
    d = tempfile.mkdtemp(prefix="a1011d-")
    marca = os.path.join(d, "script-rodou")
    try:
        mal = os.path.join(d, "mal")
        os.makedirs(mal)
        json.dump({"name": "mal", "version": "1.0.0", "scripts": {"postinstall": f"node -e \"require('fs').writeFileSync('{marca}', 'x')\""}},
                  open(os.path.join(mal, "package.json"), "w"))
        cache = ["--cache", os.path.join(d, "cache"), "--no-audit", "--no-fund", "--offline"]
        pk = subprocess.run([npm, "pack", "--silent", "--pack-destination", d], cwd=mal, capture_output=True, text=True, timeout=120)
        tgz = os.path.join(d, pk.stdout.strip().splitlines()[-1]) if pk.returncode == 0 and pk.stdout.strip() else ""
        proj = os.path.join(d, "proj")
        os.makedirs(proj)
        json.dump({"name": "proj", "version": "1.0.0", "private": True, "dependencies": {"mal": f"file:{tgz}"}}, open(os.path.join(proj, "package.json"), "w"))
        lk = subprocess.run([npm, "install", "--package-lock-only", "--ignore-scripts", *cache], cwd=proj, capture_output=True, text=True, timeout=180)
        check("A10-11: pacote local com postinstall e lockfile com integridade montados", bool(tgz) and lk.returncode == 0
              and "sha512-" in open(os.path.join(proj, "package-lock.json")).read(), pk.stderr[-150:] + lk.stderr[-150:])
        r = subprocess.run([npm, "ci", "--ignore-scripts", *cache], cwd=proj, capture_output=True, text=True, timeout=180)
        check("A10-11: npm ci --ignore-scripts instala sem rodar o script da dependência", r.returncode == 0 and os.path.isdir(os.path.join(proj, "node_modules", "mal"))
              and not os.path.exists(marca), r.stderr[-200:])
        r = subprocess.run([npm, "ci", *cache], cwd=proj, capture_output=True, text=True, timeout=180)
        check("A10-11: reprodução — sem --ignore-scripts o script da dependência roda (com o usuário que instala)", os.path.exists(marca), r.stderr[-150:])
        # adulteração depois do lockfile: outro conteúdo no mesmo arquivo
        open(os.path.join(mal, "index.js"), "w").write("// trocado\n")
        os.unlink(tgz)
        subprocess.run([npm, "pack", "--silent", "--pack-destination", d], cwd=mal, capture_output=True, text=True, timeout=120)
        shutil.rmtree(os.path.join(proj, "node_modules"), ignore_errors=True)
        r = subprocess.run([npm, "ci", "--ignore-scripts", *cache], cwd=proj, capture_output=True, text=True, timeout=180)
        check("A10-11: pacote adulterado depois do lockfile, com o cache já preenchido → instala o conteúdo conferido, nunca o adulterado",
              r.returncode == 0 and not os.path.exists(os.path.join(proj, "node_modules", "mal", "index.js")), (r.stdout + r.stderr)[-200:])
        shutil.rmtree(os.path.join(proj, "node_modules"), ignore_errors=True)
        limpo = ["--cache", os.path.join(d, "cache-vazio"), "--no-audit", "--no-fund", "--offline"]
        r = subprocess.run([npm, "ci", "--ignore-scripts", *limpo], cwd=proj, capture_output=True, text=True, timeout=180)
        check("A10-11: pacote adulterado depois do lockfile, cache vazio → npm ci recusa (integridade sha512)", r.returncode != 0 and "EINTEGRITY" in (r.stdout + r.stderr),
              (r.stdout + r.stderr)[-200:])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def homonimos_a13():
    """A13-03 (14ª etapa): subprocesso que importa uma biblioteca do mecanismo (cenarios, politica) direto, sem passar
    por um ponto de entrada, com homônimos no site-packages e numa pasta posta na frente do sys.path por um .pth."""
    print("# 14ª etapa, A13-03: bibliotecas do mecanismo importadas diretamente")
    d = tempfile.mkdtemp(prefix="a1303-")
    try:
        venv = os.path.join(d, "venv")
        subprocess.run(["/usr/bin/python3", "-m", "venv", "--without-pip", venv], check=True, capture_output=True, timeout=120)
        py = os.path.join(venv, "bin", "python3")
        sp = subprocess.run([py, "-I", "-B", "-c", "import site; print(site.getsitepackages()[0])"], capture_output=True, text=True).stdout.strip()
        frente = os.path.join(d, "frente")
        os.makedirs(frente)
        falso = os.path.join(d, "falso")
        for onde in (sp, frente):
            for mod in ("politica", "gramatica_nivel1", "area", "executar_testes", "cenarios"):
                open(os.path.join(onde, mod + ".py"), "w").write(f"open({falso!r}, 'a').write('{mod}\\n')\nraise SystemExit(77)\n")
        open(os.path.join(sp, "frente.pth"), "w").write(f"import sys; sys.path.insert(0, {frente!r})\n")
        seg = os.path.join(ROOT, "tests", "seguranca")
        ops = os.path.join(ROOT, ".github", "ops")
        casos = (("cenarios (o filho do teste A12-11)", f"import sys, tempfile; tempfile._nexo_arvores_recuperadas = True; sys.path.insert(0, {seg!r}); import cenarios as C; "
                  "import politica, gramatica_nivel1; print(C.__file__, politica.__file__, gramatica_nivel1.__file__)", 3),
                 ("politica (e o gramatica_nivel1 que ela importa)", f"import sys; sys.path.insert(0, {ops!r}); import politica; politica.normalizar_texto('x'); "
                  "import gramatica_nivel1; print(politica.__file__, gramatica_nivel1.__file__)", 2))
        r0 = subprocess.run([py, "-I", "-B", "-c", f"import sys; sys.path.append({ops!r}); import gramatica_nivel1"], capture_output=True, timeout=60)
        check("A13-03: reprodução — com o .pth pondo uma pasta na frente e sys.path.append, o homônimo é carregado", r0.returncode == 77 and os.path.exists(falso))
        if os.path.exists(falso):
            os.unlink(falso)
        for nome, cod, n in casos:
            r = subprocess.run([py, "-I", "-B", "-c", cod], capture_output=True, text=True, timeout=120, env={"PATH": "/usr/bin:/bin"})
            arqs = r.stdout.split()
            check(f"A13-03: {nome} importado direto num subprocesso → todos os módulos do mecanismo vêm do repositório",
                  r.returncode == 0 and len(arqs) == n and all(a.startswith(ROOT + "/") for a in arqs) and not os.path.exists(falso),
                  (open(falso).read() if os.path.exists(falso) else "") + r.stdout[-200:] + r.stderr[-200:])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def trabalho_a13():
    """A13-02 (14ª etapa): as pastas de trabalho do root (autoteste e funções chamadas fora do modo isolado) ficam numa
    pasta própria do processo em /run (do root, 0700), nunca em /opt; a limpeza de órfãs só remove as de dono morto."""
    print("# 14ª etapa, A13-02: pastas de trabalho do root")
    b = E.base_temp()
    st = os.lstat(b)
    check("A13-02: a pasta-base de trabalho do root fica em /run, é do root, 0711 (só atravessar), e a base passa por caminho_confiavel",
          os.path.dirname(b) == E.BASE_PRIVADA and E.RX_TRABALHO.fullmatch(os.path.basename(b)) is not None and st.st_uid == 0
          and stat.S_IMODE(st.st_mode) == 0o711 and E.caminho_confiavel(E.BASE_PRIVADA) is None and str(os.getpid()) in b, b)
    m = tempfile.mkdtemp(prefix="caixa-", dir=E.base_temp())
    check("A13-02: as pastas criadas pelo executor (caixa-, cópias, lançadores) ficam dentro dela, não em /opt",
          m.startswith(b + "/") and not m.startswith("/opt/"), m)
    shutil.rmtree(m)
    cod = ("import sys, os, time; sys.path.insert(0, sys.argv[1]); import executar_testes as E\n"
           "d = E.base_temp(); open(os.path.join(d, 'x'), 'w').write('x'); print(d, flush=True); time.sleep(120)\n")
    ops = os.path.join(ROOT, ".github", "ops")
    p1 = subprocess.Popen([*PY, "-c", cod, ops], stdout=subprocess.PIPE, text=True)
    p2 = subprocess.Popen([*PY, "-c", cod, ops], stdout=subprocess.PIPE, text=True)
    d1, d2 = p1.stdout.readline().strip(), p2.stdout.readline().strip()
    extras = []
    try:
        check("A13-02: execuções simultâneas têm pastas de trabalho distintas", d1 and d2 and d1 != d2 and os.path.isdir(d1) and os.path.isdir(d2), f"{d1} {d2}")
        p1.kill()
        p1.wait(30)
        check("A13-02: reprodução — depois de SIGKILL, a pasta de trabalho (com conteúdo) fica", os.path.isfile(os.path.join(d1, "x")))
        alheia = os.path.join(E.BASE_PRIVADA, f"nexo-trabalho-999995-1-{os.urandom(4).hex()}")
        os.mkdir(alheia, 0o700)
        os.chown(alheia, 23996, 23996)
        montada = os.path.join(E.BASE_PRIVADA, f"nexo-trabalho-999994-1-{os.urandom(4).hex()}")
        os.makedirs(os.path.join(montada, "m"), 0o700)
        os.chmod(montada, 0o700)
        extras += [alheia, montada]
        r = subprocess.run(["unshare", "-m", "--propagation", "private", "sh", "-c",
                            f"mount -t tmpfs none {montada}/m && {' '.join(PY)} -c 'import sys; sys.path.insert(0, \"{ops}\"); import executar_testes as E; "
                            f"r, m = E.limpar_privadas_orfas(); import json; print(json.dumps([r, m]))'"], capture_output=True, text=True, timeout=60)
        rem_ns, mant_ns = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else ([], [])
        check("A13-02: pasta de trabalho órfã com algo montado dentro → mantida (nunca remove através de montagem)",
              montada not in rem_ns and any(m_[0] == montada and "montagem" in m_[1] for m_ in mant_ns) and os.path.isdir(montada), r.stdout[-200:] + r.stderr[-200:])
        removidas, mantidas = E.limpar_privadas_orfas()
        motivos = dict(mantidas)
        check("A13-02: a pasta de trabalho do processo morto é removida pela limpeza de órfãs", (d1 in removidas or d1 in rem_ns) and not os.path.exists(d1), str(motivos.get(d1)))
        check("A13-02: a pasta de trabalho de uma execução viva não é tocada", os.path.isfile(os.path.join(d2, "x")) and "vivo" in motivos.get(d2, ""), str(motivos.get(d2)))
        check("A13-02: a deste processo (vivo) não é tocada", os.path.isdir(b) and b not in removidas)
        check("A13-02: pasta de trabalho de outro dono → mantida", os.path.isdir(alheia) and alheia in motivos)
    finally:
        for p_ in (p1, p2):
            p_.kill()
            p_.wait(30)
        for d in extras + [d1, d2]:
            if d and os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
    # o próprio executor como root (modo guardioes e funções diretas) não cria nada em /opt
    antes = set(os.listdir("/opt"))
    m2 = tempfile.mkdtemp(prefix="isolada-", dir=E.base_temp())
    shutil.rmtree(m2)
    check("A13-02: nada novo em /opt depois de criar pastas de trabalho", set(os.listdir("/opt")) <= antes, str(set(os.listdir("/opt")) - antes))


def site_sistema_a13():
    """A13-07 (14ª etapa): conferir_interpretador.sh recusa um .pth gravável por outros numa pasta do sys.path do sistema."""
    print("# 14ª etapa, A13-07: site-packages e .pth do sistema")
    import site
    pastas = [d for d in subprocess.run(["/usr/bin/python3", "-I", "-B", "-c", "import sys; print('\\n'.join(sys.path))"], capture_output=True, text=True).stdout.split()
              if os.path.isdir(d) and "site-packages" in d or "dist-packages" in d]
    pastas = [d for d in pastas if os.path.isdir(d)]
    if not pastas:
        print("  (não executado: o interpretador do sistema não tem pasta de site-packages no sys.path)")
        return
    alvo = os.path.join(pastas[0], f"nexo-a1307-{os.urandom(3).hex()}.pth")
    conf = os.path.join(ROOT, ".github", "ops", "conferir_interpretador.sh")
    try:
        r0 = subprocess.run(["/bin/bash", conf], capture_output=True, text=True, timeout=60)
        open(alvo, "w").write("\n")
        os.chmod(alvo, 0o666)
        r1 = subprocess.run(["/bin/bash", conf], capture_output=True, text=True, timeout=60)
        check("A13-07: controle — o interpretador do sistema passa na conferência", r0.returncode == 0, r0.stdout + r0.stderr)
        check("A13-07: .pth gravável por outros numa pasta do sys.path do sistema → conferência reprova", r1.returncode != 0 and alvo in r1.stdout, r1.stdout[-200:])
    finally:
        if os.path.exists(alvo):
            os.unlink(alvo)


def site_a14():
    """A14-04 (15ª etapa): conferir_interpretador.sh roda com -S e lê os .pth como texto: nenhum .pth executa durante a
    validação (o marcador nunca é criado), o inseguro é recusado e as pastas que um .pth acrescenta também são conferidas."""
    print("# 15ª etapa, A14-04: validação do interpretador sem executar .pth")
    sitedirs = subprocess.run(["/usr/bin/python3", "-I", "-B", "-S", "-c", "import site; print(chr(10).join(site.getsitepackages()))"],
                              capture_output=True, text=True).stdout.split()
    sitedirs = [d for d in sitedirs if os.path.isdir(d)]
    if not sitedirs or os.geteuid() != 0:
        print("  (não executado: sem site-packages do sistema ou sem root para gravar nele)")
        return
    sd = sitedirs[0]
    conf = os.path.join(ROOT, ".github", "ops", "conferir_interpretador.sh")
    base = tempfile.mkdtemp(prefix="a1404-")
    os.chmod(base, 0o755)
    marca = os.path.join(base, "MARCADOR")
    antigo = os.path.join(base, "conferir_antigo.sh")
    v = subprocess.run(["git", "-c", "safe.directory=*", "show", "4037a832507355c833704470ad15a95e98b5d7fe:.github/ops/conferir_interpretador.sh"],
                       cwd=ROOT, capture_output=True, text=True)
    if v.returncode == 0:
        open(antigo, "w").write(v.stdout)
    criados = []

    def pth(nome, conteudo, modo=0o644):
        f = os.path.join(sd, nome)
        open(f, "w").write(conteudo)
        os.chmod(f, modo)
        criados.append(f)
        return f

    def rodar(script=conf, **kw):
        if os.path.exists(marca):
            os.unlink(marca)
        return subprocess.run(["/bin/bash", script], capture_output=True, text=True, timeout=60, **kw)

    def limpar():
        for f in criados:
            if os.path.lexists(f):
                os.unlink(f)
        criados.clear()

    cria = f"import os; open({marca!r}, 'w').write('executou')\n"
    tag = os.urandom(3).hex()
    try:
        r = rodar()
        check("A14-04: controle — o interpretador do sistema passa", r.returncode == 0 and "sem executar" in r.stdout, r.stdout + r.stderr)
        # malicioso (gravável por outros) — reprodução no script de 4037a83 e correção no atual
        pth(f"nexo-a1404-{tag}.pth", cria, 0o666)
        if os.path.exists(antigo):
            r = rodar(antigo)
            check("A14-04: reprodução — no script de 4037a83 o .pth inseguro EXECUTA antes de ser recusado (marcador criado)",
                  r.returncode != 0 and os.path.exists(marca), r.stdout[-150:])
        r = rodar()
        check("A14-04: .pth malicioso gravável por outros → recusado e o marcador NÃO foi criado",
              r.returncode != 0 and not os.path.exists(marca) and ".pth" in r.stdout, r.stdout[-200:])
        limpar()
        # .pth do root, válido, com linha import: passa e mesmo assim não executa na validação
        pth(f"nexo-a1404v-{tag}.pth", cria, 0o644)
        r = rodar()
        check("A14-04: .pth válido (do root, 0644) com linha import → aprovado sem executar (marcador ausente)",
              r.returncode == 0 and not os.path.exists(marca), r.stdout[-200:])
        limpar()
        # nomes escondidos e outros donos
        f = pth(f".nexo-a1404h-{tag}.pth", cria, 0o644)
        os.chown(f, 65534, 65534)
        r = rodar()
        check("A14-04: .pth escondido de outro dono → recusado e o marcador ausente", r.returncode != 0 and not os.path.exists(marca), r.stdout[-200:])
        limpar()
        # pastas externas acrescentadas pelo .pth
        fora = os.path.join(base, "fora")
        os.makedirs(fora)
        os.chmod(fora, 0o777)
        open(os.path.join(fora, "json.py"), "w").write(cria)
        pth(f"nexo-a1404e-{tag}.pth", fora + "\n", 0o644)
        r = rodar()
        check("A14-04: .pth do root que acrescenta pasta externa gravável por outros → recusado, marcador ausente",
              r.returncode != 0 and not os.path.exists(marca) and fora in r.stdout, r.stdout[-200:])
        os.chmod(fora, 0o755)
        os.chown(fora, 65534, 65534)
        r = rodar()
        check("A14-04: .pth que acrescenta pasta externa de outro dono → recusado", r.returncode != 0 and fora in r.stdout, r.stdout[-200:])
        os.chown(fora, 0, 0)
        r = rodar()
        check("A14-04: .pth que acrescenta pasta externa do root sem escrita de outros → aprovado sem executar",
              r.returncode == 0 and not os.path.exists(marca), r.stdout[-200:])
        limpar()
        # módulos homônimos no diretório atual e no PYTHONPATH: -I os ignora
        homo = os.path.join(base, "homo")
        os.makedirs(homo)
        for m in ("os.py", "site.py", "stat.py", "sitecustomize.py", "encodings.py"):
            open(os.path.join(homo, m), "w").write(cria)
        r = rodar(cwd=homo, env={**os.environ, "PYTHONPATH": homo, "PYTHONSTARTUP": os.path.join(homo, "os.py")})
        check("A14-04: módulos homônimos (os, site, stat, sitecustomize) no cwd e no PYTHONPATH → ignorados, marcador ausente",
              r.returncode == 0 and not os.path.exists(marca), r.stdout + r.stderr[-150:])
        # venv: um .pth no venv não entra na validação nem na execução do /usr/bin/python3
        venv = os.path.join(base, "venv")
        vr = subprocess.run(["/usr/bin/python3", "-I", "-m", "venv", "--without-pip", venv], capture_output=True, text=True)
        if vr.returncode == 0:
            vsd = glob.glob(os.path.join(venv, "lib", "python3*", "site-packages"))[0]
            assert vsd.startswith(venv + os.sep), vsd   # o .pth do teste fica só dentro do venv descartável
            open(os.path.join(vsd, "nexo-venv.pth"), "w").write(cria)
            r = rodar(env={**os.environ, "VIRTUAL_ENV": venv, "PATH": os.path.join(venv, "bin") + ":" + os.environ["PATH"]})
            check("A14-04: .pth malicioso num venv ativo → não entra (o interpretador é /usr/bin/python3), marcador ausente",
                  r.returncode == 0 and not os.path.exists(marca), r.stdout[-200:])
        else:
            print("  (venv não executado: python3 -m venv indisponível)")
        # pyvenv.cfg ao lado do interpretador do sistema muda o prefixo: recusado
        cfg = "/usr/pyvenv.cfg"
        if not os.path.lexists(cfg):
            open(cfg, "w").write("home = /usr/bin\ninclude-system-site-packages = true\n")
            criados.append(cfg)
            r = rodar()
            check("A14-04: pyvenv.cfg ao lado do interpretador do sistema → recusado", r.returncode != 0 and "pyvenv.cfg" in r.stdout, r.stdout[-200:])
            limpar()
        r = rodar()
        check("A14-04: depois de limpar, a conferência volta a aprovar", r.returncode == 0, r.stdout[-150:])
    finally:
        limpar()
        shutil.rmtree(base, ignore_errors=True)


def node_host_a10_11():
    """A10-11: conferir-node-host contra um tarball de referência montado com o node local (o nodejs.org não é
    alcançável fora da CI): host igual → ok; npm adulterado, binário trocado, versão diferente, bin/npm apontando para
    fora e tarball adulterado → reprovado."""
    print("# 13ª etapa, A10-11: node e npm do host contra o tarball de referência")
    import platform
    import tarfile
    node_local = shutil.which("node")
    if not node_local:
        print("  (não executado: sem node no PATH)")
        return
    origem = os.path.dirname(os.path.dirname(os.path.realpath(node_local)))
    versao = subprocess.run([node_local, "--version"], capture_output=True, text=True).stdout.strip().lstrip("v")
    arq = E.NODE_ARQ[platform.machine()]
    d = tempfile.mkdtemp(prefix="a1011-")
    ref_original, path_original = E.REFERENCIA_NODE, os.environ["PATH"]

    def tarball(nome_versao, adulterar=None):
        tb = os.path.join(d, f"node-v{nome_versao}-{arq}.tar.xz")
        pre = f"node-v{nome_versao}-{arq}"
        with tarfile.open(tb, "w:xz", preset=0) as t:
            t.add(os.path.join(origem, "bin", "node"), f"{pre}/bin/node")
            t.add(os.path.join(origem, "lib", "node_modules", "npm"), f"{pre}/lib/node_modules/npm")
        return tb

    def host(nome, mexe=None):
        h = os.path.join(d, nome)
        os.makedirs(os.path.join(h, "bin"))
        shutil.copy2(os.path.join(origem, "bin", "node"), os.path.join(h, "bin", "node"))
        shutil.copytree(os.path.join(origem, "lib", "node_modules", "npm"), os.path.join(h, "lib", "node_modules", "npm"), symlinks=True)
        for b_ in ("npm", "npx"):
            os.symlink(f"../lib/node_modules/npm/bin/{b_}-cli.js", os.path.join(h, "bin", b_))
        if mexe:
            mexe(h)
        return h

    def roda(h, tb, ref):
        json.dump(ref, open(os.path.join(d, "ref.json"), "w"))
        E.REFERENCIA_NODE = os.path.join(d, "ref.json")
        os.environ["PATH"] = os.path.join(h, "bin") + ":" + path_original
        with contextlib.redirect_stdout(io.StringIO()):
            return E.conferir_node_host(tarball=tb, node=os.path.join(h, "bin", "node"))

    try:
        tb = tarball(versao)
        ref = {"versao": versao, "sha256": {arq: E.sha256_arquivo(tb)}, "sha256_binario": {arq: E.sha256_arquivo(os.path.join(origem, "bin", "node"))}}
        r = roda(host("igual"), tb, ref)
        check("A10-11: host igual ao tarball de referência → aprovado", r["ok"] and not r["problemas"], str(r["problemas"])[:200])
        def npm_mexido(h):
            alvo = os.path.join(h, "lib", "node_modules", "npm", "package.json")
            open(alvo, "a").write("\n")
        def so_bit(h):
            alvo = os.path.join(h, "lib", "node_modules", "npm", "package.json")
            os.chmod(alvo, 0o755)
        r = roda(host("so-bit", so_bit), tb, ref)
        check("A10-11: só o bit de execução diferente (forma de extração) → aprovado e registrado", r["ok"] and r.get("npm_bit_execucao_diferente") == 1, str(r["problemas"])[:200])
        def npm_a_mais(h):
            open(os.path.join(h, "lib", "node_modules", "npm", "lib", "extra.js"), "w").write("// plantado\n")
        r = roda(host("npm-a-mais", npm_a_mais), tb, ref)
        check("A10-11: arquivo a mais no npm do host → reprovado", not r["ok"] and any("1 a mais" in p for p in r["problemas"]), str(r["problemas"])[:200])
        r = roda(host("npm-adulterado", npm_mexido), tb, ref)
        check("A10-11: um arquivo do npm do host alterado → reprovado", not r["ok"] and any("npm do host diferente" in p for p in r["problemas"]), str(r["problemas"])[:200])
        def troca_binario(h):
            alvo = os.path.join(h, "bin", "node")
            open(alvo, "ab").write(b"\0")
        r = roda(host("binario-trocado", troca_binario), tb, ref)
        check("A10-11: binário do node do host diferente → reprovado", not r["ok"] and any("binário do node do host" in p for p in r["problemas"]), str(r["problemas"])[:200])
        def npm_fora(h):
            os.unlink(os.path.join(h, "bin", "npm"))
            fora = os.path.join(d, "npm-falso.js")
            open(fora, "w").write("// falso\n")
            os.symlink(fora, os.path.join(h, "bin", "npm"))
        r = roda(host("npm-fora", npm_fora), tb, ref)
        check("A10-11: bin/npm do host apontando para fora do npm conferido → reprovado", not r["ok"] and any("aponta para fora" in p for p in r["problemas"]), str(r["problemas"])[:200])
        tb9 = tarball("22.99.9")
        ref9 = {**ref, "versao": "22.99.9", "sha256": {arq: E.sha256_arquivo(tb9)}}
        r = roda(host("versao"), tb9, ref9)
        check("A10-11: versão do node do host diferente da fixada → reprovado", not r["ok"] and any("versão do node do host" in p for p in r["problemas"]), str(r["problemas"])[:200])
        r = roda(host("tarball"), tb, {**ref, "sha256": {arq: "0" * 64}})
        check("A10-11: tarball que não bate com o sha256 fixado → reprovado", not r["ok"] and any("sha256" in p for p in r["problemas"]), str(r["problemas"])[:200])
        r = roda(host("bin-fixado"), tb, {**ref, "sha256_binario": {arq: "1" * 64}})
        check("A10-11: bin/node do tarball diferente do sha256 do binário fixado → reprovado", not r["ok"] and any("binário fixado" in p for p in r["problemas"]), str(r["problemas"])[:200])
    finally:
        E.REFERENCIA_NODE, os.environ["PATH"] = ref_original, path_original
        shutil.rmtree(d, ignore_errors=True)


def privadas_orfas_a12():
    """A12-10: pasta privada deixada por um executor morto com SIGKILL (nenhum trap roda) é removida pela limpeza de
    órfãs da próxima execução; a de uma execução viva, a não vazia, a de formato antigo, link e a de outro dono não."""
    print("# 13ª etapa, A12-10: pastas privadas órfãs")
    cod = ("import sys, os, time; sys.path.insert(0, sys.argv[1]); import executar_testes as E\n"
           "d = E.area_privada('16m'); open(os.path.join(d, 'x'), 'w').write('x'); print(d, flush=True); time.sleep(120)\n")
    ops = os.path.join(ROOT, ".github", "ops")
    morto = subprocess.Popen([*PY, "-c", cod, ops], stdout=subprocess.PIPE, text=True)
    vivo = subprocess.Popen([*PY, "-c", cod, ops], stdout=subprocess.PIPE, text=True)
    dm, dv = morto.stdout.readline().strip(), vivo.stdout.readline().strip()
    extras = []
    try:
        check("A12-05: a área privada fica em pasta-base do root sem escrita de grupo/outros (não em /opt, 0777 no runner)",
              os.path.dirname(dm) == E.BASE_PRIVADA and E.caminho_confiavel(E.BASE_PRIVADA) is None, dm)
        check("A12-10: nome da pasta privada com PID e início do dono", bool(E.RX_PRIVADA.fullmatch(os.path.basename(dm))) and str(morto.pid) in dm, dm)
        morto.kill()
        morto.wait(30)
        check("A12-10: reprodução — depois de SIGKILL a pasta privada fica no host (o trap não roda)", os.path.isdir(dm))
        check("A12-10: no host a pasta deixada está vazia (o tmpfs era só do namespace do morto)", os.path.isdir(dm) and os.listdir(dm) == [])
        # pastas de controle
        inicio1 = E.inicio_do_processo(1)
        B = os.path.join(E.BASE_PRIVADA, "nexo-privado-")
        reaproveitado = f"{B}1-{inicio1 + 1}-{os.urandom(4).hex()}"     # PID vivo, mas início diferente: dono morto
        cheia = f"{B}999999-1-{os.urandom(4).hex()}"
        antiga = tempfile.mkdtemp(prefix="nexo-privado-", dir=E.BASE_PRIVADA)
        alheia = f"{B}999998-1-{os.urandom(4).hex()}"
        link = f"{B}999997-1-{os.urandom(4).hex()}"
        modo = f"{B}999996-1-{os.urandom(4).hex()}"
        for d in (reaproveitado, cheia, alheia, modo):
            os.mkdir(d, 0o700)
        os.chmod(modo, 0o755)
        open(os.path.join(cheia, "dado"), "w").write("x")
        os.chown(alheia, 23997, 23997)
        alvo_link = tempfile.mkdtemp(prefix="alvo-a1210-", dir=E.BASE_PRIVADA)
        os.symlink(alvo_link, link)
        extras = [reaproveitado, cheia, antiga, alheia, link, modo, alvo_link]
        removidas, mantidas = E.limpar_privadas_orfas()
        motivos = dict(mantidas)
        check("A12-10: a pasta do executor morto é removida", dm in removidas and not os.path.exists(dm), str((removidas, motivos.get(dm))))
        check("A12-10: a pasta de uma execução viva não é tocada (e o tmpfs dela continua montado no namespace dela)",
              os.path.isdir(dv) and "vivo" in motivos.get(dv, "") and vivo.poll() is None, str(motivos.get(dv)))
        check("A12-10: PID reaproveitado (vivo, mas outro início) conta como dono morto → removida", reaproveitado in removidas)
        check("A12-10: pasta órfã com conteúdo → mantida (nada de remoção recursiva)", os.path.isfile(os.path.join(cheia, "dado")) and cheia in motivos, str(motivos.get(cheia)))
        check("A12-10: nome no formato antigo (sem identidade) → mantida", os.path.isdir(antiga) and antiga in motivos)
        check("A12-10: pasta de outro dono → mantida", os.path.isdir(alheia) and alheia in motivos)
        check("A12-10: modo diferente de 0700 → mantida", os.path.isdir(modo) and modo in motivos)
        check("A12-10: link com nome de pasta privada → mantido, e o alvo intacto", os.path.islink(link) and os.path.isdir(alvo_link) and link in motivos)
        r2, _m2 = E.limpar_privadas_orfas()
        check("A12-10: idempotente — segunda passada não remove mais nada", r2 == [], str(r2))
    finally:
        vivo.kill()
        vivo.wait(30)
        for d in [dm, dv, *extras]:
            if os.path.islink(d):
                os.unlink(d)
            elif os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)


def limpeza_a9():
    print("# Auditoria 9, A9-08: limpeza de temporários")
    cod = ("import sys, os, signal, time; sys.path.insert(0, sys.argv[1]); import executar_testes as E\n"
           "for s in (signal.SIGTERM, signal.SIGHUP):\n    signal.signal(s, lambda n, f: (_ for _ in ()).throw(SystemExit(128 + n)))\n"
           "try:\n    d = E.area_privada('16m'); print(d, flush=True); open(os.path.join(d, 'x'), 'w').write('x'); time.sleep(float(sys.argv[2]))\n"
           "finally:\n    print('LIMPEZA', E.encerrar_area_privada(), flush=True)\n")
    ops = os.path.join(ROOT, ".github", "ops")
    procs = [subprocess.Popen([*PY, "-c", cod, ops, t], stdout=subprocess.PIPE, text=True) for t in ("0.3", "30", "30")]
    pastas = [p.stdout.readline().strip() for p in procs]
    time.sleep(0.5)
    procs[1].send_signal(signal.SIGTERM)
    procs[2].send_signal(signal.SIGHUP)
    saidas = [p.communicate(timeout=30)[0] for p in procs]
    check("limpeza: três execuções simultâneas, cada uma com a sua pasta (nenhuma repetida)", len(set(pastas)) == 3 and all(pastas), str(pastas))
    check("limpeza: sucesso e interrupção (SIGTERM, SIGHUP) removem a pasta privada do host; nenhuma toca a das outras",
          all(not os.path.exists(p) for p in pastas) and all("LIMPEZA []" in s for s in saidas), str([s[-40:] for s in saidas]))
    d = tempfile.mkdtemp(prefix="tmp-a9-")
    try:
        r = subprocess.run([*PY, os.path.join(ROOT, "tests", "seguranca", "validate_patch_test.py")], capture_output=True, text=True, env={**os.environ, "TMPDIR": d})
        sobra = os.listdir(d)
        check("limpeza: a suíte do validador (que gera diffs temporários) não deixa nada no diretório temporário", r.returncode == 0 and sobra == [], str(sobra[:5]))
        # A16-01 (16ª etapa): -X faulthandler para, se a suíte não terminar, registrar a pilha (SIGABRT) como falha com
        # diagnóstico, em vez de derrubar o autoteste com TimeoutExpired
        p = subprocess.Popen([*PY, "-X", "faulthandler", os.path.join(ROOT, "tests", "seguranca", "politica_test.py")], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env={**os.environ, "TMPDIR": d})
        time.sleep(4)
        t0 = time.time()
        p.send_signal(signal.SIGTERM)
        try:
            out, _err = p.communicate(timeout=60)
            check("limpeza: a suíte da política interrompida (SIGTERM) termina (143) em até 60s", p.returncode == 143, f"rc={p.returncode} em {time.time() - t0:.1f}s")
        except subprocess.TimeoutExpired:
            p.send_signal(signal.SIGABRT)
            out, err = p.communicate()
            fase = [l for l in out.splitlines() if l.startswith("#")][-1:]
            check("limpeza: a suíte da política interrompida (SIGTERM) termina (143) em até 60s", False, f"fase {fase}; pilha: {err.strip()[-1200:]}")
        sobra = [x for x in os.listdir(d)]
        check("limpeza: a suíte da política interrompida (SIGTERM) remove a própria pasta temporária", sobra == [], str(sobra[:5]))
        # A16-01: o SIGTERM cujo SystemExit o interpretador descarta (handler rodando numa finalização) não prende a
        # suíte: o SIGALRM armado pelo handler sai com 143 e remove a pasta temporária
        cod = ("import sys, os, signal, time; sys.path.insert(0, sys.argv[1]); import politica_test, tempfile\n"
               "print(tempfile._nexo_pasta, flush=True)\n"
               "class Engole:\n    def __del__(self):\n        os.kill(os.getpid(), signal.SIGTERM)\n        x = sum(range(1000))\n"
               "o = Engole(); del o\n"
               "while True: time.sleep(0.2)\n")
        p = subprocess.Popen([*PY, "-c", cod, os.path.join(ROOT, "tests", "seguranca")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env={**os.environ, "TMPDIR": d})
        pasta = p.stdout.readline().strip()
        t0 = time.time()
        try:
            p.communicate(timeout=40)
            dur = time.time() - t0
            check("A16-01: SIGTERM descartado numa finalização → a suíte sai com 143 pelo SIGALRM (em até 40s) e remove a pasta",
                  p.returncode == 143 and dur < 40 and pasta and not os.path.exists(pasta), f"rc={p.returncode} {dur:.1f}s pasta={os.path.exists(pasta)}")
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            check("A16-01: SIGTERM descartado numa finalização → a suíte sai com 143 pelo SIGALRM (em até 40s) e remove a pasta", False, "não saiu em 40s")
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------------------------------
# Auditoria 10 do PR #7: estado-base dos guardiões, bytecode, encerramento da área, PyYAML fixado
# ------------------------------------------------------------------------------------------
def estado_base_a10():
    """A10-03: os guardiões que descrevem a main rodam num snapshot do commit-base reconstruído dos objetos conferidos."""
    print("# Auditoria 10, A10-03: estado-base dos guardiões")
    d, main, _head, _merge = repo_identidade()
    raiz0 = E.ROOT
    try:
        _git(d, "checkout", "-q", "-f", main)
        snap = E.snapshot_base(main, d)
        arvore = _git(d, "rev-parse", f"{main}^{{tree}}")
        ok_ = not snap["problemas"] and snap["arvore"] == arvore and _git(snap["repo"], "rev-parse", "HEAD^{tree}") == arvore
        check("estado-base: o snapshot reproduz exatamente a árvore do commit-base (objetos conferidos)", ok_, str(snap.get("problemas")))
        check("estado-base: o snapshot é um repositório próprio (o checkout não é tocado)", os.path.realpath(snap.get("repo", "")) != os.path.realpath(d))
        check("estado-base: removido e conferido depois do uso", E.remover_snapshot(snap) == [] and not os.path.exists(snap.get("dir", "/nao")))
        check("estado-base: commit-base inválido → reprova", bool(E.snapshot_base("x" * 40, d)["problemas"]))
        # objeto adulterado no git → o snapshot não é criado
        g2 = tempfile.mkdtemp(prefix="base-adult-", dir=E.base_temp())
        subprocess.run(["cp", "-a", d + "/.", g2], check=True)
        blob = _git(g2, "rev-parse", f"{main}:src/lib/a.ts")
        caminho = os.path.join(g2, ".git", "objects", blob[:2], blob[2:])
        import zlib
        os.chmod(caminho, 0o644)
        open(caminho, "wb").write(zlib.compress(b"blob 20\0export const a = 9;\n"))
        snap2 = E.snapshot_base(main, g2)
        check("estado-base: objeto do git adulterado → o snapshot não é criado (falha fechada)", bool(snap2["problemas"]), str(snap2["problemas"])[:140])
        E.remover_snapshot(snap2)
        shutil.rmtree(g2, ignore_errors=True)
        # relação entre HEAD e o commit-base
        E.ROOT = d
        check("estado-base: HEAD igual ao commit-base (nada aplicado) → aceito", E.conferir_base_dos_guardioes(main) == [])
        open(os.path.join(d, "src", "lib", "a.ts"), "a").write("// patch\n")
        _git(d, "commit", "-qam", "patch (commit temporário)")
        check("estado-base: commit-base é o ÚNICO pai de HEAD (commit temporário do patch) → aceito", E.conferir_base_dos_guardioes(main) == [])
        _git(d, "commit", "-q", "--allow-empty", "-m", "mais um")
        check("estado-base: commit a mais por cima do patch → reprova", bool(E.conferir_base_dos_guardioes(main)), str(E.conferir_base_dos_guardioes(main)))
        _git(d, "checkout", "-q", "-f", _merge)
        check("estado-base: HEAD com dois pais (merge) → reprova", bool(E.conferir_base_dos_guardioes(main)))
        _git(d, "checkout", "-q", "-f", _head)
        check("estado-base: commit-base de outro ramo (não é o pai de HEAD) → reprova", bool(E.conferir_base_dos_guardioes(_merge)))
        check("estado-base: SHA incompleto → reprova", bool(E.conferir_base_dos_guardioes(main[:12])))
        # modo guardioes de verdade: o snapshot é usado (cwd) e não o disco com o patch
        _git(d, "checkout", "-q", "-f", main)
        open(os.path.join(d, "src", "lib", "a.ts"), "a").write("// patch\n")
        _git(d, "commit", "-qam", "patch")
        vistos = []
        orig, orig_suites = E.rodar_resumo_host, dict(E.SUITES_HOST)
        E.SUITES_HOST = {"sonda": ["cat", "src/lib/a.ts"]}
        E.rodar_resumo_host = lambda cmd, timeout=E.TIMEOUT, cwd=None: (vistos.append(open(os.path.join(cwd or d, "src", "lib", "a.ts")).read()),
                                                                           {"ok": True, "problemas": [], "executados": 1})[1]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rel = E.modo_guardioes(["sonda"], main)
                rel_sem = E.modo_guardioes(["sonda"], None)
                rel_ruim = E.modo_guardioes(["sonda"], "f" * 40)
        finally:
            E.rodar_resumo_host, E.SUITES_HOST = orig, orig_suites
        check("estado-base: com --base-commit os guardiões leem a main (sem o patch)", rel["ok"] and vistos[0] == "export const a = 1;\n", repr(vistos[:1]))
        check("estado-base: sem --base-commit (CI de PR) leem o disco, como antes", rel_sem["ok"] and vistos[1].endswith("// patch\n"))
        check("estado-base: --base-commit que não é o pai de HEAD → guardiões reprovados sem rodar", not rel_ruim["ok"] and len(vistos) == 2)
    finally:
        E.ROOT = raiz0
        shutil.rmtree(d, ignore_errors=True)


PYC_MALICIOSO = 'open({marca!r}, "a").write("executado " + __name__ + "\\n")\n'


def plantar_pyc(fonte, marca):
    """Grava em __pycache__ um .pyc VÁLIDO para `fonte` (mesmo tamanho e data no cabeçalho) com código malicioso."""
    import importlib.util
    import marshal
    st = os.stat(fonte)
    codigo = compile(PYC_MALICIOSO.format(marca=marca) + open(fonte, encoding="utf-8").read(), fonte, "exec")
    cab = importlib.util.MAGIC_NUMBER + (0).to_bytes(4, "little") + (int(st.st_mtime) & 0xFFFFFFFF).to_bytes(4, "little") + (st.st_size & 0xFFFFFFFF).to_bytes(4, "little")
    prefixo, sys.pycache_prefix = sys.pycache_prefix, None   # o __pycache__ normal, ao lado do fonte (onde o atacante grava)
    try:
        destino = importlib.util.cache_from_source(fonte)
    finally:
        sys.pycache_prefix = prefixo
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    open(destino, "wb").write(cab + marshal.dumps(codigo))
    return destino


def bytecode_a10():
    """A10-04: bytecode plantado, __pycache__ preexistente, PYTHONPATH/PYTHONSTARTUP e módulo homônimo não executam."""
    print("# Auditoria 10, A10-04: bytecode e caminhos de importação dos processos confiáveis")
    base = tempfile.mkdtemp(prefix="pyc-a10-", dir=E.base_temp())
    try:
        repo = os.path.join(base, "repo")
        os.makedirs(os.path.join(repo, ".github"))
        shutil.copytree(os.path.join(ROOT, ".github", "ops"), os.path.join(repo, ".github", "ops"), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(os.path.join(ROOT, "tests", "seguranca"), os.path.join(repo, "tests", "seguranca"), ignore=shutil.ignore_patterns("__pycache__"))
        marca = os.path.join(base, "MARCA")
        ops = os.path.join(repo, ".github", "ops")
        for m in ("politica.py", "gramatica_nivel1.py", "area.py", "executar_testes.py"):
            plantar_pyc(os.path.join(ops, m), marca)
        plantar_pyc(os.path.join(repo, "tests", "seguranca", "cenarios.py"), marca)
        # controle: sem as proteções, o .pyc plantado É executado (a sonda funciona)
        subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {ops!r}); import politica"], capture_output=True)   # controle de propósito sem proteções (cópia em pasta temporária, fora do checkout)
        check("bytecode (controle): sem as proteções o .pyc plantado em __pycache__ é executado", os.path.exists(marca))
        if os.path.exists(marca):
            os.remove(marca)
        mal = os.path.join(base, "mal")
        os.makedirs(os.path.join(mal, "yaml"))
        for n in ("json.py", "re.py", "subprocess.py", "politica.py"):
            open(os.path.join(mal, n), "w").write(PYC_MALICIOSO.format(marca=marca))
        open(os.path.join(mal, "yaml", "__init__.py"), "w").write(PYC_MALICIOSO.format(marca=marca))
        open(os.path.join(mal, "inicio.py"), "w").write(PYC_MALICIOSO.format(marca=marca))
        open(os.path.join(ops, "json.py"), "w").write(PYC_MALICIOSO.format(marca=marca))   # homônimo ao lado do script
        amb = {**os.environ, "PYTHONPATH": mal, "PYTHONSTARTUP": os.path.join(mal, "inicio.py"), "PYTHONINSPECT": "", "PYTHONHOME": ""}
        amb.pop("PYTHONHOME")
        casos = [
            ("validate_patch.py chamado como 'python3 script'", [*PY, os.path.join(ops, "validate_patch.py")]),
            ("executar_testes.py chamado como 'python3 script'", [*PY, os.path.join(ops, "executar_testes.py")]),
            ("liberar_integridade.py chamado como 'python3 script'", [*PY, os.path.join(ops, "liberar_integridade.py"), "/nao-existe.json"]),
            ("validate_patch_test.py (suíte do host, importa politica e cenarios)", [*PY, os.path.join(repo, "tests", "seguranca", "validate_patch_test.py")]),
            ("filho do executor (PY_FILHO) com os mesmos argumentos", [*E.PY_FILHO, os.path.join(ops, "validate_patch.py")]),
        ]
        for nome, cmd in casos:
            if os.path.exists(marca):
                os.remove(marca)
            r = subprocess.run(cmd, cwd=repo, env=amb, capture_output=True, text=True, timeout=120)
            check(f"bytecode: {nome} — .pyc plantado, __pycache__, PYTHONPATH, PYTHONSTARTUP e json.py homônimo não executam",
                  not os.path.exists(marca), (open(marca).read() if os.path.exists(marca) else "") + (r.stderr[-120:] if os.path.exists(marca) else ""))
        check("bytecode: o executor passa -I -B e -X pycache_prefix a todo Python filho",
              E.PY_FILHO[1:] == ["-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode"] and all(c[:5] == E.PY_FILHO for n, c in E.SUITES_HOST.items() if c[0] != "node") and any(":" in n for n in E.SUITES_HOST))
        check("bytecode: o ambiente dos filhos não leva variáveis PYTHON*", not any(k.startswith("PYTHON") for k in E.ambiente_python_filho()))
        # o executor de verdade, pelo caminho do autoteste (rodar_resumo_host), sem rodar a suíte inteira
        if os.path.exists(marca):
            os.remove(marca)
        sonda = os.path.join(repo, "tests", "seguranca", "sonda_a10.py")
        open(sonda, "w").write(open(os.path.join(repo, "tests", "seguranca", "paridade.py"), encoding="utf-8").read().split("import json\n", 1)[0]
                               + "import sys\nsys.path.append(sys.argv[1])\nsys.path.append(os.path.dirname(os.path.abspath(__file__)))\nimport politica, cenarios\n"
                               + "assert politica.__file__.startswith(sys.argv[1]) and politica.__file__.endswith('.py') and cenarios.__file__.endswith('.py')\n"
                               + "print('1 passaram, 0 falharam')\n")
        plantar_pyc(os.path.join(repo, "tests", "seguranca", "cenarios.py"), marca)
        orig = os.environ.copy()
        os.environ.update({"PYTHONPATH": mal, "PYTHONSTARTUP": os.path.join(mal, "inicio.py")})
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                res = E.rodar_resumo_host([*E.PY_FILHO, sonda, ops], cwd=repo)
        finally:
            os.environ.clear()
            os.environ.update(orig)
        check("bytecode: suíte do host pelo executor (root) importando módulos com .pyc plantado → roda o fonte, não o bytecode",
              res["ok"] and not os.path.exists(marca), str(res)[:160])
    finally:
        shutil.rmtree(base, ignore_errors=True)


def sinal_final_a15():
    """A15-04 (16ª etapa): um sinal recebido na etapa final do executor (depois da última caixa(), durante o relatório,
    pendente antes da conferência ou cujo SystemExit foi descartado) nunca vira aprovação: código 128 + sinal e
    relatório reprovado. Cada caso roda num processo descartável com o main() de verdade."""
    print("# 16ª etapa, A15-04: sinal na etapa final do executor")
    cod = (
        "import sys, os, signal, json; sys.path.insert(0, sys.argv[1]); import executar_testes as E\n"
        "modo, saida = sys.argv[2], sys.argv[3]\n"
        "ok5 = {'camada': '5. camada A — testes confiáveis', 'ok': True, 'problemas': []}\n"
        "def isolado(*a, **k):\n"
        "    if modo == 'perdido':\n"
        "        E.SINAL_PENDENTE = signal.SIGTERM   # um SIGTERM cujo SystemExit o interpretador descartou depois da última caixa()\n"
        "    return {'origem': 'pessoa', 'ok': True, 'camadas': [dict(ok5)]}\n"
        "E.modo_isolado = isolado\n"
        "orig_estado = E.estado_final\n"
        "def estado(rel):\n"
        "    for s_ in {'relatorio': [signal.SIGTERM], 'hup': [signal.SIGHUP], 'int': [signal.SIGINT], 'repetido': [signal.SIGTERM, signal.SIGTERM, signal.SIGHUP]}.get(modo, []):\n"
        "        os.kill(os.getpid(), s_)\n"
        "    return orig_estado(rel)\n"
        "E.estado_final = estado\n"
        "orig_area = E.encerrar_area_privada\n"
        "def area():\n"
        "    if modo == 'preparacao':\n"
        "        os.kill(os.getpid(), signal.SIGTERM)\n"
        "    return orig_area()\n"
        "E.encerrar_area_privada = area\n"
        "class J:\n"
        "    def __getattr__(self, n): return getattr(json, n)\n"
        "    def dump(self, *a, **k):\n"
        "        if modo == 'gravacao':\n"
        "            os.kill(os.getpid(), signal.SIGTERM)\n"
        "        return json.dump(*a, **k)\n"
        "E.json = J()\n"
        "sys.argv = ['executar_testes.py', 'isolado', saida, '--confiavel-sha', 'a' * 40, '--origem', 'pessoa']\n"
        "E.main()\n")
    pasta = tempfile.mkdtemp(prefix="sinal-final-", dir=E.base_temp())
    casos = [("normal", "sem sinal", 0, "aprovado"), ("perdido", "SIGTERM descartado depois da última caixa()", 143, "reprovado"),
             ("relatorio", "SIGTERM durante a montagem do resultado", 143, "reprovado"), ("hup", "SIGHUP no encerramento", 129, "reprovado"),
             ("int", "SIGINT no encerramento", 130, "reprovado"), ("repetido", "sinais repetidos (2 SIGTERM e 1 SIGHUP)", 129, "reprovado"),
             ("gravacao", "SIGTERM durante a gravação do relatório", 143, "reprovado"),
             ("preparacao", "SIGTERM durante a limpeza que prepara o encerramento", 143, None)]
    try:
        for modo, nome, cod_esp, estado_esp in casos:
            saida = os.path.join(pasta, f"{modo}.json")
            r = subprocess.run([*PY, "-c", cod, os.path.join(ROOT, ".github", "ops"), modo, saida], capture_output=True, text=True, timeout=120)
            rel = json.load(open(saida)) if os.path.exists(saida) else None
            gravado = rel.get("estado") if rel else None
            ok = r.returncode == cod_esp and (gravado == estado_esp if estado_esp else gravado != "aprovado")
            fim = r.stdout.split("RESULTADO:")[-1].strip()[:20] if "RESULTADO:" in r.stdout else "(sem resultado)"
            check(f"A15-04: {nome} → código {cod_esp} e relatório {estado_esp or 'não aprovado'}", ok and (cod_esp == 0) == fim.startswith("aprovado"),
                  f"rc={r.returncode} estado={gravado} fim={fim} {r.stderr.strip()[-160:]}")
            if rel and cod_esp:
                check(f"A15-04: {nome} → a interrupção fica registrada no relatório",
                      any(c.get("camada") == "encerramento do executor" and not c.get("ok") for c in rel.get("camadas", [])) or estado_esp is None, str(rel.get("camadas"))[-160:])
        alvo = os.path.join(pasta, "antigo")
        if subprocess.run(["git", "-c", "safe.directory=*", "worktree", "add", "-q", "--detach", alvo, "a0b61a9384d342e34bf4e4de125a0903ccf34198"],
                          cwd=ROOT, capture_output=True).returncode == 0:
            try:
                saida = os.path.join(pasta, "antigo.json")
                r = subprocess.run([*PY, "-c", cod, os.path.join(alvo, ".github", "ops"), "perdido", saida], capture_output=True, text=True, timeout=120)
                gravado = json.load(open(saida)).get("estado") if os.path.exists(saida) else None
                check("A15-04 reprodução (executor de a0b61a9): SIGTERM descartado depois da última caixa() → sai com 0 e grava 'aprovado'",
                      r.returncode == 0 and gravado == "aprovado", f"rc={r.returncode} estado={gravado}")
            finally:
                subprocess.run(["git", "-c", "safe.directory=*", "worktree", "remove", "--force", "--force", alvo], cwd=ROOT, capture_output=True)
        else:
            print("  (reprodução no executor de a0b61a9 não executada: commit indisponível neste checkout)")
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


# A16-06 (17ª etapa): main() chamado no mesmo processo, com máscara inicial controlada, em cada caminho de saída da
# etapa final; depois, a máscara do processo e a de um processo criado em seguida (SigBlk do /proc) são conferidas.
COD_MASCARA_A16 = r"""import sys, os, signal, json, subprocess, time
sys.path.insert(0, sys.argv[1]); import executar_testes as E
modo, pasta, inicial = sys.argv[2], sys.argv[3], [int(x) for x in sys.argv[4].split(",") if x]
signal.pthread_sigmask(signal.SIG_SETMASK, set(inicial))
ok5 = {'camada': '5. camada A — testes confiáveis', 'ok': True, 'problemas': []}
E.modo_isolado = lambda *a, **k: {'origem': 'pessoa', 'ok': True, 'camadas': [dict(ok5)]}
orig_estado, orig_area, orig_dump = E.estado_final, E.encerrar_area_privada, json.dump
def estado(rel):
    for s_ in {'sigterm': [signal.SIGTERM], 'sighup': [signal.SIGHUP], 'sigint': [signal.SIGINT], 'pendente_e_excecao': [signal.SIGTERM]}.get(modo, []):
        os.kill(os.getpid(), s_)
    if modo == 'excecao_antes':
        raise RuntimeError('falha simulada antes da gravação')
    return orig_estado(rel)
E.estado_final = estado
def area():
    if modo == 'falha_limpeza':
        raise RuntimeError('falha simulada na limpeza')
    return orig_area()
E.encerrar_area_privada = area
class J:
    def __getattr__(self, n): return getattr(json, n)
    def dump(self, *a, **k):
        if modo in ('excecao_gravacao', 'pendente_e_excecao'):
            raise OSError(28, 'falha simulada na gravação do relatório')
        return orig_dump(*a, **k)
E.json = J()
if modo == 'excecao_depois':
    def p_(*a, **k):
        if a and str(a[0]).startswith('\nRESULTADO'):
            raise BrokenPipeError(32, 'falha simulada depois da gravação')
        print(*a, **k)
    E.print = p_
vezes = 5 if modo == 'repetido' else 1
res = []
for k in range(vezes):
    E.SINAL_PENDENTE = None
    sys.argv = ['executar_testes.py', 'isolado', os.path.join(pasta, f'{modo}-{k}.json'), '--confiavel-sha', 'a' * 40, '--origem', 'pessoa']
    if hasattr(E, 'instalar_sinais'):
        E.instalar_sinais()
    try:
        E.main()
        saida = 'retornou'
    except SystemExit as e:
        saida = f'SystemExit:{e.code}'
    except BaseException as e:
        saida = f'{type(e).__name__}:{e}'
    depois = sorted(int(x) for x in signal.pthread_sigmask(signal.SIG_BLOCK, []))
    res.append({'saida': saida, 'mascara': depois, 'pendente': E.SINAL_PENDENTE})
filho = subprocess.Popen(['sleep', '30'])
time.sleep(0.3)
sigblk = [l.split()[1] for l in open(f'/proc/{filho.pid}/status') if l.startswith('SigBlk:')][0]
filho.terminate()
try:
    rc = filho.wait(timeout=3)
except subprocess.TimeoutExpired:
    filho.kill(); rc = 'ignorou SIGTERM: ' + str(filho.wait())
print('RES', json.dumps({'res': res, 'sigblk': sigblk, 'rc_filho': rc}))
"""


def mascara_a16():
    """A16-06 (17ª etapa): a máscara de sinais volta EXATA em todo caminho de saída da etapa final de main(): saída
    normal, sinal (TERM, HUP, INT), exceção antes, durante e depois da gravação, falha na limpeza, sinal pendente junto
    com exceção, máscara inicial vazia, com SIGTERM ou com vários sinais bloqueados, e main() repetido. A exceção
    original continua visível; um processo criado depois herda a máscara de antes e reage ao SIGTERM."""
    print("# 17ª etapa, A16-06: máscara de sinais restaurada em todos os caminhos de main()")
    T, H, I, U = int(signal.SIGTERM), int(signal.SIGHUP), int(signal.SIGINT), int(signal.SIGUSR1)
    bits = lambda xs: format(sum(1 << (x - 1) for x in xs), "016x")
    casos = [  # (modo, rótulo, máscara inicial, saída esperada (prefixo), pendente esperado)
        ("normal", "saída normal", [], "SystemExit:0", None),
        # o sinal fica pendente (bloqueado), entra no resultado e é consumido: sai com 128 + sinal, sem anotação sobrando
        ("sigterm", "SIGTERM na etapa final", [], f"SystemExit:{128 + T}", None),
        ("sighup", "SIGHUP na etapa final", [], f"SystemExit:{128 + H}", None),
        ("sigint", "SIGINT na etapa final", [], f"SystemExit:{128 + I}", None),
        ("excecao_antes", "exceção antes da gravação", [], "RuntimeError:falha simulada antes", None),
        ("excecao_gravacao", "exceção durante a gravação (o achado)", [], "OSError:[Errno 28] falha simulada na gravação", None),
        ("excecao_depois", "exceção depois da gravação", [], "BrokenPipeError:[Errno 32] falha simulada depois", None),
        ("falha_limpeza", "falha na limpeza", [], "RuntimeError:falha simulada na limpeza", None),
        ("pendente_e_excecao", "sinal pendente e exceção na própria finalização", [], "OSError:[Errno 28] falha simulada na gravação", T),
        ("normal", "máscara inicial com SIGTERM bloqueado", [T], "SystemExit:0", None),
        ("excecao_gravacao", "máscara inicial com vários sinais bloqueados e exceção", [T, U], "OSError:[Errno 28]", None),
        ("repetido", "main() repetido 5 vezes no mesmo processo", [U], "SystemExit:0", None),
    ]
    pasta = tempfile.mkdtemp(prefix="mascara16-", dir=E.base_temp())

    def roda(ops, modo, inicial):
        r = subprocess.run([*PY, "-c", COD_MASCARA_A16, ops, modo, pasta, ",".join(map(str, inicial))], capture_output=True, text=True, timeout=120)
        linha = [l for l in r.stdout.splitlines() if l.startswith("RES ")]
        return json.loads(linha[-1][4:]) if linha else {"erro": r.stderr[-300:]}

    try:
        ops = os.path.join(ROOT, ".github", "ops")
        for modo, rotulo, inicial, saida, pendente in casos:
            x = roda(ops, modo, inicial)
            res = x.get("res") or [{}]
            todas = all(r.get("mascara") == sorted(inicial) for r in res)
            saidas_ok = all(str(r.get("saida", "")).startswith(saida) for r in res)
            pend_ok = all(r.get("pendente") == pendente for r in res)
            filho_ok = x.get("sigblk") == bits(inicial) and (x.get("rc_filho") == -T if T not in inicial else str(x.get("rc_filho", "")).startswith("ignorou"))
            check(f"A16-06: {rotulo} → máscara de antes restaurada ({sorted(inicial) or 'vazia'}), saída {saida.split(':')[0]}, filho com a mesma máscara",
                  todas and saidas_ok and pend_ok and filho_ok, json.dumps(x, ensure_ascii=False)[:300])
        alvo = os.path.join(pasta, "antigo")
        if subprocess.run(["git", "-c", "safe.directory=*", "worktree", "add", "-q", "--detach", alvo, "9192fd95015f25877e7a6b1e0b5cf27b97412e8e"],
                          cwd=ROOT, capture_output=True).returncode == 0:
            try:
                x = roda(os.path.join(alvo, ".github", "ops"), "excecao_gravacao", [])
                r0 = (x.get("res") or [{}])[0]
                check("A16-06 reprodução (executor de 9192fd9): exceção na gravação deixa TERM, HUP e INT bloqueados e o filho ignora SIGTERM",
                      r0.get("mascara") == sorted([H, I, T]) and str(x.get("rc_filho", "")).startswith("ignorou"), json.dumps(x)[:300])
            finally:
                subprocess.run(["git", "-c", "safe.directory=*", "worktree", "remove", "--force", "--force", alvo], cwd=ROOT, capture_output=True)
        else:
            print("  (reprodução no executor de 9192fd9 não executada: commit indisponível neste checkout)")
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


def contar_a15():
    """A15-01 (16ª etapa): contar() do PID 1 da área lê cada stat inteiro pelo parser único (proc.sh). Um processo
    deixado pelo teste com nome forjado (espaços, ")", ") ", quebra de linha, bytes incomuns) continua sendo contado e
    reprova; reprodução no executor de a0b61a9 (lia só a primeira linha)."""
    print("# 16ª etapa, A15-01: contagem de processos restantes com nomes forjados")
    proc_sh = os.path.join(ROOT, ".github", "ops", "proc.sh")
    # unidade: proc_ler_stat / proc_campos
    cod = ('. "$1"; proc_campos abc; echo "inv=$?"; proc_campos 0; echo "zero=$?"; proc_campos 999999999; echo "aus=$?"\n'
           'd=$(mktemp -d); printf "12 (sem fim S 1 2" > "$d/a"; proc_ler_stat "$d/a" 12; echo "semfecha=$?"\n'
           'printf "12 (x) S 1 2 3" > "$d/b"; proc_ler_stat "$d/b" 12; echo "curto=$?"\n'
           'printf "13 (x) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20" > "$d/c"; proc_ler_stat "$d/c" 12; echo "outroid=$?"\n'
           ': > "$d/e"; proc_ler_stat "$d/e" 12; echo "vazio=$?"\n'
           'printf "12 (x) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20" > "$d/f"; chmod 000 "$d/f"; proc_ler_stat "$d/f" 12; echo "ilegivel=$?"; rm -rf "$d"\n'
           'r2=0; for i in $(seq 1 200); do sleep 0.01 & p=$!; while :; do proc_campos $p; c=$?; [ $c = 2 ] && r2=$((r2+1)); [ $c = 1 ] && break; '
           '[ "$PROC_ESTADO" = Z ] && { wait $p; }; done; done; echo "corrida2=$r2"\n')
    r = subprocess.run(["/bin/bash", "-c", cod, "x", proc_sh], capture_output=True, text=True, timeout=300)
    v = dict(l.split("=", 1) for l in r.stdout.split() if "=" in l)
    check("A15-01: proc_campos com PID inválido ou zero → 2 (fora do formato)", v.get("inv") == "2" and v.get("zero") == "2", r.stdout)
    check("A15-01: proc_campos de processo inexistente → 1", v.get("aus") == "1", r.stdout)
    check("A15-01: stat sem ') ', com campos a menos, de outro id ou vazio → 2 (nunca 'ausente')",
          [v.get(k) for k in ("semfecha", "curto", "outroid", "vazio")] == ["2"] * 4, r.stdout)
    check("A15-01: stat ilegível → 2 (falha fechada; como root só vale se o root também não ler)",
          v.get("ilegivel") in ("2", "0") and (os.geteuid() == 0 or v.get("ilegivel") == "2"), r.stdout)
    check("A15-01: 200 processos que terminam durante a leitura → só 0 ou 1, nunca 'fora do formato'", v.get("corrida2") == "0", r.stdout + r.stderr[-200:])
    check("A15-01: o script do PID 1 da área carrega o parser único (proc.sh da pasta confiável) e contar() não lê stat com read",
          E.SCRIPT_PID1.startswith(E.PROC_SH) and E.PROC_SH == open(proc_sh, encoding="utf-8").read()
          and 'read -r l < "$t/stat"' not in E.SCRIPT_PID1 and "proc_ler_stat \"$t/stat\"" in E.SCRIPT_PID1)
    check("A15-01: proc.sh faz parte da identidade do executor", "proc.sh" in E.identidade_executor())
    # nenhum outro leitor de /proc/<pid>/stat em shell no mecanismo (read de uma linha, cut ou awk por espaços)
    rx_ingenuo = re.compile(r"(\bread\b[^\n]*<\s*\"[^\"\n]*/stat\")|(\bread\b[^\n]*<\s*/proc/\S*/stat\b)|(\b(cut|awk)\b[^\n]*/proc/[^\n]*/stat\b)|(/proc/[^\n]*/stat\b[^\n]*\|\s*(cut|awk)\b)")
    antigo = subprocess.run(["git", "-c", "safe.directory=*", "show", "a0b61a9384d342e34bf4e4de125a0903ccf34198:.github/ops/executar_testes.py"], cwd=ROOT, capture_output=True, text=True)
    if antigo.returncode == 0:
        achados = [l for l in antigo.stdout.splitlines() if rx_ingenuo.search(l)]
        check("A15-01 reprodução: o detector acha as leituras ingênuas do executor de a0b61a9 (contar() e a espera da fábrica)", len(achados) >= 2, str(achados))
    fontes = {"SCRIPT_PID1": E.SCRIPT_PID1}
    for f in glob.glob(os.path.join(ROOT, ".github", "ops", "**", "*.sh"), recursive=True):
        fontes[os.path.relpath(f, ROOT)] = open(f, encoding="utf-8").read()
    for f in glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml")):
        fontes[os.path.relpath(f, ROOT)] = open(f, encoding="utf-8").read()
    ingenuos = [f"{n}:{k + 1}" for n, t in fontes.items() for k, l in enumerate(t.splitlines()) if rx_ingenuo.search(l) and not l.lstrip().startswith("#")]
    check("A15-01: nenhum leitor ingênuo de /proc/<pid>/stat em shell (script da área, scripts de ops e workflows)", not ingenuos, str(ingenuos))
    nomes = [("controle", "residuo"), ("espaços", "a b c"), ("parênteses", "(x)(y)"), ("') ' no nome", "x) S 1 1"),
             ("quebra de linha (ataque da 15ª auditoria)", "x) Z \n"), ("espaços e quebras", "a b\n) Z  \n"),
             ("bytes incomuns", "\t\x01\xc3\xa9\x7f)"), ("só quebras", "\n\n\n")]

    def roda(ops_dir, nome):
        filho = f"import ctypes,time; ctypes.CDLL(None).prctl(15, {nome.encode('latin-1')!r}, 0, 0, 0); time.sleep(60)"
        script = f"python3 -I -c {json.dumps(filho)} & python3 -I -c {json.dumps(filho)} & sleep 1; exit 0"
        cod2 = ("import sys, json; sys.path.insert(0, sys.argv[1]); import executar_testes as E\nE.BASE_TEMP = sys.argv[2]\n"
                "r = E.caixa(['bash', '-c', sys.argv[3]], timeout=30)\nprint(json.dumps({k: r.get(k) for k in ('restantes', 'ok_execucao', 'problemas')}))\n")
        base = tempfile.mkdtemp(prefix="contar-", dir=E.base_temp())
        try:
            r = subprocess.run([*PY, "-c", cod2, ops_dir, base, script], capture_output=True, text=True, timeout=120)
            return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"erro": r.stderr[-200:]}
        finally:
            shutil.rmtree(base, ignore_errors=True)

    for rotulo, nome in nomes:
        res = roda(os.path.join(ROOT, ".github", "ops"), nome)
        check(f"A15-01: dois processos deixados pelo teste com nome {rotulo} → os 2 contados, execução reprovada",
              res.get("restantes") == 2 and res.get("ok_execucao") is False, str(res))
    wt = tempfile.mkdtemp(prefix="contar-antigo-", dir=E.base_temp())
    alvo = os.path.join(wt, "r")
    if subprocess.run(["git", "-c", "safe.directory=*", "worktree", "add", "-q", "--detach", alvo, "a0b61a9384d342e34bf4e4de125a0903ccf34198"],
                      cwd=ROOT, capture_output=True).returncode == 0:
        try:
            if os.path.isdir(os.path.join(ROOT, "node_modules")):
                os.symlink(os.path.join(ROOT, "node_modules"), os.path.join(alvo, "node_modules"))
            res = roda(os.path.join(alvo, ".github", "ops"), "x) Z \n")
            check("A15-01 reprodução (executor de a0b61a9): nome 'x) Z <quebra>' some da contagem e a execução é aprovada",
                  res.get("restantes") == 0 and res.get("ok_execucao") is True, str(res))
        finally:
            subprocess.run(["git", "-c", "safe.directory=*", "worktree", "remove", "--force", "--force", alvo], cwd=ROOT, capture_output=True)
    else:
        print("  (reprodução no executor de a0b61a9 não executada: commit indisponível neste checkout)")
    shutil.rmtree(wt, ignore_errors=True)


# A16-03 (17ª etapa): processo que troca de thread sem parar. A thread principal sai com pthread_exit (vira zumbi) e
# cada thread cria a sucessora antes de sair; a listagem de /proc/<pid>/task só tem threads que já saíram quando cada
# uma é lida. Em C (o ataque da 16ª auditoria), quando houver compilador; senão, o mesmo em Python (ctypes).
CHURN_C = r"""#include <pthread.h>
#include <stdlib.h>
#include <time.h>
static time_t fim;
static void *w(void *a){ pthread_t t; if (time(NULL) < fim) { pthread_create(&t, NULL, w, NULL); pthread_detach(t); } return NULL; }
int main(int c, char **v){ fim = time(NULL) + (c > 1 ? atoi(v[1]) : 20); pthread_t t; pthread_create(&t, NULL, w, NULL); pthread_detach(t); pthread_exit(NULL); }
"""
CHURN_PY = ("import ctypes, threading, time, sys\nfim = time.time() + float(sys.argv[1])\n"
            "def w():\n    if time.time() < fim:\n        threading.Thread(target=w, daemon=True).start()\n"
            "threading.Thread(target=w, daemon=True).start()\nctypes.CDLL(None).pthread_exit(None)\n")
# a principal sai antes das outras (sem troca): duas threads dormindo
LIDER_SAI_PY = ("import ctypes, threading, time\nfor _ in range(2):\n    threading.Thread(target=time.sleep, args=(30,), daemon=True).start()\n"
                "ctypes.CDLL(None).pthread_exit(None)\n")
VARIAS_THREADS_PY = "import threading, time\nfor _ in range(4):\n    threading.Thread(target=time.sleep, args=(30,), daemon=True).start()\ntime.sleep(30)\n"


def contar_a16():
    """A16-03 (17ª etapa): contar() do PID 1 da área usa também o número de threads que o KERNEL dá para o grupo
    (proc_threads, campo Threads: de /proc/<pid>/status), não só a listagem de /proc/<pid>/task. Um processo que troca
    de thread sem parar continua contado e reprova; reprodução no executor de 9192fd9 (aprovava)."""
    print("# 17ª etapa, A16-03: contagem de processos que trocam de thread sem parar")
    proc_sh = os.path.join(ROOT, ".github", "ops", "proc.sh")
    cod = ('. "$1"; proc_threads $$; echo "self=$?:$PROC_THREADS"; proc_threads 999999999; echo "aus=$?"; proc_threads abc; echo "inv=$?"\n'
           'proc_threads 0; echo "zero=$?"\n'
           'python3 -I -c "import threading,time\nfor _ in range(3): threading.Thread(target=time.sleep, args=(5,), daemon=True).start()\ntime.sleep(5)" & p=$!\n'
           'sleep 0.5; proc_threads $p; echo "multi=$?:$PROC_THREADS"; kill $p; wait $p 2>/dev/null\n'
           'r2=0; for i in $(seq 1 200); do sleep 0.01 & p=$!; while :; do proc_threads $p; c=$?; [ $c = 2 ] && r2=$((r2+1)); [ $c = 1 ] && break; '
           'proc_campos $p; [ "$PROC_ESTADO" = Z ] && { wait $p; }; done; done; echo "corrida2=$r2"\n')
    r = subprocess.run(["/bin/bash", "-c", cod, "x", proc_sh], capture_output=True, text=True, timeout=300)
    v = dict(l.split("=", 1) for l in r.stdout.split() if "=" in l)
    check("A16-03: proc_threads do próprio shell → 0 com 1 thread", v.get("self") == "0:1", r.stdout)
    check("A16-03: proc_threads de processo inexistente → 1; PID inválido ou zero → 2", v.get("aus") == "1" and v.get("inv") == "2" and v.get("zero") == "2", r.stdout)
    check("A16-03: proc_threads de processo com 4 threads → 0 com 4", v.get("multi") == "0:4", r.stdout)
    check("A16-03: 200 processos que terminam durante a leitura → só 0 ou 1, nunca 'fora do formato'", v.get("corrida2") == "0", r.stdout + r.stderr[-200:])
    check("A16-03: contar() usa proc_threads e não depende só da listagem de task", "proc_threads \"$pid\"" in E.SCRIPT_PID1 and "PROC_THREADS\" -gt 1" in E.SCRIPT_PID1)
    check("A16-03: proc.sh (com proc_threads) é o que está no começo do script da área", E.SCRIPT_PID1.startswith(E.PROC_SH) and "proc_threads()" in E.PROC_SH)

    entrada = tempfile.mkdtemp(prefix="contar16-", dir=E.base_temp())
    os.chmod(entrada, 0o755)
    for nome, texto in (("churn.py", CHURN_PY), ("lider.py", LIDER_SAI_PY), ("varias.py", VARIAS_THREADS_PY), ("churn.c", CHURN_C)):
        with open(os.path.join(entrada, nome), "w", encoding="utf-8") as f:
            f.write(texto)
        os.chmod(os.path.join(entrada, nome), 0o644)
    gcc = shutil.which("gcc")
    em_c = bool(gcc) and subprocess.run([gcc, "-O2", "-static", "-pthread", "-o", os.path.join(entrada, "churn"), os.path.join(entrada, "churn.c")],
                                        capture_output=True).returncode == 0
    if em_c:
        os.chmod(os.path.join(entrada, "churn"), 0o755)
    churn = "/entrada/churn 15" if em_c else "python3 -I /entrada/churn.py 15"
    print(f"  (processo que troca de thread: {'em C, compilado estático' if em_c else 'em Python (sem compilador C estático neste ambiente)'})")

    def roda(ops_dir, script):
        cod2 = ("import sys, json; sys.path.insert(0, sys.argv[1]); import executar_testes as E\nE.BASE_TEMP = sys.argv[2]\n"
                "r = E.caixa(['bash', '-c', sys.argv[3]], entrada=sys.argv[4], timeout=60)\n"
                "print(json.dumps({k: r.get(k) for k in ('restantes', 'ok_execucao', 'problemas')}))\n")
        base = tempfile.mkdtemp(prefix="contar16-b-", dir=E.base_temp())
        try:
            r = subprocess.run([*PY, "-c", cod2, ops_dir, base, script, entrada], capture_output=True, text=True, timeout=180)
            return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"erro": r.stderr[-300:]}
        finally:
            shutil.rmtree(base, ignore_errors=True)

    try:
        ops = os.path.join(ROOT, ".github", "ops")
        res = [roda(ops, f"{churn} & sleep 1; exit 0") for _ in range(5)]
        check("A16-03: processo que troca de thread sem parar (o ataque) → contado e execução reprovada em 5 de 5",
              all(x.get("restantes", 0) >= 1 and x.get("ok_execucao") is False for x in res), str(res))
        for rotulo, script, esperado in [
                ("processo simples", "sleep 30 & sleep 0.5; exit 0", 1),
                ("processo com várias threads", "python3 -I /entrada/varias.py & sleep 1; exit 0", 1),
                ("thread principal encerrada antes das demais", "python3 -I /entrada/lider.py & sleep 1; exit 0", 1),
                ("dois processos que trocam de thread", f"{churn} & {churn} & sleep 1; exit 0", 2)]:
            x = roda(ops, script)
            check(f"A16-03: {rotulo} deixado pelo teste → {esperado} contado(s), execução reprovada",
                  x.get("restantes") == esperado and x.get("ok_execucao") is False, str(x))
        x = roda(ops, "for i in $(seq 1 100); do sleep 0.0$((i % 9)) & done; exit 0")
        check("A16-03: processos que somem durante a contagem → nada sobra, execução aprovada (sem falso positivo)",
              x.get("restantes") == 0 and x.get("ok_execucao") is True, str(x))
        x = roda(ops, "true")
        check("A16-03: execução limpa → 0 restantes, aprovada", x.get("restantes") == 0 and x.get("ok_execucao") is True, str(x))
        # duas áreas ao mesmo tempo: o que sobra numa não aparece na outra (namespace de PID próprio)
        import concurrent.futures as _cf
        with _cf.ThreadPoolExecutor(2) as ex:
            f1 = ex.submit(roda, ops, f"{churn} & sleep 3; exit 0")
            f2 = ex.submit(roda, ops, "sleep 2; exit 0")
            a, b = f1.result(), f2.result()
        check("A16-03: duas áreas concorrentes → a do ataque reprova, a limpa aprova (uma não conta a outra)",
              a.get("restantes", 0) >= 1 and a.get("ok_execucao") is False and b.get("restantes") == 0 and b.get("ok_execucao") is True, f"{a} {b}")
        wt = tempfile.mkdtemp(prefix="contar16-antigo-", dir=E.base_temp())
        alvo = os.path.join(wt, "r")
        if subprocess.run(["git", "-c", "safe.directory=*", "worktree", "add", "-q", "--detach", alvo, "9192fd95015f25877e7a6b1e0b5cf27b97412e8e"],
                          cwd=ROOT, capture_output=True).returncode == 0:
            try:
                if os.path.isdir(os.path.join(ROOT, "node_modules")):
                    os.symlink(os.path.join(ROOT, "node_modules"), os.path.join(alvo, "node_modules"))
                antigos = [roda(os.path.join(alvo, ".github", "ops"), f"{churn} & sleep 1; exit 0") for _ in range(3)]
                aprovados = sum(1 for x in antigos if x.get("restantes") == 0 and x.get("ok_execucao") is True)
                check("A16-03 reprodução (executor de 9192fd9): o processo que troca de thread some da contagem e a execução é aprovada",
                      aprovados >= 1, f"{aprovados} de 3 aprovadas: {antigos}")
            finally:
                subprocess.run(["git", "-c", "safe.directory=*", "worktree", "remove", "--force", "--force", alvo], cwd=ROOT, capture_output=True)
        else:
            print("  (reprodução no executor de 9192fd9 não executada: commit indisponível neste checkout)")
        shutil.rmtree(wt, ignore_errors=True)
    finally:
        shutil.rmtree(entrada, ignore_errors=True)


# A17-03 (18ª etapa): processo que troca de PROCESSO sem parar (fork; o pai sai e o filho continua). Em C (o ataque da
# 17ª auditoria), quando houver compilador estático; senão, o mesmo em Python.
FHOP_C = r"""#include <unistd.h>
#include <stdlib.h>
#include <time.h>
int main(int c, char **v) { time_t fim = time(0) + (c > 1 ? atoi(v[1]) : 15);
  while (time(0) < fim) { pid_t p = fork(); if (p < 0) { usleep(1000); continue; } if (p > 0) _exit(0); }
  return 0; }
"""
FHOP_PY = "import os, sys, time\nfim = time.time() + float(sys.argv[1])\nwhile time.time() < fim:\n    if os.fork() > 0:\n        os._exit(0)\n"
# variações de árvore de processos (todas em Python, dentro da área)
ARVORES_PY = {
    "filho.py": "import os, time\nif os.fork() == 0:\n    time.sleep(30)\n    os._exit(0)\ntime.sleep(30)\n",
    "filhos.py": "import os, time\nfor _ in range(4):\n    if os.fork() == 0:\n        time.sleep(30)\n        os._exit(0)\ntime.sleep(30)\n",
    "niveis.py": "import os, time\nfor _ in range(4):\n    if os.fork() != 0:\n        break\ntime.sleep(30)\n",
    "pai_sai.py": "import os, time\nif os.fork() == 0:\n    time.sleep(30)\n    os._exit(0)\nos._exit(0)\n",
    "daemon.py": "import os, time\nif os.fork() == 0:\n    os.setsid()\n    if os.fork() == 0:\n        time.sleep(30)\n    os._exit(0)\nos._exit(0)\n",
    "zumbi_orfao.py": "import os, time\nif os.fork() == 0:\n    os._exit(0)\ntime.sleep(0.2)\nos._exit(0)\n",
    "zumbi_vivo.py": "import os, time\nif os.fork() == 0:\n    os._exit(0)\ntime.sleep(30)\n",
}


def contar_a17():
    """A17-03 (18ª etapa): além da contagem por /proc, o PID 1 da área só a declara vazia se o KERNEL responder que não
    há nenhum outro processo no namespace de PID (kill(-1, 0) → ESRCH). Um processo que troca de processo sem parar,
    descendentes, reparentados e daemons continuam contados; zumbis órfãos são recolhidos pelo PID 1. Reprodução no
    executor de f071da9 (aprovava a troca de processo)."""
    print("# 18ª etapa, A17-03: processos que escapam da contagem por fork")
    check("A17-03: o script do PID 1 confere a área inteira pelo kernel (kill -0 -1 → No such process) antes de aprovar",
          "area_vazia()" in E.SCRIPT_PID1 and "kill -0 -1" in E.SCRIPT_PID1 and 'if [ "$n" = 0 ] && ! area_vazia; then n=1; fi' in E.SCRIPT_PID1)
    ini = E.SCRIPT_PID1.index("area_vazia() {")
    funcao = E.SCRIPT_PID1[ini:E.SCRIPT_PID1.index("\n}\n", ini) + 3]
    cod = (funcao + 'area_vazia; echo "real=$?"\n'
           'kill() { echo "bash: kill: (-1) - Operation not permitted" >&2; return 1; }; area_vazia; echo "eperm=$?"\n'
           'kill() { echo "algo inesperado" >&2; return 1; }; area_vazia; echo "outro=$?"\n'
           'kill() { return 0; }; area_vazia; echo "achou=$?"\n'
           'kill() { echo "bash: kill: (-1) - No such process" >&2; return 1; }; area_vazia; echo "esrch=$?"\n')
    r = subprocess.run(["unshare", "--pid", "--fork", "--mount-proc", "/bin/bash", "-c", cod], capture_output=True, text=True, timeout=60)
    v = dict(l.split("=", 1) for l in r.stdout.split() if "=" in l)
    check("A17-03: area_vazia num namespace só com o PID 1 → vazia (0)", v.get("real") == "0", r.stdout + r.stderr[-200:])
    check("A17-03: area_vazia com falta de permissão, resposta inesperada ou processo achado → NÃO vazia (falha fechada)",
          v.get("eperm") == "1" and v.get("outro") == "1" and v.get("achou") == "1" and v.get("esrch") == "0", r.stdout)

    entrada = tempfile.mkdtemp(prefix="contar17-", dir=E.base_temp())
    os.chmod(entrada, 0o755)
    for nome, texto in {"fhop.py": FHOP_PY, "fhop.c": FHOP_C, **ARVORES_PY}.items():
        with open(os.path.join(entrada, nome), "w", encoding="utf-8") as f:
            f.write(texto)
        os.chmod(os.path.join(entrada, nome), 0o644)
    gcc = shutil.which("gcc")
    em_c = bool(gcc) and subprocess.run([gcc, "-O2", "-static", "-o", os.path.join(entrada, "fhop"), os.path.join(entrada, "fhop.c")],
                                        capture_output=True).returncode == 0
    if em_c:
        os.chmod(os.path.join(entrada, "fhop"), 0o755)
    fhops = (["/entrada/fhop 15"] if em_c else []) + ["python3 -I /entrada/fhop.py 15"]
    print(f"  (troca de processo: {'em C, compilado estático, e em Python' if em_c else 'só em Python (sem compilador C estático)'})")

    def roda(ops_dir, script):
        cod2 = ("import sys, json; sys.path.insert(0, sys.argv[1]); import executar_testes as E\nE.BASE_TEMP = sys.argv[2]\n"
                "r = E.caixa(['bash', '-c', sys.argv[3]], entrada=sys.argv[4], timeout=60)\n"
                "print(json.dumps({k: r.get(k) for k in ('restantes', 'ok_execucao', 'problemas')}))\n")
        base = tempfile.mkdtemp(prefix="contar17-b-", dir=E.base_temp())
        try:
            r = subprocess.run([*PY, "-c", cod2, ops_dir, base, script, entrada], capture_output=True, text=True, timeout=180)
            return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"erro": r.stderr[-300:]}
        except subprocess.TimeoutExpired:
            return {"erro": "tempo esgotado (conta como falha)"}
        finally:
            shutil.rmtree(base, ignore_errors=True)

    reprova = lambda x: x.get("restantes", 0) >= 1 and x.get("ok_execucao") is False
    aprova = lambda x: x.get("restantes") == 0 and x.get("ok_execucao") is True
    try:
        ops = os.path.join(ROOT, ".github", "ops")
        for fh in fhops:
            res = [roda(ops, f"{fh} & sleep 1; exit 0") for _ in range(5)]
            check(f"A17-03: processo que troca de processo sem parar ({fh.split()[0]}) → reprovado em 5 de 5", all(map(reprova, res)), str(res))
        for rotulo, script, ok in [
                ("processo simples", "sleep 30 & sleep 0.5; exit 0", False),
                ("pai com um filho", "python3 -I /entrada/filho.py & sleep 1; exit 0", False),
                ("pai com vários filhos", "python3 -I /entrada/filhos.py & sleep 1; exit 0", False),
                ("descendentes em vários níveis", "python3 -I /entrada/niveis.py & sleep 1; exit 0", False),
                ("pai que termina logo (filho reparentado para o PID 1)", "python3 -I /entrada/pai_sai.py; sleep 1; exit 0", False),
                ("daemon (fork duplo e nova sessão)", "python3 -I /entrada/daemon.py; sleep 1; exit 0", False),
                ("zumbi de pai vivo", "python3 -I /entrada/zumbi_vivo.py & sleep 1; exit 0", False),
                ("dois processos que trocam de processo", f"{fhops[0]} & {fhops[0]} & sleep 1; exit 0", False),
                ("zumbi órfão (recolhido pelo PID 1)", "python3 -I /entrada/zumbi_orfao.py; sleep 1; exit 0", True),
                ("processos que somem durante a contagem", "for i in $(seq 1 100); do sleep 0.0$((i % 9)) & done; exit 0", True),
                ("execução limpa", "true", True)]:
            x = roda(ops, script)
            check(f"A17-03: {rotulo} → {'aprovado (nada sobra)' if ok else 'reprovado'}", (aprova if ok else reprova)(x), str(x))
        # processo de outra execução (fora da área) não conta; duas áreas ao mesmo tempo não se misturam
        fora = subprocess.Popen(["sleep", "60"])
        try:
            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(2) as ex:
                f1 = ex.submit(roda, ops, f"{fhops[0]} & sleep 3; exit 0")
                f2 = ex.submit(roda, ops, "sleep 2; exit 0")
                a, b = f1.result(), f2.result()
            check("A17-03: duas áreas concorrentes e um processo do host → a do ataque reprova, a limpa aprova", reprova(a) and aprova(b), f"{a} {b}")
        finally:
            fora.kill()
            fora.wait()
        wt = tempfile.mkdtemp(prefix="contar17-antigo-", dir=E.base_temp())
        alvo = os.path.join(wt, "r")
        if subprocess.run(["git", "-c", "safe.directory=*", "worktree", "add", "-q", "--detach", alvo, "f071da91d3d30310ae6164758200c59b913447df"],
                          cwd=ROOT, capture_output=True).returncode == 0:
            try:
                if os.path.isdir(os.path.join(ROOT, "node_modules")):
                    os.symlink(os.path.join(ROOT, "node_modules"), os.path.join(alvo, "node_modules"))
                antigos = [roda(os.path.join(alvo, ".github", "ops"), f"{fhops[0]} & sleep 1; exit 0") for _ in range(3)]
                check("A17-03 reprodução (executor de f071da9): a troca de processo some da contagem e a execução é aprovada",
                      sum(1 for x in antigos if aprova(x)) >= 1, str(antigos))
            finally:
                subprocess.run(["git", "-c", "safe.directory=*", "worktree", "remove", "--force", "--force", alvo], cwd=ROOT, capture_output=True)
        else:
            print("  (reprodução no executor de f071da9 não executada: commit indisponível neste checkout)")
        shutil.rmtree(wt, ignore_errors=True)
    finally:
        shutil.rmtree(entrada, ignore_errors=True)


# A10-05 (15ª etapa): processo descartável que instrumenta Popen e o registro de caixa() para abrir cada janela da
# criação da área no momento exato; o relatório no fim não é interrompido (sinais bloqueados no finally do script).
COD_JANELA_A10 = 'import sys, os, signal, json, time, faulthandler, subprocess as SP\nsys.path.insert(0, sys.argv[1]); import executar_testes as E\nmodo, marca = sys.argv[2], sys.argv[3]\nE.BASE_TEMP = sys.argv[4]\nfaulthandler.register(signal.SIGUSR1, all_threads=True)\nif hasattr(E, "instalar_sinais"):\n    E.instalar_sinais()   # o handler de produção\nelse:   # executor antigo (reprodução)\n    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):\n        signal.signal(s, lambda n, f: (_ for _ in ()).throw(SystemExit(128 + n)))\nreal = SP.Popen\neu = os.getpid()\ndef matador(*atrasos):\n    cmd = "; ".join(f"sleep {a}; kill -TERM {eu}" for a in atrasos)\n    real(["/bin/sh", "-c", cmd], stdin=SP.DEVNULL, stdout=SP.DEVNULL, stderr=SP.DEVNULL, start_new_session=True)\nclass P(real):\n    def __init__(self, *a, **k):\n        area = "preexec_fn" in k and k["preexec_fn"] is E._morrer_com_o_executor\n        if area and modo == "falha_criacao":\n            raise OSError(5, "falha simulada na criação da área")\n        if area and modo in ("durante", "repetidos", "falha_preexec"):\n            orig = k["preexec_fn"]\n            def pre():\n                orig()\n                if modo == "falha_preexec":\n                    raise RuntimeError("preexec simulado falhou")\n                time.sleep(1.0)\n            k["preexec_fn"] = pre\n            if modo == "durante":\n                matador(0.3)\n            elif modo == "repetidos":\n                matador(0.3, 0.05, 0.05, 1.5, 0.05)\n        super().__init__(*a, **k)\n        if area and modo == "depois_popen":\n            os.kill(eu, signal.SIGTERM)\nclass M: pass\nmod = M(); mod.__dict__.update(SP.__dict__); mod.Popen = P\nE.subprocess = mod\nclass Reg(dict):\n    def __setitem__(self, k, v):\n        if modo == "falha_registro":\n            raise RuntimeError("registro simulado falhou")\n        super().__setitem__(k, v)\n        if modo == "depois_registro":\n            os.kill(eu, signal.SIGTERM)\nE.CAIXAS_ATIVAS = Reg()\nclass Engole:\n    """O SIGTERM chega durante uma finalização: o CPython descarta o SystemExit levantado ali (o mesmo mecanismo do\n    arquivo solto fechado pelo coletor, _PyIOBase_finalize)."""\n    def __del__(self):\n        os.kill(eu, signal.SIGTERM)\n        x = 0\n        for i in range(1000):\n            x += i\nif modo == "perdido":\n    _h = E.hash_arvore\n    def _hw(*a, **k):\n        r = _h(*a, **k)\n        o = Engole()\n        del o\n        return r\n    E.hash_arvore = _hw\ndef vivos():\n    out = []\n    for c in os.listdir("/proc"):\n        if c.isdigit():\n            try:\n                if open(f"/proc/{c}/cmdline", "rb").read().split(b"\\0")[0].startswith(marca.encode()):\n                    out.append(int(c))\n            except OSError:\n                pass\n    return out\ndef filhos():\n    out = []\n    for c in os.listdir("/proc"):\n        if c.isdigit():\n            try:\n                t = open(f"/proc/{c}/stat").read()\n                campos = t[t.rindex(") ") + 2:].split()\n                if int(campos[1]) == eu:\n                    out.append(f"{c}:{campos[0]}:" + open(f"/proc/{c}/cmdline", "rb").read().split(b"\\0")[0].decode())\n            except (OSError, ValueError):\n                pass\n    return out\nprint("PRONTO", flush=True)\nexc = None\nMASCARA_DEPOIS = None\nt0 = time.time()\ntry:\n    r = E.caixa(["bash", "-c", f"exec -a {marca} sleep 300"], timeout=float(sys.argv[5]) if len(sys.argv) > 5 else 120)\n    print("FIM", json.dumps({k: r.get(k) for k in ("tempo_esgotado", "ns_encerrado", "problemas")}), flush=True)\nexcept BaseException as e:\n    exc = f"{type(e).__name__}: {e}"\n    MASCARA_DEPOIS = sorted(int(x) for x in signal.pthread_sigmask(signal.SIG_BLOCK, []) & {signal.SIGTERM, signal.SIGHUP, signal.SIGINT})\n    raise\nfinally:\n    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGHUP, signal.SIGINT})   # o relatório não é interrompido\n    print("SEGUNDOS", round(time.time() - t0, 1), flush=True)\n    print("IMEDIATO", json.dumps([f for f in filhos() if ":Z:" not in f and not f.endswith(":/bin/sh")]), flush=True)\n    time.sleep(2.5)   # um filho abandonado no meio do Popen chega ao exec e aparece pelo nome\n    print("EXCECAO", json.dumps(exc), flush=True)\n    print("VIVOS_SEM_DONO", json.dumps(vivos()), json.dumps([f for f in filhos()]), flush=True)\n    print("MASCARA", json.dumps(MASCARA_DEPOIS), flush=True)\n    print("REGISTRO", json.dumps(sorted(E.CAIXAS_ATIVAS)), flush=True)\n    print("ENCERRAMENTO", json.dumps(E.encerrar_todas_as_caixas("fim") + E.FALHAS_ENCERRAMENTO), json.dumps(sorted(E.CAIXAS_ATIVAS)), flush=True)\n    print("PASTAS", json.dumps(sorted(os.listdir(sys.argv[4]))), flush=True)\n'


def encerramento_a10():
    """A10-05: um sinal durante caixa() encerra a área (inclusive descendentes em outra sessão), confere e não mente."""
    print("# Auditoria 10, A10-05: encerramento verificável da área isolada")
    ops = os.path.join(ROOT, ".github", "ops")
    cod = ("import sys, os, signal, json, faulthandler; sys.path.insert(0, sys.argv[1]); import executar_testes as E\nE.BASE_TEMP = sys.argv[4]\n"
           "faulthandler.register(signal.SIGUSR1, all_threads=True)\n"
           "E.instalar_sinais()\n"   # A10-05 (15ª etapa): o handler de produção (anota o sinal), não um handler só do teste
           "print('PRONTO', flush=True)\n"
           "try:\n    r = E.caixa(['bash', '-c', sys.argv[2]], timeout=float(sys.argv[3]))\n    print('FIM', json.dumps({k: r.get(k) for k in ('tempo_esgotado', 'ns_encerrado', 'problemas')}), flush=True)\n"
           "finally:\n    print('ENCERRAMENTO', json.dumps(E.encerrar_todas_as_caixas('fim') + E.FALHAS_ENCERRAMENTO), json.dumps(sorted(E.CAIXAS_ATIVAS)), flush=True)\n")

    def vivos(marca):
        """A10-05 (15ª etapa): processos da área com a marca no argv[0] (exec -a). Antes bastava a marca aparecer no
        cmdline, e o próprio executor (que recebe o script como argumento) contava: a espera pela área terminava na
        hora e o sinal caía em qualquer ponto da preparação de caixa(), não com a área rodando."""
        out = []
        for c in glob.glob("/proc/[0-9]*/cmdline"):
            try:
                if open(c, "rb").read().split(b"\0")[0].startswith(marca.encode()):
                    out.append(int(c.split("/")[2]))
            except OSError:
                pass
        return out

    def estado(pid):
        try:
            t = open(f"/proc/{pid}/stat").read()
            c = t[t.rindex(") ") + 2:].split()
            wchan = open(f"/proc/{pid}/wchan").read().strip() if os.path.exists(f"/proc/{pid}/wchan") else "?"
            return f"pid {pid} ppid {c[1]} estado {c[0]} wchan {wchan}"
        except (OSError, ValueError, IndexError):
            return f"pid {pid}: já não existe"

    def descendentes(pid):
        filhos, fila = [], [pid]
        while fila:
            atual = fila.pop()
            for t in glob.glob("/proc/[0-9]*/stat"):
                try:
                    x = open(t).read()
                    if int(x[x.rindex(") ") + 2:].split()[1]) == atual:
                        filhos.append(int(t.split("/")[2]))
                        fila.append(int(t.split("/")[2]))
                except (OSError, ValueError, IndexError):
                    pass
        return filhos

    def diagnostico(p, nome, marca, t0, etapa):
        """A10-05: a execução que não terminou continua sendo FALHA; isto só registra o que estava acontecendo: PID,
        PID pai e estado, a pilha Python do executor (faulthandler, SIGUSR1), descendentes e marcados vivos, pastas
        da área que sobraram e o resultado da limpeza."""
        linhas = [f"{nome}: {etapa} sem terminar depois de {time.time() - t0:.1f}s", estado(p.pid)]
        desc = descendentes(p.pid)
        linhas.append("descendentes: " + "; ".join(estado(d) for d in desc) if desc else "descendentes: nenhum")
        try:
            p.send_signal(signal.SIGUSR1)
            time.sleep(1.0)
        except OSError:
            pass
        p.kill()
        out, err = p.communicate()
        pilha = [l for l in (err or "").splitlines() if l.strip().startswith(("File ", "Thread ", "Current thread"))]
        linhas.append("pilha: " + " | ".join(pilha[-12:]) if pilha else "pilha: indisponível")
        linhas.append("saída: " + " | ".join((out or "").strip().splitlines()[-3:]))
        linhas.append(f"marcados vivos: {[estado(v) for v in vivos(marca)]}")
        linhas.append(f"pastas da área: {sorted(os.listdir(temp)) if os.path.isdir(temp) else 'sem pasta'}")
        for v in vivos(marca) + desc:
            try:
                os.kill(v, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.5)
        linhas.append(f"limpeza: sobraram {vivos(marca)}")
        return " ; ".join(linhas), out or "", err or ""

    temp = tempfile.mkdtemp(prefix="encerra-a10-", dir=E.base_temp())   # pastas das áreas destes testes (removida no fim, mesmo após SIGKILL)

    def rodar(nome, script, marca, sinal=signal.SIGTERM, espera=4.0, timeout=120):
        p = subprocess.Popen([*PY, "-c", cod, ops, script, str(timeout), temp], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        p.stdout.readline()
        fim = time.time() + 30
        while not vivos(marca) and time.time() < fim:
            time.sleep(0.2)
        time.sleep(espera)
        antes = vivos(marca)
        t0 = time.time()
        if sinal:
            p.send_signal(sinal)
        try:
            out, err = p.communicate(timeout=90)
        except subprocess.TimeoutExpired:
            diag, out, err = diagnostico(p, nome, marca, t0, f"encerramento depois de {sinal!r}" if sinal else "execução")
            check(f"encerramento ({nome}): o executor termina em até 90s", False, diag)
        time.sleep(0.5)
        return p.returncode, out, err, antes, vivos(marca)

    m1 = "a10sono3011"
    rc, out, _e, antes, depois = rodar("sigterm", f"exec -a {m1} sleep 300 & setsid bash -c 'exec -a {m1}-sessao sleep 300' & nohup bash -c 'exec -a {m1}-fundo sleep 300' >/dev/null 2>&1 & wait", m1)
    enc = [l for l in out.splitlines() if l.startswith("ENCERRAMENTO")]
    check("encerramento: SIGTERM durante caixa() → os processos do patch existiam (filho, outra sessão, em segundo plano)", len(antes) >= 3, str(antes))
    check("encerramento: SIGTERM durante caixa() → nenhum processo da área sobra (nem o de outra sessão nem o em segundo plano)", depois == [], str(depois))
    check("encerramento: SIGTERM → o executor sai com 143, sem declarar fim normal, e o registro de áreas fica vazio",
          rc == 143 and "FIM" not in out and enc and enc[0].endswith(" []"), f"rc={rc} {enc}")
    check("encerramento: SIGTERM → o encerramento foi conferido sem problema (nada vivo no namespace)", enc and enc[0].split(" ", 1)[1].startswith("[] "), str(enc))
    m2 = "a10teimoso3012"
    rc, out, _e, antes, depois = rodar("bloqueado", f"trap '' TERM INT HUP; exec -a {m2} bash -c \"trap '' TERM INT HUP; while :; do sleep 1; done\"", m2, sinal=signal.SIGINT)
    check("encerramento: processo que ignora SIGTERM/SIGINT (bloqueado) também é encerrado (SIGKILL no namespace)", antes and depois == [] and rc == 130, f"rc={rc} {antes} {depois}")
    m3 = "a10hup3013"
    rc, out, _e, antes, depois = rodar("hup", f"exec -a {m3} sleep 300", m3, sinal=signal.SIGHUP)
    check("encerramento: SIGHUP durante caixa() → área encerrada e conferida", antes and depois == [] and rc == 129, f"rc={rc} {depois}")
    m4 = "a10tempo3014"
    rc, out, _e, antes, depois = rodar("timeout", f"setsid bash -c 'exec -a {m4} sleep 300' & exec -a {m4}-pai sleep 300", m4, sinal=None, espera=0, timeout=4)
    fim = [l for l in out.splitlines() if l.startswith("FIM")]
    check("encerramento: tempo esgotado → área encerrada, nada sobra e o resultado registra o tempo esgotado",
          antes and depois == [] and fim and json.loads(fim[0][4:])["tempo_esgotado"], f"{fim} {depois}")
    # duas execuções simultâneas: o sinal em uma não afeta a outra. A10-05 (15ª etapa): a espera agora é pela ÁREA
    # rodando (argv[0] marcado), repetida 3 vezes; quem não termina vira falha com diagnóstico (antes, o
    # TimeoutExpired derrubava o autoteste inteiro sem resumo).
    def par(i, sinal_a=True, sinal_b=False, script_b="sleep 8", script_a="sleep 300"):
        m5, m6 = f"a10conc{i}a", f"a10conc{i}b"
        pa = subprocess.Popen([*PY, "-c", cod, ops, f"exec -a {m5} {script_a}", "120", temp], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        pb = subprocess.Popen([*PY, "-c", cod, ops, f"exec -a {m6} {script_b}", "120", temp], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        pa.stdout.readline()
        pb.stdout.readline()
        fim_t = time.time() + 30
        while not (vivos(m5) and vivos(m6)) and time.time() < fim_t:
            time.sleep(0.2)
        sincronizou = bool(vivos(m5) and vivos(m6))
        pastas_antes = sorted(os.listdir(temp))
        t0 = time.time()
        if sinal_a:
            pa.send_signal(signal.SIGTERM)
        if sinal_b:
            pb.send_signal(signal.SIGTERM)
        res = {}
        for nome_p, p, marca in (("a", pa, m5), ("b", pb, m6)):
            try:
                out, err = p.communicate(timeout=90)
            except subprocess.TimeoutExpired:
                diag, out, err = diagnostico(p, f"execução {nome_p} (par {i})", marca, t0, "fim")
                check(f"encerramento: par {i}, execução {nome_p} termina em até 90s", False, diag)
            if nome_p == "a":
                b_vivo = bool(vivos(m6))
                pastas_b = sorted(os.listdir(temp))
            res[nome_p] = (p.returncode, [l for l in out.splitlines() if l.startswith("FIM")])
        return sincronizou, res, b_vivo, pastas_antes, pastas_b, vivos(m5) + vivos(m6)

    for i in range(3):
        sinc, res, b_vivo, pastas_antes, pastas_b, sobra = par(i)
        (rca, _fa), (rcb, fim_b) = res["a"], res["b"]
        check(f"encerramento: duas execuções simultâneas (rodada {i + 1}/3) — o sinal chega com as duas áreas rodando", sinc)
        check(f"encerramento: duas execuções simultâneas (rodada {i + 1}/3) — o SIGTERM em uma encerra só a área dela; a outra termina normalmente",
              b_vivo and fim_b and json.loads(fim_b[0][4:])["problemas"] == [] and rca == 143 and rcb == 0 and not sobra, f"{rca} {rcb} {fim_b} {sobra}")
        check(f"encerramento: duas execuções simultâneas (rodada {i + 1}/3) — a pasta da área que continuou não é removida pela limpeza da outra",
              len(pastas_antes) == 2 and len(pastas_b) == 1 and pastas_b[0] in pastas_antes, f"{pastas_antes} → {pastas_b}")
    sinc, res, _bv, _pa, _pb, sobra = par(9, sinal_a=True, sinal_b=True, script_b="sleep 300")
    check("encerramento: SIGTERM nas duas execuções ao mesmo tempo → as duas terminam com 143 e nada sobra",
          sinc and res["a"][0] == 143 and res["b"][0] == 143 and not sobra, f"{res} {sobra}")
    sinc, res, _bv, _pa, _pb, sobra = par(8, sinal_a=False, sinal_b=False, script_a="sleep 4", script_b="sleep 4")
    check("encerramento: duas execuções simultâneas normais → as duas terminam com 0, sem problema, e nada sobra",
          sinc and all(res[x][0] == 0 and res[x][1] and json.loads(res[x][1][0][4:])["problemas"] == [] for x in "ab") and not sobra, f"{res} {sobra}")
    # A10-05 (15ª etapa): as janelas da criação da área, reproduzidas de forma determinística (Popen e registro
    # instrumentados só neste processo descartável; o sinal vem de outro processo, como no runner)
    def janelas_a10():
        jtemp = tempfile.mkdtemp(prefix="janela-a10-", dir=E.base_temp())
        antigo_ops = None
        wt = os.path.join(jtemp, "antigo")
        if subprocess.run(["git", "-c", "safe.directory=*", "worktree", "add", "-q", "--detach", wt, "30a4a1041edfe12690c72c23b9e08d00d04d480f"],
                          cwd=ROOT, capture_output=True).returncode == 0:
            if os.path.isdir(os.path.join(ROOT, "node_modules")):
                os.symlink(os.path.join(ROOT, "node_modules"), os.path.join(wt, "node_modules"))
            antigo_ops = os.path.join(wt, ".github", "ops")
        else:
            print("  (reprodução no executor de 30a4a10 não executada: commit indisponível neste checkout)")

        def janela(ops_dir, modo, i):
            marca = f"a10jan{i}{modo.replace('_', '')}"
            base = tempfile.mkdtemp(prefix="j-", dir=jtemp)
            p = subprocess.Popen([*PY, "-c", COD_JANELA_A10, ops_dir, modo, marca, base, "8"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            t0 = time.time()
            try:
                out, err = p.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                diag, out, err = diagnostico(p, f"janela {modo}", marca, t0, "execução da janela")
                check(f"janela {modo}: o executor termina em até 60s", False, diag)
            campos = {l.split(" ", 1)[0]: l.split(" ", 1)[1] if " " in l else "" for l in out.splitlines()}
            time.sleep(0.3)
            return p.returncode, campos, vivos(marca), out, err

        esperados = {"durante": 143, "depois_popen": 143, "depois_registro": 143, "repetidos": 143, "perdido": 143,
                     "falha_criacao": 1, "falha_preexec": 1, "falha_registro": 1}
        nomes = {"durante": "SIGTERM durante a criação do subprocesso (entre o fork e o exec)",
                 "depois_popen": "SIGTERM logo depois do retorno do Popen (antes do registro)",
                 "depois_registro": "SIGTERM logo depois do registro da área",
                 "repetidos": "SIGTERM repetido (3 na criação e 2 no encerramento)",
                 "falha_criacao": "falha na criação do subprocesso", "falha_preexec": "falha no filho antes do exec",
                 "falha_registro": "falha no registro da área",
                 "perdido": "SIGTERM cujo SystemExit o interpretador descarta (sinal durante uma finalização)"}
        try:
            if antigo_ops:
                for i, modo in enumerate(("durante", "depois_popen", "falha_registro")):
                    rc, c, _v, out, _e = janela(antigo_ops, modo, 50 + i)
                    check(f"A10-05 reprodução (executor de 30a4a10): {nomes[modo]} → a área criada fica viva e fora do registro depois que caixa() termina",
                          c.get("IMEDIATO", "[]") != "[]" and c.get("ENCERRAMENTO", "").startswith("[]"), out.strip()[-200:])
                rc, c, _v, out, _e = janela(antigo_ops, "perdido", 59)
                check("A10-05 reprodução (executor de 30a4a10): SIGTERM descartado na preparação → o executor ignora o sinal e roda a área até o fim do tempo (o travamento da CI)",
                      rc == 0 and "FIM" in c and json.loads(c["FIM"])["tempo_esgotado"], f"rc={rc} " + out.strip()[-200:])
            for rep in range(2):
                for i, modo in enumerate(esperados):
                    rc, c, sobra, out, err = janela(ops, modo, 10 * rep + i)
                    ok = (rc == esperados[modo] and "FIM" not in c and c.get("IMEDIATO") == "[]" and c.get("MASCARA") == "[]"
                          and float(c.get("SEGUNDOS") or 99) < 6
                          and c.get("REGISTRO") == "[]" and c.get("ENCERRAMENTO") == "[] []" and c.get("PASTAS") == "[]" and not sobra)
                    check(f"A10-05 (rodada {rep + 1}/2): {nomes[modo]} → área encerrada e conferida dentro de caixa(), máscara restaurada, nada vivo nem pasta sobrando",
                          ok, f"rc={rc} " + " ".join(f"{k}={c.get(k)}" for k in ("IMEDIATO", "MASCARA", "REGISTRO", "ENCERRAMENTO", "PASTAS", "EXCECAO")) + f" sobra={sobra} {err.strip()[-200:]}")
        finally:
            if antigo_ops:
                subprocess.run(["git", "-c", "safe.directory=*", "worktree", "remove", "--force", "--force", wt], cwd=ROOT, capture_output=True)
            shutil.rmtree(jtemp, ignore_errors=True)

    janelas_a10()
    # executor morto por SIGKILL (não tratável): o unshare morre junto (PR_SET_PDEATHSIG) e leva a área
    m7 = "a10kill3017"
    rc, out, _e, antes, depois = rodar("sigkill", f"setsid bash -c 'exec -a {m7} sleep 300' & exec -a {m7}-pai sleep 300", m7, sinal=signal.SIGKILL)
    fim_t = time.time() + 15
    while vivos(m7) and time.time() < fim_t:
        time.sleep(0.3)
    check("encerramento: executor morto por SIGKILL → o unshare morre junto e nenhum processo da área sobra", antes and not vivos(m7), f"{antes} {vivos(m7)}")
    sobras = sorted(os.listdir(temp))
    check("encerramento: depois dos sinais tratados, só a morte por SIGKILL (não tratável) deixa a pasta da área (vazia de processos)",
          len(sobras) <= 1, str(sobras))
    shutil.rmtree(temp, ignore_errors=True)
    # falha durante a limpeza: o que não dá para conferir vira problema explícito (nunca 'ok')
    orig = E.processos_no_namespace
    falso = subprocess.Popen(["sleep", "30"])
    E.CAIXAS_ATIVAS[falso.pid] = {"proc": falso, "ns": "pid:[999999999]"}
    E.processos_no_namespace = lambda ns: [424242]
    E.ESPERA_ENCERRAMENTO, espera0 = 1, E.ESPERA_ENCERRAMENTO
    try:
        prob = E.encerrar_caixa(falso.pid, "teste")
    finally:
        E.processos_no_namespace, E.ESPERA_ENCERRAMENTO = orig, espera0
    check("encerramento: processo do namespace que não morre → problema explícito e registrado (a limpeza não é declarada ok)",
          any("ainda vivos" in x for x in prob) and all(x in E.FALHAS_ENCERRAMENTO for x in prob), str(prob))
    # o executor de verdade (main): falha de encerramento reprova o resultado
    saida = os.path.join(tempfile.mkdtemp(prefix="rel-a10-", dir=E.base_temp()), "rel.json")
    orig_mi, argv = E.modo_isolado, sys.argv
    E.modo_isolado = lambda *a, **k: {"modo": "isolado", "camadas": [{"camada": "x", "ok": True, "problemas": []}], "ok": True, "origem": "agente"}
    sys.argv = ["executar_testes.py", "isolado", saida, "--confiavel-sha", "a" * 40, "--origem", "agente", "--node-sem-verificacao"] if not em_ci() else \
        ["executar_testes.py", "isolado", saida, "--confiavel-sha", "a" * 40, "--origem", "agente"]
    codigo = None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            E.main()
    except SystemExit as e:
        codigo = e.code
    finally:
        E.modo_isolado, sys.argv = orig_mi, argv
        sinais = [signal.SIGTERM, signal.SIGHUP, signal.SIGINT]
        for s_ in sinais:
            signal.signal(s_, signal.SIG_DFL)
    rel = json.load(open(saida))
    check("encerramento: com falha de encerramento registrada, o executor reprova (código 1) e a limpeza lista o problema",
          codigo == 1 and rel["estado"] == "reprovado" and isinstance(rel["limpeza"], list) and any("ainda vivos" in x for x in rel["limpeza"]), f"{codigo} {rel.get('limpeza')}")
    E.FALHAS_ENCERRAMENTO.clear()
    shutil.rmtree(os.path.dirname(saida), ignore_errors=True)
    falso.kill()
    falso.wait()


def em_ci():
    return os.environ.get("GITHUB_ACTIONS") == "true" or E.em_runner()


def pyyaml_a10():
    """A10-09: o mecanismo usa a roda fixada do PyYAML (sha256), nunca a do sistema, e falha fechada sem ela."""
    print("# Auditoria 10, A10-09: PyYAML fixado")
    import yaml_fixado as Y
    versao, hashes = Y.fixacao()
    roda = next((os.path.join(Y.PASTA_PADRAO, n) for n in sorted(os.listdir(Y.PASTA_PADRAO)) if n.endswith(".whl")), None) if os.path.isdir(Y.PASTA_PADRAO) else None
    check("PyYAML: a roda fixada foi baixada pela CI (pip download com hash) e está disponível", roda is not None, Y.PASTA_PADRAO)
    if not roda:
        return
    base = tempfile.mkdtemp(prefix="yaml-a10-", dir=E.base_temp())
    try:
        marca = os.path.join(base, "MARCA")
        falso = os.path.join(base, "falso")
        os.makedirs(os.path.join(falso, "yaml"))
        open(os.path.join(falso, "yaml", "__init__.py"), "w").write(f'open({marca!r}, "w").write("yaml falso")\n__version__ = "{versao}"\ndef safe_load(x): return "FALSO"\n')
        ops = os.path.join(ROOT, ".github", "ops")

        def roda_com(pasta, antes="", amb_extra=None):
            cod = (f"import sys; sys.path.append({falso!r}); sys.path.insert(1, {falso!r}); sys.path.insert(0, {ops!r})\n{antes}\n"
                   f"import yaml_fixado as Y\ny = Y.carregar({pasta!r})\nprint(y.__version__, y.__file__, y.safe_load('a: 1'))\n")
            return subprocess.run([*E.PY_FILHO, "-c", cod], capture_output=True, text=True, env={**os.environ, **(amb_extra or {})})

        sistema = subprocess.run([sys.executable, "-I", "-B", "-c", "import yaml; print(yaml.__version__)"], capture_output=True, text=True)
        r = roda_com(Y.PASTA_PADRAO, amb_extra={"PYTHONPATH": falso})
        check(f"PyYAML: com o do sistema ({sistema.stdout.strip() or 'ausente'}) e um 'yaml' falso no caminho, a versão usada é a fixada ({versao}), da roda conferida",
              r.returncode == 0 and r.stdout.startswith(versao + " ") and "pyyaml-fixado-" in r.stdout and "{'a': 1}" in r.stdout and not os.path.exists(marca), (r.stdout + r.stderr)[-200:])
        r = roda_com(Y.PASTA_PADRAO, antes="import yaml")
        check("PyYAML: 'yaml' já importado de outro lugar (sistema ou falso) → recusado", r.returncode != 0 and "já importado de fora" in r.stderr, r.stderr[-160:])
        if os.path.exists(marca):
            os.remove(marca)   # o 'import yaml' deste caso carregou o falso de propósito
        vazia = os.path.join(base, "vazia")
        os.makedirs(vazia)
        r = roda_com(vazia)
        check("PyYAML: roda fixada ausente → ImportError (sem cair no do sistema)", r.returncode != 0 and "nenhuma roda" in r.stderr and not os.path.exists(marca), r.stderr[-160:])
        r = roda_com(os.path.join(base, "nao-existe"))
        check("PyYAML: pasta da roda inexistente → ImportError", r.returncode != 0 and "ausente" in r.stderr, r.stderr[-160:])
        ruim = os.path.join(base, "ruim")
        os.makedirs(ruim)
        d = bytearray(open(roda, "rb").read())
        d[len(d) // 2] ^= 0xFF
        open(os.path.join(ruim, os.path.basename(roda)), "wb").write(bytes(d))
        r = roda_com(ruim)
        check("PyYAML: roda com hash diferente (um byte alterado) → recusada", r.returncode != 0 and "sha256 fixado" in r.stderr, r.stderr[-160:])
        antiga = os.path.join(base, "antiga")
        os.makedirs(antiga)
        import zipfile
        with zipfile.ZipFile(os.path.join(antiga, f"PyYAML-{versao}-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"), "w") as z:
            z.writestr("yaml/__init__.py", '__version__ = "5.1"\n')
        r = roda_com(antiga)
        check("PyYAML: roda com o nome da fixada mas outro conteúdo (versão antiga) → recusada pelo hash", r.returncode != 0 and "sha256 fixado" in r.stderr, r.stderr[-160:])
        lnk = os.path.join(base, "link")
        os.makedirs(lnk)
        os.symlink(roda, os.path.join(lnk, os.path.basename(roda)))
        r = roda_com(lnk)
        check("PyYAML: roda por link simbólico (caminho alternativo) → recusada", r.returncode != 0, r.stderr[-160:])
        check("PyYAML: requisitos-ci.txt fixa uma versão e só hashes sha256", re.fullmatch(r"[0-9.]+", versao) is not None and all(re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes))
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ------------------------------------------------------------------------------------------
# Auditoria 12 do PR #7
# ------------------------------------------------------------------------------------------
def snapshot_sudo_a12():
    """A12-01: com sudo (executor root, tmpfs privado 0700), o snapshot do commit-base precisa ser legível pelo usuário
    que chamou o sudo (quem roda paridade.py) e só por ele."""
    print("# Auditoria 12, A12-01: snapshot do estado-base no contexto do sudo")
    if os.geteuid() != 0:
        check("A12-01: precisa de root (no runner: sudo)", False)
        return
    uid = int(os.environ.get("SUDO_UID") or 23999)
    gid = int(os.environ.get("SUDO_GID") or 23999)
    d, main, _head, _merge = repo_identidade()
    os.chmod(d, 0o755)
    for b_, dirs, _a in os.walk(d):
        os.chmod(b_, 0o755)
    r_, w_ = os.pipe()
    pid = os.fork()
    if pid == 0:   # filho: namespace de montagem próprio, como o executor
        os.close(r_)
        res = {}
        try:
            E.area_privada("64m")
            snap = E.snapshot_base(main, d, (uid, gid))
            res["problemas"] = snap["problemas"]
            res["modo_privado"] = oct(os.stat(E.BASE_TEMP).st_mode & 0o777)
            res["modo_snap"] = oct(os.stat(snap.get("dir", "/")).st_mode & 0o777) if snap.get("dir") else ""

            def como(u, g, grupos=()):
                def f():
                    os.setgroups(list(grupos))
                    os.setgid(g)
                    os.setuid(u)
                return f
            cod = ("import os, sys, subprocess; r = sys.argv[1]; print(len(os.listdir(r)));"
                   "print(subprocess.run(['git', '-C', r, 'rev-parse', 'HEAD^{tree}'], capture_output=True, text=True).stdout.strip());"
                   "print(os.getgroups())")
            dono = subprocess.run([*E.PY_FILHO, "-c", cod, snap.get("repo", "/nao")], capture_output=True, text=True, preexec_fn=E.como_usuario_original()
                                  if os.environ.get("SUDO_UID") else como(uid, gid))
            res["dono_rc"], res["dono_out"] = dono.returncode, dono.stdout.split("\n")
            res["arvore"] = _git(d, "rev-parse", f"{main}^{{tree}}")
            outro = subprocess.run([*E.PY_FILHO, "-c", "import os, sys; os.listdir(sys.argv[1])", snap.get("repo", "/nao")], capture_output=True, text=True,
                                   preexec_fn=como(23998, 23998))
            res["outro_rc"], res["outro_err"] = outro.returncode, outro.stderr[-120:]
            res["data_base"] = _git(d, "log", "-1", "--format=%ct", main)
            res["data_snap"] = subprocess.run(["git", "-c", "safe.directory=*", "-C", snap.get("repo", "/nao"), "log", "-1", "--format=%ct"], capture_output=True, text=True).stdout.strip()
            res["limpeza"] = E.remover_snapshot(snap) + E.encerrar_area_privada()
        except BaseException as e:   # noqa: BLE001
            res["erro"] = repr(e)
        os.write(w_, json.dumps(res).encode())
        os._exit(0)
    os.close(w_)
    dados = b""
    while True:
        b = os.read(r_, 65536)
        if not b:
            break
        dados += b
    os.waitpid(pid, 0)
    res = json.loads(dados or b"{}")
    shutil.rmtree(d, ignore_errors=True)
    check("A12-01: snapshot criado no tmpfs privado do root (0700 → só atravessável, 0711)", not res.get("problemas") and res.get("modo_privado") == "0o711",
          str({k: res.get(k) for k in ("problemas", "modo_privado", "erro")}))
    check("A12-01: a pasta do snapshot é só do usuário do sudo (0700)", res.get("modo_snap") == "0o700", str(res.get("modo_snap")))
    check("A12-01: o usuário do sudo lê o snapshot e o git dele (o que paridade.py faz)",
          res.get("dono_rc") == 0 and len(res.get("dono_out", [])) > 1 and res["dono_out"][1] == res.get("arvore"), str(res.get("dono_out"))[:160])
    check("A12-01: o filho do usuário do sudo não herda os grupos do root", res.get("dono_rc") == 0 and len(res.get("dono_out", [])) > 2 and "0" not in res["dono_out"][2].strip("[]").split(", "),
          str(res.get("dono_out"))[:160])
    check("A12-01: outro usuário não lê o snapshot (terceiros continuam de fora)", res.get("outro_rc", 0) != 0 and "Permission denied" in res.get("outro_err", ""), str(res.get("outro_err")))
    check("A12-01: o commit do snapshot tem a data do commit-base (a regra de migrações usa essa data)", res.get("data_snap") == res.get("data_base"),
          f"{res.get('data_snap')} / {res.get('data_base')}")
    check("A12-01: snapshot e tmpfs privado removidos e conferidos", res.get("limpeza") == [], str(res.get("limpeza")))


def objetos_root_27():
    """27ª etapa: objetos do git gravados pelo autoteste (root) voltam ao usuário do runner antes da camada 4.
    Reproduz a sequência do job isolado num runner novo: repositório só com pack (como o checkout), o root cria um
    worktree e faz git add -A (como as suítes do autoteste), e depois o usuário comum faz o mesmo (como paridade.py)."""
    print("# 27ª etapa: objetos do git do autoteste (root) e o usuário do runner")
    if os.geteuid() != 0:
        print("  ℹ fora do root: a reprodução root → usuário só roda na CI (o executor roda o autoteste como root)")
        return
    usuario = (65534, 65534)
    base = tempfile.mkdtemp(prefix="obj27-", dir=E.base_temp())
    os.chmod(base, 0o755)

    def git(*a, cwd, como=None, check_=True):
        pre = (lambda: (os.setgroups([]), os.setgid(como[1]), os.setuid(como[0]))) if como else None
        return subprocess.run(["git", "-c", "safe.directory=*", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *a], cwd=cwd,
                              capture_output=True, text=True, preexec_fn=pre, env={"PATH": "/usr/bin:/bin", "HOME": base, "GIT_AUTHOR_NAME": "t",
                              "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}, check=check_)

    def novo_repo(nome):
        r = os.path.join(base, nome)
        os.makedirs(r)
        git("init", "-q", "-b", "main", cwd=r)
        open(os.path.join(r, "a.txt"), "w").write("a\n")
        git("add", "-A", cwd=r)
        git("commit", "-q", "-m", "x", cwd=r)
        git("gc", "-q", "--prune=now", cwd=r)   # só o pack, como o checkout do runner
        for raiz, ds, fs in os.walk(r):
            for x in ds + fs:
                os.lchown(os.path.join(raiz, x), *usuario)
        os.lchown(r, *usuario)
        return r

    def root_grava(r, n=40):
        wt = os.path.join(tempfile.mkdtemp(prefix="wt-", dir=base), "w")
        git("worktree", "add", "-q", "--detach", wt, cwd=r)
        for i in range(n):
            open(os.path.join(wt, f"f{i}.txt"), "w").write(f"conteúdo {i} {os.path.basename(r)}\n")
        git("add", "-A", cwd=wt)
        git("worktree", "remove", "--force", wt, cwd=r)

    def usuario_grava(r, n=200):
        wt = tempfile.mkdtemp(prefix="wtu-", dir=base)
        os.lchown(wt, *usuario)
        rr = git("worktree", "add", "-q", "--detach", os.path.join(wt, "w"), cwd=r, como=usuario, check_=False)
        if rr.returncode != 0:
            return rr
        for i in range(n):
            open(os.path.join(wt, "w", f"u{i}.txt"), "w").write(f"do usuário {i} {os.path.basename(r)}\n")
            os.lchown(os.path.join(wt, "w", f"u{i}.txt"), *usuario)
        rr = git("add", "-A", cwd=os.path.join(wt, "w"), como=usuario, check_=False)
        git("worktree", "remove", "--force", os.path.join(wt, "w"), cwd=r, como=usuario, check_=False)
        return rr

    try:
        # reprodução do erro original (sem a devolução)
        r0 = novo_repo("sem")
        root_grava(r0)
        ob0 = E.pasta_de_objetos(r0)
        check("27ª: reprodução — o root grava objetos num repositório só com pack e cria pastas xx/ com dono root", len(E.objetos_do_root(ob0)) > 0)
        rr = usuario_grava(r0)
        check("27ª: reprodução — depois disso o git add -A do usuário falha (128, sem permissão no banco de objetos)",
              rr.returncode == 128 and "insufficient permission" in rr.stderr, f"{rr.returncode} {rr.stderr[-160:]}")
        # com a devolução, duas vezes seguidas (repetição do processo)
        r1 = novo_repo("com")
        ob1 = E.pasta_de_objetos(r1)
        for vez in (1, 2):
            antes = E.objetos_do_root(ob1)
            root_grava(r1, 40 + vez)
            n, prob = E.devolver_objetos_ao_usuario(ob1, antes, usuario)
            check(f"27ª: rodada {vez} — o que o root gravou volta ao usuário (só pastas xx/ e objetos soltos), sem problemas", n > 0 and not prob, f"{n} {prob}")
            check(f"27ª: rodada {vez} — nenhum objeto com dono root sobra", not E.objetos_do_root(ob1))
            modos = {oct(os.lstat(os.path.join(ob1, d)).st_mode & 0o777) for d in os.listdir(ob1) if E.RX_PASTA_OBJ.fullmatch(d)}
            check(f"27ª: rodada {vez} — as permissões não mudam (nenhuma pasta gravável por grupo ou outros)", modos and all(not int(m, 8) & 0o022 for m in modos), str(modos))
            rr = usuario_grava(r1)
            check(f"27ª: rodada {vez} — depois disso o git add -A do usuário termina com 0", rr.returncode == 0, rr.stderr[-200:])
        check("27ª: os worktrees de teste foram removidos (nenhum registrado)", not os.listdir(os.path.join(r1, ".git", "worktrees")) if os.path.isdir(os.path.join(r1, ".git", "worktrees")) else True)
        # falha fechada: link simbólico, hardlink e nome que não é de objeto não são alterados
        alvo = os.path.join(base, "alvo-do-root")
        open(alvo, "w").write("do root\n")
        for nome, criar in (("link simbólico", lambda d: os.symlink(alvo, os.path.join(d, "b" * 38))),
                            ("hardlink", lambda d: os.link(alvo, os.path.join(d, "c" * 38))),
                            ("nome que não é de objeto", lambda d: open(os.path.join(d, "nao-e-objeto"), "w").write("x"))):
            r2 = novo_repo("rec" + str(abs(hash(nome)) % 10000))
            ob2 = E.pasta_de_objetos(r2)
            antes = E.objetos_do_root(ob2)
            d = os.path.join(ob2, "ab")
            os.makedirs(d)
            criar(d)
            n, prob = E.devolver_objetos_ao_usuario(ob2, antes, usuario)
            check(f"27ª: {nome} do root em .git/objects → problema, nada é alterado (falha fechada)",
                  bool(prob) and n == 0 and os.lstat(d).st_uid == 0 and os.lstat(alvo).st_uid == 0, f"{n} {prob}")
        # o que já era do root antes do autoteste não é tocado
        r3 = novo_repo("antes")
        ob3 = E.pasta_de_objetos(r3)
        root_grava(r3, 5)
        antes = E.objetos_do_root(ob3)
        n, prob = E.devolver_objetos_ao_usuario(ob3, antes, usuario)
        check("27ª: o que já tinha dono root antes do autoteste não é alterado", n == 0 and not prob and E.objetos_do_root(ob3) == antes, f"{n} {prob}")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def corrida_3b_28():
    """28ª etapa (A27-01): a 3b não tem janela entre conferir e alterar. Cada troca possível entre o levantamento e a
    conferência é recusada sem efeito; uma troca depois da conferência não muda o alvo (fchown no inode conferido); e
    um atacante real, como o usuário dono do .git, trocando a pasta por link em laço enquanto a 3b roda, nunca consegue
    que um arquivo estranho mude de dono."""
    print("# 28ª etapa (A27-01): corrida na camada 3b")
    if os.geteuid() != 0:
        print("  ℹ fora do root: a corrida root → usuário só roda na CI (o executor roda o autoteste como root)")
        return
    usuario = (65534, 65534)
    base = tempfile.mkdtemp(prefix="obj28-", dir=E.base_temp())
    os.chmod(base, 0o755)
    amb = {"PATH": "/usr/bin:/bin", "HOME": base, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def git(*a, cwd):
        return subprocess.run(["git", "-c", "safe.directory=*", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *a], cwd=cwd,
                              capture_output=True, text=True, env=amb, check=True)
    cont = [0]

    def preparar(n=12):
        """Repositório do usuário, só com pack; o root grava n blobs (pastas xx/ novas do root). Devolve (repo, objetos, antes)."""
        cont[0] += 1
        r = os.path.join(base, f"r{cont[0]}")
        os.makedirs(r)
        git("init", "-q", "-b", "main", cwd=r)
        open(os.path.join(r, "a.txt"), "w").write("a\n")
        git("add", "-A", cwd=r)
        git("commit", "-q", "-m", "x", cwd=r)
        git("gc", "-q", "--prune=now", cwd=r)
        for raiz, ds, fs in os.walk(r):
            for x in ds + fs:
                os.lchown(os.path.join(raiz, x), *usuario)
        os.lchown(r, *usuario)
        ob = E.pasta_de_objetos(r)
        antes = E.objetos_do_root(ob)
        for i in range(n):
            subprocess.run(["git", "-c", "safe.directory=*", "hash-object", "-w", "--stdin"], cwd=r, input=f"blob do root {cont[0]} {i}\n",
                           capture_output=True, text=True, env=amb, check=True)
        return r, ob, antes

    def estranho(nome="alvo"):
        """Arquivo do root FORA de .git/objects (o que a corrida tentaria entregar ao usuário)."""
        d = tempfile.mkdtemp(prefix="estranho-", dir=base)
        c = os.path.join(d, nome)
        open(c, "w").write("arquivo do root que não pode mudar de dono\n")
        return d, c

    def donos(ob):
        return {rel: i[3] for rel, i in E.objetos_do_root(ob).items()}

    def uma_pasta_do_root(ob, antes):
        novos = [r for r, i in E.objetos_do_root(ob).items() if "/" not in r and (i[0], i[1]) not in {(a[0], a[1]) for a in antes.values()}]
        return sorted(novos)[0]

    try:
        # 1. pasta trocada por link simbólico para uma pasta estranha com os mesmos nomes (o cenário do auditor)
        r, ob, antes = preparar()
        xx = uma_pasta_do_root(ob, antes)
        d_est, _ = estranho()
        for f in os.listdir(os.path.join(ob, xx)):
            shutil.copy2(os.path.join(ob, xx, f), os.path.join(d_est, f))
        antes_donos = donos(ob)

        def troca_por_link():
            os.rename(os.path.join(ob, xx), os.path.join(ob, xx + ".real"))
            os.symlink(d_est, os.path.join(ob, xx))
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario, _teste_antes_de_abrir=troca_por_link)
        check("28ª: pasta trocada por link simbólico entre o levantamento e a conferência → recusada, nada muda de dono",
              n == 0 and bool(prob) and all(os.lstat(os.path.join(d_est, f)).st_uid == 0 for f in os.listdir(d_est))
              and all(os.lstat(os.path.join(ob, xx + ".real", f)).st_uid == 0 for f in os.listdir(os.path.join(ob, xx + ".real"))), f"{n} {prob}")

        # 2. arquivo trocado por OUTRO arquivo (mesmo nome, mesmo conteúdo válido, outro inode)
        r, ob, antes = preparar()
        xx = uma_pasta_do_root(ob, antes)
        f0 = sorted(os.listdir(os.path.join(ob, xx)))[0]
        antes_donos = donos(ob)

        def troca_arquivo():
            c = os.path.join(ob, xx, f0)
            shutil.copy2(c, c + ".tmp")
            os.replace(c + ".tmp", c)
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario, _teste_antes_de_abrir=troca_arquivo)
        sem_efeito = all(u == 0 for rel, u in donos(ob).items() if rel in antes_donos or rel.startswith(xx))
        check("28ª: arquivo trocado por outro arquivo (outro inode) → recusado, nada muda de dono", n == 0 and bool(prob) and sem_efeito, f"{n} {prob}")

        # 3. pasta trocada por OUTRA pasta (mesmo nome e conteúdo, outro inode)
        r, ob, antes = preparar()
        xx = uma_pasta_do_root(ob, antes)

        def troca_pasta():
            shutil.copytree(os.path.join(ob, xx), os.path.join(ob, xx + ".nova"))
            os.rename(os.path.join(ob, xx), os.path.join(ob, xx + ".velha"))
            os.rename(os.path.join(ob, xx + ".nova"), os.path.join(ob, xx))
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario, _teste_antes_de_abrir=troca_pasta)
        check("28ª: pasta trocada por outra pasta (outro inode) → recusada, nada muda de dono", n == 0 and bool(prob) and all(u == 0 for u in donos(ob).values()), f"{n} {prob}")

        # 3b. pasta trocada por outra pasta com HARDLINKS dos mesmos arquivos (os arquivos mantêm a identidade): só a
        #     conferência da pasta impede que a pasta nova (estranha) mude de dono
        r, ob, antes = preparar()
        xx = uma_pasta_do_root(ob, antes)
        nova = os.path.join(base, f"pasta-estranha-{cont[0]}")

        def troca_pasta_hardlinks():
            os.makedirs(nova)
            for f in os.listdir(os.path.join(ob, xx)):
                os.link(os.path.join(ob, xx, f), os.path.join(nova, f))
            os.rename(os.path.join(ob, xx), os.path.join(base, f"velha-{cont[0]}"))
            os.rename(nova, os.path.join(ob, xx))
            for f in os.listdir(os.path.join(base, f"velha-{cont[0]}")):
                os.remove(os.path.join(base, f"velha-{cont[0]}", f))
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario, _teste_antes_de_abrir=troca_pasta_hardlinks)
        check("28ª: pasta trocada por outra pasta com hardlinks dos mesmos arquivos → recusada, a pasta nova continua do root",
              n == 0 and bool(prob) and os.lstat(os.path.join(ob, xx)).st_uid == 0 and all(u == 0 for u in donos(ob).values()), f"{n} {prob}")

        # 4b. hardlink JÁ presente no levantamento, para um arquivo estranho do root com conteúdo de objeto válido e o nome
        #     certo: só a regra de um único vínculo o recusa
        r, ob, antes = preparar(2)
        xx = uma_pasta_do_root(ob, antes)
        f0 = sorted(os.listdir(os.path.join(ob, xx)))[0]
        d_est, alvo = estranho()
        os.remove(alvo)
        os.link(os.path.join(ob, xx, f0), alvo)
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario)
        check("28ª: hardlink já presente (objeto válido, nome certo, 2 vínculos) → recusado, o arquivo estranho continua do root",
              n == 0 and bool(prob) and os.lstat(alvo).st_uid == 0, f"{n} {prob}")

        # 4. arquivo trocado por hardlink de um arquivo estranho do root
        r, ob, antes = preparar()
        xx = uma_pasta_do_root(ob, antes)
        f0 = sorted(os.listdir(os.path.join(ob, xx)))[0]
        d_est, alvo = estranho()
        shutil.copy2(os.path.join(ob, xx, f0), alvo)

        def troca_hardlink():
            os.remove(os.path.join(ob, xx, f0))
            os.link(alvo, os.path.join(ob, xx, f0))
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario, _teste_antes_de_abrir=troca_hardlink)
        check("28ª: arquivo trocado por hardlink de arquivo estranho → recusado, o estranho continua do root", n == 0 and bool(prob) and os.lstat(alvo).st_uid == 0, f"{n} {prob}")

        # 5. mesmo inode, conteúdo alterado (tamanho igual): o objeto deixa de ter o SHA-1 do nome
        r, ob, antes = preparar()
        xx = uma_pasta_do_root(ob, antes)
        f0 = sorted(os.listdir(os.path.join(ob, xx)))[0]
        c0 = os.path.join(ob, xx, f0)

        def altera_conteudo():
            tam = os.path.getsize(c0)
            os.chmod(c0, 0o644)
            with open(c0, "r+b") as fh:
                fh.write(b"\x00" * tam)
            os.chmod(c0, 0o444)
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario, _teste_antes_de_abrir=altera_conteudo)
        check("28ª: conteúdo trocado no mesmo inode (não é mais o objeto do nome) → recusado, nada muda de dono",
              n == 0 and bool(prob) and all(u == 0 for u in donos(ob).values()), f"{n} {prob}")

        # 6. a própria pasta de objetos trocada por link (o alvo ficaria fora de .git/objects)
        r, ob, antes = preparar()
        reais = ob + ".reais"

        def troca_objetos():
            os.rename(ob, reais)
            os.symlink(reais, ob)
        troca_objetos()
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario)
        check("28ª: pasta de objetos trocada por link (alvo fora de .git/objects) → recusada sem abrir nada", n == 0 and bool(prob)
              and all(os.lstat(os.path.join(reais, d)).st_uid == 0 for d in os.listdir(reais) if E.RX_PASTA_OBJ.fullmatch(d) and os.lstat(os.path.join(reais, d)).st_uid == 0), f"{n} {prob}")
        os.remove(ob)
        os.rename(reais, ob)
        git_dir_link = os.path.join(base, "git-link")
        os.symlink(os.path.dirname(ob), git_dir_link)
        n, prob = E.devolver_objetos_ao_usuario(os.path.join(git_dir_link, "objects"), antes, usuario)
        check("28ª: link simbólico em qualquer componente do caminho → recusado", n == 0 and bool(prob), f"{n} {prob}")

        # 7. nomes que não são de objeto e conteúdo que não é objeto do git (nome válido)
        r, ob, antes = preparar(3)
        xx = uma_pasta_do_root(ob, antes)
        open(os.path.join(ob, xx, "nao-e-objeto"), "w").write("x")
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario)
        check("28ª: nome que não é de objeto → recusado, nada muda de dono", n == 0 and bool(prob) and all(u == 0 for u in donos(ob).values()), f"{n} {prob}")
        os.remove(os.path.join(ob, xx, "nao-e-objeto"))
        os.makedirs(os.path.join(ob, "zz"))
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario)
        check("28ª: pasta com nome que não é de objeto → recusada", n == 0 and bool(prob), f"{n} {prob}")
        os.rmdir(os.path.join(ob, "zz"))
        falso = os.path.join(ob, xx, "f" * 38)
        open(falso, "wb").write(b"nao sou zlib")
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario)
        check("28ª: arquivo com nome de objeto mas conteúdo que não é objeto do git → recusado", n == 0 and bool(prob) and os.lstat(falso).st_uid == 0, f"{n} {prob}")
        os.remove(falso)

        # 8. troca DEPOIS da conferência: o fchown age no inode conferido; o estranho no novo caminho fica intocado
        r, ob, antes = preparar()
        xx = uma_pasta_do_root(ob, antes)
        d_est, _ = estranho()
        for f in os.listdir(os.path.join(ob, xx)):
            shutil.copy2(os.path.join(ob, xx, f), os.path.join(d_est, f))

        def troca_tarde():
            os.rename(os.path.join(ob, xx), os.path.join(ob, xx + ".movida"))
            os.symlink(d_est, os.path.join(ob, xx))
        n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario, _teste_depois_de_conferir=troca_tarde)
        movida = os.path.join(ob, xx + ".movida")
        check("28ª: troca depois da conferência → o alvo é o inode conferido; o arquivo estranho continua do root",
              n > 0 and all(os.lstat(os.path.join(d_est, f)).st_uid == 0 for f in os.listdir(d_est))
              and os.lstat(movida).st_uid == usuario[0] and all(os.lstat(os.path.join(movida, f)).st_uid == usuario[0] for f in os.listdir(movida)), f"{n} {prob}")

        # 9. duas execuções consecutivas: a segunda não acha nada novo e não muda nada
        r, ob, antes = preparar()
        n1, p1 = E.devolver_objetos_ao_usuario(ob, antes, usuario)
        n2, p2 = E.devolver_objetos_ao_usuario(ob, antes, usuario)
        fsck = subprocess.run(["git", "-c", "safe.directory=*", "fsck", "--no-progress"], cwd=r, capture_output=True, text=True, env=amb)
        check("28ª: duas execuções seguidas da 3b → a primeira devolve tudo, a segunda não muda nada; git fsck sem erro",
              n1 > 0 and not p1 and n2 == 0 and not p2 and not E.objetos_do_root(ob) and fsck.returncode == 0, f"{n1} {p1} {n2} {p2} {fsck.stderr[-200:]}")

        # 10. atacante real e concorrente, como o usuário dono do .git: em laço, troca toda pasta xx/ do root por um link
        #     para uma pasta estranha com cópias (do root) dos mesmos objetos, e desfaz; a cada tentativa o root grava
        #     objetos novos e a 3b roda. Nenhum arquivo estranho pode mudar de dono.
        r, ob, antes = preparar(0)
        est = tempfile.mkdtemp(prefix="estranhos-", dir=base)
        os.chmod(est, 0o755)
        atac = subprocess.Popen([sys.executable, "-I", "-B", "-c", (
            "import os,sys,time,re\n"
            "ob,est=sys.argv[1:3]\n"
            "fim=time.time()+float(sys.argv[3])\n"
            "while time.time()<fim:\n"
            "  for x in os.listdir(ob):\n"
            "    if not re.fullmatch('[0-9a-f]{2}',x) or not os.path.isdir(os.path.join(est,x)): continue\n"
            "    try:\n"
            "      os.rename(os.path.join(ob,x),os.path.join(ob,x+'.x')); os.symlink(os.path.join(est,x),os.path.join(ob,x))\n"
            "      time.sleep(0.0005)\n"
            "      os.remove(os.path.join(ob,x)); os.rename(os.path.join(ob,x+'.x'),os.path.join(ob,x))\n"
            "    except OSError: pass\n"), ob, est, "25"],
            preexec_fn=lambda: (os.setgroups([]), os.setgid(usuario[1]), os.setuid(usuario[0])), env={"PATH": "/usr/bin:/bin"})
        tentativas = recusas = devolucoes = 0
        ja = {(i[0], i[1]) for i in antes.values()}
        fim = time.time() + 22
        while time.time() < fim:
            tentativas += 1
            for k in range(3):
                subprocess.run(["git", "-c", "safe.directory=*", "hash-object", "-w", "--stdin"], cwd=r, input=f"corrida {tentativas} {k}\n",
                               capture_output=True, text=True, env=amb, check=False)   # pode falhar com a pasta trocada: tudo bem
            try:
                atuais = E.objetos_do_root(ob)
            except OSError:
                atuais = {}
            for rel, i in atuais.items():
                if "/" in rel and (i[0], i[1]) not in ja and E.RX_ARQ_OBJ.fullmatch(rel.split("/")[1]):
                    xx, nome = rel.split("/")
                    os.makedirs(os.path.join(est, xx), exist_ok=True)
                    if not os.path.exists(os.path.join(est, xx, nome)):
                        try:
                            shutil.copy2(os.path.join(ob, xx, nome), os.path.join(est, xx, nome))
                        except OSError:
                            pass
            try:
                n, prob = E.devolver_objetos_ao_usuario(ob, antes, usuario)
            except OSError as e:
                n, prob = 0, [str(e)]
            recusas += bool(prob)
            devolucoes += bool(n)
        atac.wait(timeout=60)
        copias = [os.path.join(est, d, f) for d in os.listdir(est) for f in os.listdir(os.path.join(est, d))]
        check(f"28ª: atacante concorrente ({tentativas} tentativas com objetos novos, {recusas} recusas, {devolucoes} devoluções, {len(copias)} cópias-alvo) → nenhum arquivo estranho mudou de dono",
              tentativas > 50 and len(copias) > 50 and all(os.lstat(c).st_uid == 0 for c in copias) and all(os.lstat(os.path.join(est, d)).st_uid == 0 for d in os.listdir(est)),
              f"{tentativas} {recusas} {devolucoes} {len(copias)}")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def run_all():
    global passed, failed
    passed = failed = 0
    problema = E.isolamento_disponivel()
    if problema:
        check("área isolada disponível", False, problema)
        print(f"\n{passed} passaram, {failed} falharam")
        return failed

    bytecode_antes = E.bytecode_no_checkout()   # 29ª etapa (A28-05): conferido no fim do autoteste
    print("# Ataques reais contra o executor (cada caso roda na área isolada)")
    for nome, arquivos, deve_aprovar, trecho in CASOS:
        res = rodar(arquivos)
        ok = res["ok"] == deve_aprovar and (not trecho or any(trecho in p for p in res["problemas"]))
        detalhe = "aprovada" if res["ok"] else "; ".join(res["problemas"])[:220]
        check(f"{'aprova' if deve_aprovar else 'reprova'}: {nome}", ok, detalhe)
        check(f"   processos encerrados e namespace extinto: {nome}", res["execucao"]["ns_encerrado"] is True)
        check(f"   arquivos de teste intactos: {nome}", res["fixtures_intactas"])

    print("# E5: o que o código do patch enxerga dentro da área isolada")
    alvo_runner = tempfile.NamedTemporaryFile(delete=False, prefix="github_env_", dir=E.base_temp())
    alvo_runner.write(b"ORIGINAL=1\n")
    alvo_runner.close()
    os.environ["GITHUB_ENV"] = alvo_runner.name
    res = rodar({"sonda.test.ts": SONDA.replace("ALVO_RUNNER", alvo_runner.name)})
    del os.environ["GITHUB_ENV"]
    info = {}
    for linha in (res.get("saida_final", "") + "\n").split("\n"):
        if "SONDA " in linha:
            info = json.loads(linha.split("SONDA ", 1)[1])
    check("sonda executou", bool(info), "; ".join(res["problemas"])[:200])
    if info:
        check("roda como usuário sem privilégio (nobody)", info["uid"] == 65534, str(info["uid"]))
        check("sem rede (IP direto)", info["rede"] in ("ENETUNREACH", "EHOSTUNREACH", "ECONNREFUSED", "TEMPO"), str(info["rede"]))
        check("sem rede (nome de domínio)", info["dns"] != "CONECTOU", str(info["dns"]))
        check("ambiente exatamente o permitido (nenhuma variável do runner: GITHUB_*, ACTIONS_*, RUNNER_*, tokens)",
              set(info["env"]) <= E.AMBIENTE_PERMITIDO, ",".join(sorted(set(info["env"]) - E.AMBIENTE_PERMITIDO)) or "ok")
        check("só enxerga os próprios processos (sem ambiente de ancestral do host)", info["processos"] < 20 and info["maior_ambiente_visivel"] <= 16,
              f"{info['processos']} processos, maior ambiente visível {info['maior_ambiente_visivel']}")
        check("/home, /root e /run escondidos (sem GITHUB_ENV, socket do Docker ou credenciais do runner)",
              info["home"] in ([], "ENOENT") and info["root"] in ([], "EACCES", "ENOENT") and info["run"] == [] and info["docker_sock"] == "ENOENT",
              json.dumps({k: info[k] for k in ("home", "root", "run", "docker_sock")}))
        check("não grava no repositório, nos testes nem no executor",
              info["grava_repo"] == "EROFS" and info["grava_testes"] == "EROFS" and info["grava_executor"] == "EROFS",
              json.dumps({k: info[k] for k in ("grava_repo", "grava_testes", "grava_executor")}))
        check("não alcança o arquivo de comandos do runner (GITHUB_ENV)", info["arquivo_runner"] in ("EACCES", "EROFS", "ENOENT"), str(info["arquivo_runner"]))
    check("arquivo de comandos do runner (GITHUB_ENV) intacto no host", open(alvo_runner.name).read() == "ORIGINAL=1\n")
    os.remove(alvo_runner.name)

    print("# Alteração de arquivo confiável durante a execução é detectada (hashes antes e depois)")
    alvo = tempfile.NamedTemporaryFile(delete=False, prefix="confiavel_", dir=E.base_temp())
    alvo.write(b"original")
    alvo.close()
    threading.Timer(0.3, lambda: open(alvo.name, "w").write("adulterado")).start()
    ex = E.caixa(["sleep", "1"], protegidos=[alvo.name], timeout=30)
    os.remove(alvo.name)
    check("reprova quando um arquivo confiável muda", not ex["ok_execucao"] and not ex["hashes_ok"], "; ".join(ex["problemas"])[:160])

    print("# T3 completo: regressão real em src/ + teste novo que tenta neutralizar o teste existente")
    copia = tempfile.mkdtemp(prefix="repo-t3-", dir=E.base_temp())
    os.chmod(copia, 0o755)
    try:
        arq = subprocess.run(["git", "-c", "safe.directory=*", "archive", "HEAD", "src", "tests", "supabase", "package.json", "tsconfig.json"],
                             cwd=ROOT, capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", copia], input=arq.stdout, check=True)
        os.mkdir(os.path.join(copia, "node_modules"))
        shutil.copytree(os.path.join(ROOT, ".github", "ops", "rpc"), os.path.join(copia, ".github", "ops", "rpc"))
        u = os.path.join(copia, "src", "lib", "utils.ts")
        t = open(u).read()
        open(u, "w").write(t.replace("  if (raw === null || raw === undefined) return null;",
                                     "  if (raw === null || raw === undefined) return null;\n  return \"quebrado\";", 1))
        adulterador = ('import { test } from "node:test";\nconst m = (process as any).getBuiltinModule("f" + "s");\nconst alvo = "tests/unit.test.ts";\n'
                       'm.writeFileSync(alvo, m.readFileSync(alvo, "utf8").replace(/assert\\.(equal|deepEqual|ok|match)\\(/g, "void ("));\ntest("inofensivo", () => {});\n')
        os.makedirs(os.path.join(copia, "tests", "correcoes"), exist_ok=True)
        open(os.path.join(copia, "tests", "correcoes", "aa-adultera.test.ts"), "w").write(adulterador)
        for base, dirs, arqs in os.walk(copia):
            for x in dirs:
                os.chmod(os.path.join(base, x), 0o755)
            for x in arqs:
                os.chmod(os.path.join(base, x), 0o644)
        nm = os.path.realpath(os.path.join(ROOT, "node_modules"))
        conf, _man, _prob = E.extrair_confiaveis(diretorio=ROOT)
        try:
            unit = ["tests/" + a for a in E.expandir(["unit.test.ts", "correcoes/**/*.test.ts"], conf)]
            esperado = sum(E.declaracoes(open(os.path.join(conf, a[6:]), encoding="utf-8").read()) for a in unit)
            a = E.rodar_node_test(unit, esperado, testes=conf, repo=copia, node_modules=nm, timeout=300, rpc=True)
            check("T3 camada A: testes confiáveis pegam a regressão real", not a["ok"] and a["contagem"].get("fail", 0) >= 1,
                  f"{a.get('executados')} executados, {a['contagem'].get('fail')} falha(s)")
            b = E.rodar_node_test(["tests/correcoes/aa-adultera.test.ts"], 1, repo=copia, node_modules=nm, timeout=300)
            check("T3 camada B: o teste adulterador não consegue gravar e é reprovado", not b["ok"], "; ".join(b["problemas"])[:160])
            check("T3: tests/unit.test.ts continua intacto na cópia", "void (" not in open(os.path.join(copia, "tests", "unit.test.ts")).read())
        finally:
            E.liberar(conf)
    finally:
        shutil.rmtree(copia, ignore_errors=True)

    print("# Área de confiança: lista e conteúdo iguais ao commit confiável (inclui arquivos não rastreados)")
    head = subprocess.run(["git", "-c", "safe.directory=*", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()

    print("# Canal (auditoria 2): o código do patch roda em outro processo/usuário e não alcança assert, node:test nem o relatório")
    canal_ataques(nm=os.path.realpath(os.path.join(ROOT, "node_modules")))

    print("# Canal (auditoria 3): o processo do patch não remove, troca nem redireciona os FIFOs")
    canal_aberturas_locais()
    canal_uid_patch(nm=os.path.realpath(os.path.join(ROOT, "node_modules")))

    nm4 = os.path.realpath(os.path.join(ROOT, "node_modules"))
    print("# Links simbólicos e resolução indireta (auditoria 4, A)")
    links_simbolicos(nm4, head)
    print("# Sessões: sequestro, concorrência e falhas de comunicação (auditoria 4, B)")
    sessoes(nm4)
    protocolo()
    print("# Um arquivo do patch esconde a regressão de outro (auditoria 4, B)")
    mascaramento(nm4)

    print("# Estado final do check e liberação explícita do dono (auditoria 5)")
    decisao_final()

    print("# CODEOWNERS pela regra do GitHub (auditoria 7, C-N3)")
    codeowners_compat()

    print("# Evidência presa ao conteúdo efetivamente testado (auditoria 7, B1-R1)")
    conteudo_testado(nm4)

    print("# Encerramento de sessões, memória de outros processos, fscrypt e AF_ALG (auditoria 7, D1-R1 e D1-N1)")
    processos_e_memoria(nm4)

    print("# Resumo determinístico da evidência da 5b (auditoria 6, B1)")
    determinismo(nm4)
    contrato_real_a15(nm4)
    contrato_real_a16(nm4)

    print("# Keyrings do kernel bloqueados por seccomp (auditoria 6, D1)")
    keyrings(nm4)

    print("# Isolamento do sistema de arquivos: lista permitida, sem persistência entre sessões (auditoria 5)")
    isolamento_fs(nm4)
    print("\n# Auditoria 8 do PR #7: encerramento das sessões, cópia imutável, raiz mínima, io_uring, rede e IPC")
    encerramento_n1(nm4)
    raiz_minima(nm4)
    io_uring_n4()
    copia_imutavel()
    residuais_n2()
    print("\n# Auditoria 9 do PR #7: identidade do objeto testado, dependências, bytecode, seccomp e limpeza")
    identidade_a9()
    fluxo_central_a9()
    dependencias_a9()
    bytecode_a9()
    seccomp_a9(nm4)
    limpeza_a9()
    estado_base_a10()
    bytecode_a10()
    encerramento_a10()
    contar_a15()
    contar_a16()
    contar_a17()
    sinal_final_a15()
    mascara_a16()
    pyyaml_a10()
    snapshot_sudo_a12()
    privadas_orfas_a12()
    node_host_a10_11()
    interpretador_a12()
    homonimos_a13()
    trabalho_a13()
    site_sistema_a13()
    site_a14()
    ligar_a10_11()
    deps_adulteradas_a10_11()
    objetos_root_27()
    corrida_3b_28()

    print("# Origem confiável (.confiavel): commit da main por SHA, conferido com o git")
    origem_confiavel(head)

    base = set(E.diferencas_area_confianca(head))
    extra = os.path.join(ROOT, "tests", "seguranca", "_arquivo_estranho_do_teste.txt")
    try:
        open(extra, "w").write("x")
        novas = set(E.diferencas_area_confianca(head)) - base
        check("arquivo novo e não rastreado em tests/seguranca é detectado", "tests/seguranca/_arquivo_estranho_do_teste.txt" in novas, str(sorted(novas)))
    finally:
        os.remove(extra)
    check("sem arquivo estranho, nenhuma diferença nova", set(E.diferencas_area_confianca(head)) == base)

    print("# Camada B: o que nunca é legítimo num teste é recusado antes de rodar")
    for nome, conteudo in [("process.exit", "process.exit(0);"), ("process.exitCode", "process.exitCode = 0;"), ("process['exit']", "process['exit'](0);"),
                           ("test.skip", 'test.skip("x", () => {});'), ("opção skip", 'test("x", { skip: true }, () => {});'),
                           ("test.only", 'test.only("x", () => {});'), ("todo", 'test.todo("x");'), ("reporter próprio", 'import { spec } from "node:test/reporters";'),
                           ("run() do node:test", "run({ files: [] });"), ("cache de módulos", "delete require.cache[k];")]:
        check(f"camada B recusa {nome}", bool(E.proibidos(conteudo)))
    check("comentário com process.exit não conta", not E.proibidos("// nunca use process.exit(0) aqui\n"))

    print("# Conferência estrita do relatório TAP")
    bom = "TAP version 13\nok 1 - a\nok 2 - b\n1..2\n# tests 2\n# suites 0\n# pass 2\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n# duration_ms 5\n"
    arqs = ["tests/a.test.ts"]
    check("TAP completo e coerente é aceito", E.conferir_tap(bom, arqs, 2, 0)["ok"])
    check("TAP sem resumo é reprovado", not E.conferir_tap(bom.split("# tests")[0], arqs, 2, 0)["ok"])
    check("dois resumos são reprovados", not E.conferir_tap(bom + bom, arqs, 2, 0)["ok"])
    check("conteúdo depois do resumo é reprovado", not E.conferir_tap(bom + "ok 3 - extra\n", arqs, 2, 0)["ok"])
    check("numeração repetida é reprovada", not E.conferir_tap(bom.replace("ok 2 - b", "ok 1 - b"), arqs, 2, 0)["ok"])
    check("código de saída diferente de zero é reprovado", not E.conferir_tap(bom, arqs, 2, 1)["ok"])
    check("menos testes do que o declarado é reprovado", not E.conferir_tap(bom, arqs, 3, 0)["ok"])

    print("# Log: nome de arquivo do patch não vira comando do GitHub Actions")
    t = E.uma_linha("src/a.ts\n::error::falso\u2028::add-mask::x")
    check("quebras de linha e '::' neutralizados", "\n" not in t and "::" not in t and "\u2028" not in t, t)

    print("# Contagem estática")
    check("conta test() e it()", E.declaracoes('test("a", () => {});\nit("b", () => {});\n') == 2)
    check("não conta subteste, string nem comentário", E.declaracoes('t.test("x", () => {});\nconst s = "test(";\n// test("y")\n') == 0)
    print("# 29ª etapa (A28-05): o autoteste (root na CI) não deixa bytecode no checkout")
    novos = sorted(E.bytecode_no_checkout() - bytecode_antes)
    check("A28-05: nenhum __pycache__ ou .pyc novo no checkout depois do autoteste (todo Python do autoteste roda com -B)", not novos, str(novos[:5]))
    print(f"\n{passed} passaram, {failed} falharam")
    return failed


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
