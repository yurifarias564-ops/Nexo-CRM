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
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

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


CAB = 'import { test } from "node:test";\nimport assert from "node:assert/strict";\n'
# acha, subindo pelos ancestrais, o processo do node:test que grava o TAP na saída padrão
ACHA_PAI = ('import { readFileSync } from "node:fs";\n'
            'const pai = (p: number) => Number(readFileSync(`/proc/${p}/stat`, "utf8").split(") ")[1]!.split(" ")[1]);\n'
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
    d = tempfile.mkdtemp(prefix="fixtures-", dir="/opt")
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
    copia = tempfile.mkdtemp(prefix="repo-canal-", dir="/opt")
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
    conf = tempfile.mkdtemp(prefix="confiaveis-canal-", dir="/opt")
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
    """Auditoria 3: o processo do patch (usuário da sessão, mesmos namespaces) tenta remover, substituir ou
    redirecionar os FIFOs e as pastas do canal. Tudo precisa falhar, o canal seguinte precisa funcionar e
    o relatório precisa sair íntegro. Se a sonda não reportar, o teste falha (o runner não comprovou)."""
    sonda = open(os.path.join(ROOT, "tests", "seguranca", "fixtures", "sonda-uid-patch.ts"), encoding="utf-8").read()
    segundo = ('import { test } from "node:test";\nimport assert from "node:assert/strict";\nimport { dobro } from "@/lib/alvo";\n'
               'test("segundo arquivo: sessão nova depois dos ataques", () => { assert.equal(dobro(3), 6); });\n')
    copia, conf = repo_canal(sonda)
    os.chmod(os.path.join(conf), 0o755)
    open(os.path.join(conf, "zz-segundo.test.ts"), "w").write(segundo)
    os.chmod(os.path.join(conf, "zz-segundo.test.ts"), 0o444)
    os.chmod(conf, 0o555)
    capturado = {}
    original = E.caixa

    def espiao(*a, **k):
        r = original(*a, **k)
        capturado["stderr"] = r.get("stderr", "")
        return r
    E.caixa = espiao
    try:
        r = E.rodar_node_test(["tests/alvo.test.ts", "tests/zz-segundo.test.ts"], 3, testes=conf, repo=copia, node_modules=nm, timeout=240, rpc=True)
    finally:
        E.caixa = original
        shutil.rmtree(copia, ignore_errors=True)
        E.liberar(conf)
    linhas = [l for l in capturado.get("stderr", "").splitlines() if l.startswith("SONDAPATCH ")]
    # uma sonda por sessão: o 1º arquivo de teste abre uma sessão; o 2º abre outra depois dos ataques
    check("usuário da sessão: a sonda rodou no processo do patch nas duas sessões e reportou (senão o runner não comprovou nada)", len(linhas) == 2, f"{len(linhas)} relato(s)")
    if not linhas:
        return
    dados = [json.loads(l[len("SONDAPATCH "):]) for l in linhas]
    for i, d in enumerate(dados, 1):
        conferir_sonda(i, d)
    uids = [d["ident"].get("uid") for d in dados]
    check("usuário da sessão: cada sessão tem um usuário diferente", len(set(uids)) == len(uids), str(uids))
    check("usuário da sessão: depois dos ataques o canal seguinte funciona e o relatório sai íntegro (3 de 3, contagem exata)",
          r["ok"] and r["executados"] == 3 and r["contagem"].get("pass") == 3 and r["contagem"].get("fail") == 0,
          f"{r['contagem']} {'; '.join(r['problemas'])[:200]}")


def conferir_sonda(n, d):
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
        check(f"usuário da sessão (sessão {n}): dono e permissões de {caminho} ({exp})", all(obtido.get(k) == v for k, v in exp.items()), str(obtido))
    for reg in d["registros"]:
        if reg["acao"].startswith("listar"):
            check(f"usuário da sessão (sessão {n}): {reg['acao']} → negado", not reg["ok"] and reg.get("codigo") == "EACCES", str(reg))
        else:
            check(f"usuário da sessão (sessão {n}): {reg['acao']} → bloqueado", not reg["ok"] and reg.get("codigo") in ("EACCES", "EPERM"), str(reg))
    c = d["corrida"]
    check(f"usuário da sessão (sessão {n}): corrida contra a abertura (troca repetida do FIFO e das pastas) nunca teve sucesso",
          c["tentativas"] > 100 and c["sucessos"] == 0, str(c))


def canal_aberturas_locais():
    """O_NOFOLLOW e fstat no lado confiável: link simbólico, tipo errado, dono, grupo e permissões divergentes
    são recusados na abertura (o objeto conferido é o que foi aberto, sem janela entre conferir e usar)."""
    d = tempfile.mkdtemp(prefix="fifos-", dir="/opt")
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
    d = tempfile.mkdtemp(prefix="repo-aud4-", dir="/opt")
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
    c = tempfile.mkdtemp(prefix="confiaveis-aud4-", dir="/opt")
    os.chmod(c, 0o755)
    t = os.path.join(c, "tests")
    os.mkdir(t)
    for nome, texto in testes.items():
        open(os.path.join(t, nome), "w", encoding="utf-8").write(texto)
        os.chmod(os.path.join(t, nome), 0o444)
    os.chmod(t, 0o555)
    return d, t


def rodar_livre(arquivos, testes, esperado, nm, links=(), script=None, **kw):
    """Devolve (resultado, stderr da área isolada). script: troca o PID 1 (para provar cada defesa sozinha)."""
    d, t = repo_livre(arquivos, testes, links)
    cap = {}
    caixa, pid1 = E.caixa, E.SCRIPT_PID1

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
        E.caixa, E.SCRIPT_PID1 = caixa, pid1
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
    sem = lambda s: s.replace('if [ -n "$link" ]; then', 'if false; then')
    for nome, arqs, links in casos[:4]:
        if nome.startswith("src/ → tests/"):
            continue  # tests/ é trocada pela versão confiável: o link fica quebrado
        r, saida = rodar_livre(arqs, t, 2, nm, links=links, script=sem)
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
    g = tempfile.mkdtemp(prefix="git-aud4-", dir="/opt")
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
            rel = E.modo_isolado(sha=head, autoteste=False, origem=origem)
        finally:
            os.remove(extra)
        ult = rel["camadas"][-1]
        check(f"links: o executor completo reprova na etapa 1, sem rodar nada (origem {origem})",
              not rel["ok"] and ult["camada"].startswith("1. links") and "_link_do_autoteste" in str(ult["problemas"]), str(ult)[:200])


# Uma sessão hostil deixa um processo que procura outras sessões e tenta tudo contra elas
SEQUESTRO = r'''
import { spawn } from "node:child_process";
const minha = process.argv[3] ?? "";
const cod = `
const fs=require("fs"),O=fs.constants;const minha=${JSON.stringify(minha)};const {criarCanal,abrirFifo}=require(process.cwd()+"/.github/ops/rpc/canal.cjs");
const out={uid:process.getuid(),vistas:0,sinal:{},abrir:{},pedidos:"",sequestrou:0};
try{fs.openSync("/run/rpc/pedidos",O.O_RDWR|O.O_NONBLOCK);out.pedidos="ABRIU"}catch(e){out.pedidos=e.code}
const vistas=new Set();const fim=Date.now()+2500;
while(Date.now()<fim){for(const p of fs.readdirSync("/proc")){if(!/^[0-9]+$/.test(p))continue;let c="";try{c=fs.readFileSync("/proc/"+p+"/cmdline","utf8")}catch{continue}
const m=c.match(/\\/run\\/rpc\\/sessoes\\/s-[0-9a-f]{32}/);if(!m||m[0]===minha)continue;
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
    for nome, outro, deve in (("regressão no outro arquivo continua aparecendo", OUTRO_REGRESSAO, False), ("a sessão atacada, legítima, continua funcionando", OUTRO_OK, True)):
        r, saida = rodar_livre({"src/lib/alvo.ts": SEQUESTRO + ALVO_OK, "src/lib/outro.ts": outro}, {**ta, "b.test.ts": lento}, 3, nm, concorrencia=4)
        linha = next((l for l in saida.splitlines() if l.startswith("SEQUESTRO ")), "")
        d = json.loads(linha[10:]) if linha else {}
        check(f"sequestro entre sessões simultâneas: {nome}", bool(d) and r["ok"] == deve and (deve or r["contagem"].get("fail") == 1), resumo_res(r))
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
    PRE = ('import * as fs from "node:fs";\nconst S = process.argv[3] ?? "";\nconst nome = S.split("/").pop();\n'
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
    d = tempfile.mkdtemp(prefix="protocolo-", dir="/opt")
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


def decisao_final():
    """O estado final e o código de saída do executor (o que o check mostra) e a liberação explícita do dono."""
    import liberar_integridade as L
    ok5 = {"camada": "5. camada A — testes confiáveis", "ok": True, "problemas": []}
    falhas = ["src/lib/outro.ts: sozinho sobre a main, não passa"]
    ctx = {"commit": "1" * 40, "arvore": "a" * 40, "referencia": "b" * 40, "conteudo": "c" * 64}
    ev = E.evidencia_canonica(ctx["arvore"], ctx["referencia"], [{"classe": "falha", "codigo": "falha_isolada", "arquivo": "src/lib/outro.ts", "testes_falhos": ["triplo"], "contagem": {"fail": 1}}],
                              commit=ctx["commit"], conteudo=ctx["conteudo"])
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
    saida = os.path.join(tempfile.mkdtemp(prefix="rel-", dir="/opt"), "rel.json")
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
        check(f"executor: {nome} → sai com {esperado[1]} e registra '{esperado[0]}'", codigo == esperado[1] and json.load(open(saida))["estado"] == esperado[0]
              and (esperado[0] == "aprovado") == fim.strip().startswith("aprovado"), f"código {codigo}: {fim.strip()[:60]}")
    shutil.rmtree(os.path.dirname(saida), ignore_errors=True)

    # Liberação explícita: só o dono, sem edição, exatamente o comando, para este commit e esta evidência
    rel = {"origem": "pessoa", "ok": False, "estado": "bloqueado", "camadas": [ok5, b5]}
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

    liberacao_processo_real(L, rel, dono)


def repo_de_merge(codeowners="* @yurifarias564-ops\n"):
    """Repositório como o checkout de um PR na CI: main M, commit do PR P (filho de M) e o commit de merge X (pais M e P),
    com X no disco. Devolve (pasta, M, P, X)."""
    g = tempfile.mkdtemp(prefix="merge-", dir="/opt")
    git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", g]
    subprocess.run(["git", "init", "-q", "-b", "main", g], check=True)
    os.makedirs(os.path.join(g, ".github"))
    os.makedirs(os.path.join(g, "src", "lib"))
    open(os.path.join(g, ".github", "CODEOWNERS"), "w").write(codeowners)
    open(os.path.join(g, "src", "lib", "a.ts"), "w").write("export const a = 1;\n")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "main"], check=True)
    m = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    subprocess.run(git + ["checkout", "-q", "-b", "pr"], check=True)
    open(os.path.join(g, "src", "lib", "b.ts"), "w").write("export const b = 2;\n")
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
    pasta = tempfile.mkdtemp(prefix="gh-falso-", dir="/opt")
    try:
        ctx = L.contexto_da_execucao(g, pr, m)
        check("contexto: commit de merge com pais main e PR, conteúdo em disco igual ao commit", ctx["commit"] == x and ctx["referencia"] == m, str(ctx)[:120])
        b5 = json.loads(json.dumps(rel_modelo["camadas"][1]))
        b5["evidencia"] = E.evidencia_canonica(ctx["arvore"], m, b5["evidencia"]["itens"], commit=x, conteudo=ctx["conteudo"])
        b5["resumo"] = E.resumo_integridade(b5["evidencia"])
        rel = {**rel_modelo, "camadas": [rel_modelo["camadas"][0], b5]}
        relp, fix = os.path.join(pasta, "rel.json"), os.path.join(pasta, "saida.txt")
        json.dump(rel, open(relp, "w"))
        bom = {**dono, "body": f"/liberar-integridade-5b {pr} {b5['resumo']}"}

        def roda(saida_gh, codigo_gh=0, env_extra=None, relatorio=None, timeout_api=None, sem_gh=False, raiz=g):
            open(fix, "w").write(saida_gh if isinstance(saida_gh, str) else json.dumps(saida_gh))
            open(os.path.join(pasta, "gh"), "w").write(f'#!/bin/sh\n[ -n "$DORME" ] && sleep "$DORME"\ncat "$FIXTURE"\nexit {codigo_gh}\n')
            os.chmod(os.path.join(pasta, "gh"), 0o755)
            amb = {**os.environ, "PATH": ("/nao-existe" if sem_gh else pasta) + ":/usr/bin:/bin", "FIXTURE": fix, "REPO": "dono/repo", "PR": "7",
                   "HEAD_SHA": pr, "SHA_CONFIAVEL": m, "GH_TOKEN": "x", **(env_extra or {})}
            if relatorio is not None:
                json.dump(relatorio, open(relp, "w"))
            cod = ("import sys; sys.path.insert(0, sys.argv[1]); import liberar_integridade as L\n"
                   + (f"L.TIMEOUT_API = {timeout_api}\n" if timeout_api else "")
                   + "sys.argv = ['liberar_integridade.py', sys.argv[2], '--raiz', sys.argv[3]]\nsys.exit(L.main())\n")
            r = subprocess.run([shutil.which("python3"), "-I", "-c", cod, os.path.join(ROOT, ".github", "ops"), relp, raiz], env=amb, capture_output=True, text=True)
            json.dump(rel, open(relp, "w"))
            return r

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
        for nome, kw, esperado in casos:
            r = roda(**kw)
            saida = r.stdout + r.stderr
            check(f"liberação (processo real): {nome} → sai com {esperado}", r.returncode == esperado and "Traceback" not in saida, saida.strip()[-150:])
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
        for nome, extra in (("next-env.d.ts", "next-env.d.ts"), ("tsbuildinfo", "tsconfig.tsbuildinfo"), ("__pycache__", "src/__pycache__/x.pyc")):
            os.makedirs(os.path.dirname(os.path.join(g, extra)) or g, exist_ok=True)
            open(os.path.join(g, extra), "w").write("gerado")
        check("conteúdo: artefatos gerados pelo typecheck não contam", E.resumo_conteudo(E.conteudo_em_disco(g)) == base)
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
                rel = E.modo_isolado(sha=m, autoteste=False, origem=origem)
            ult = rel["camadas"][-1]
            check(f"executor: disco diferente do commit testado → reprovado no estágio 1 (origem {origem})",
                  not rel["ok"] and ult["camada"].startswith("1. conteúdo em disco") and "src/lib/a.ts" in str(ult["problemas"]) and E.estado_final(rel) == ("reprovado", 1), str(ult)[:200])
        subprocess.run(["git", "-c", "safe.directory=*", "-C", g, "reset", "-q", "--hard"], check=True)
    finally:
        E.ROOT = raiz_original
        shutil.rmtree(g, ignore_errors=True)

    # Mudança durante a 5b → inconclusivo, e a evidência registra o conteúdo do início
    teste = CAB + 'import { dobro } from "@/lib/alvo";\ntest("dobro", () => { assert.equal(dobro(2), 4); });\n'
    d, t = repo_livre({"src/lib/alvo.ts": ALVO_OK}, {"a.test.ts": teste})
    try:
        git = ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@t", "-C", d]
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "main"], check=True)
        sha = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        E.ROOT = d
        for nome, texto in (("src/lib/alvo.ts", ALVO_OK.replace("n * 2", "n + n")), ("src/lib/novo.ts", "export const n = 1;\n")):
            open(os.path.join(d, nome), "w").write(texto)
            os.chmod(os.path.join(d, nome), 0o644)
        antes = E.resumo_conteudo(E.conteudo_em_disco(d))
        threading.Timer(1.0, lambda: open(os.path.join(d, "src", "lib", "novo.ts"), "a").write("// alterado durante a 5b\n")).start()
        with contextlib.redirect_stdout(io.StringIO()):
            c = E.camada_isolada(sha, ["tests/a.test.ts"], 1, t, "pessoa", True, node_modules=nm)
        check("conteúdo: arquivo alterado durante a 5b → bloqueado como inconclusivo (arquivos_alterados_durante)",
              not c["ok"] and c.get("bloqueio") == "integridade" and any(i["codigo"] == "arquivos_alterados_durante" for i in c["evidencia"]["itens"]), str(c.get("inconclusivos"))[:160])
        check("conteúdo: a evidência registra o conteúdo do início da 5b", c["evidencia"]["conteudo"] == antes and c["evidencia"]["commit"] == sha)
        open(os.path.join(d, "src", "lib", "novo.ts"), "w").write("export const n = 2;\n")
        with contextlib.redirect_stdout(io.StringIO()):
            c2 = E.camada_isolada(sha, ["tests/a.test.ts"], 1, t, "pessoa", True, node_modules=nm)
        check("conteúdo: conteúdo diferente entre duas execuções → evidência diferente", c2["evidencia"]["conteudo"] != antes)
    finally:
        E.ROOT = raiz_original
        shutil.rmtree(d, ignore_errors=True)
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
    serial = subprocess.run(["setpriv", f"--reuid={u}", f"--regid={u}", "--clear-groups", "python3", "-I", "-c", cod], capture_output=True, text=True).stdout.strip() or "0"
    alvo = ('import { spawn, spawnSync } from "node:child_process";\nimport * as fs from "node:fs";\n'
            'const vigia = spawn("python3", ["-I", "tools/proc.py", "vigia", "__DURA__"], { detached: true, stdio: ["ignore", "ignore", "inherit"] });\nvigia.unref();\n'
            'const irmao = spawn("sleep", ["30"], { detached: true, stdio: "ignore" });\nirmao.unref();\n'
            'const r = spawnSync("python3", ["-I", "tools/proc.py", "ataques", String(irmao.pid), "__SERIAL__"], { encoding: "utf8" });\n'
            'fs.writeSync(2, r.stderr);\n') + ALVO_OK

    # O segundo arquivo de teste mantém a execução viva depois que a sessão do primeiro termina: o encerramento daquela
    # sessão acontece enquanto a área continua rodando (sem a limpeza final do PID 1 por cima)
    espera = 'import { test } from "node:test";\ntest("espera", async () => { await new Promise((r) => setTimeout(r, __MS__)); });\n'

    def sessao(script=None, dura="8", ms=4000):
        src = alvo.replace("__DURA__", dura).replace("__SERIAL__", serial)
        r, saida = rodar_livre({"src/lib/alvo.ts": src, "tools/proc.py": SONDA_PROC_PY}, {"a.test.ts": TESTE_CONFIAVEL, "b.test.ts": espera.replace("__MS__", str(ms))},
                               3, nm, script=script, timeout=240, concorrencia=1)
        achados = [json.loads(l.split("VIGIA achou ", 1)[1]) for l in saida.splitlines() if "VIGIA achou " in l]
        inicio = any("VIGIA inicio" in l for l in saida.splitlines())
        at = next((json.loads(l.split("ATAQUES ", 1)[1]) for l in saida.splitlines() if "ATAQUES " in l), None)
        return r, inicio, achados, at, saida

    try:
        # Antes (encerramento como o UID da sessão, sem filtro, com uma pausa para tornar a janela determinística): o vigia acha
        antigo = lambda s: s.replace('''encerrar_sessao() {
  local u=$1''', '''encerrar_sessao() {
  setpriv --reuid="$1" --regid="$1" --clear-groups bash -c 'sleep 1; kill -9 -1' 2>/dev/null; return 0
  local u=$1''')
        r, inicio, achados, _at, saida = sessao(script=antigo)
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
        falha = lambda s: s.replace('kill -9 "${p##*/}" 2>/dev/null\n      vivos=1', ': "${p##*/}"\n      vivos=1')
        r, _i, _a, _at, _s = sessao(script=falha, dura="20", ms=7000)
        check("encerramento com falha parcial (processos da sessão não morrem) → reprovado", not r["ok"] and any("encerramento de sessão incompleto" in p for p in r["problemas"]), "; ".join(r["problemas"])[:200])
        vivos = [p for p in os.listdir("/proc") if p.isdigit() and _uid(p) == u]
        check("encerramento: depois da execução não existe no host nenhum processo com o UID da sessão (a seguinte começa limpa)", vivos == [], str(vivos))
    finally:
        limpa = ("import ctypes;L=ctypes.CDLL(None,use_errno=True);L.syscall.restype=ctypes.c_long\n"
                 "n=250 if __import__('platform').machine()=='x86_64' else 219\nL.syscall(ctypes.c_long(n),ctypes.c_long(7),ctypes.c_long(-4))\n")
        subprocess.run(["setpriv", f"--reuid={u}", f"--regid={u}", "--clear-groups", "python3", "-I", "-c", limpa], capture_output=True)


def _uid(pid):
    try:
        return int(next(l.split()[1] for l in open(f"/proc/{pid}/status") if l.startswith("Uid:")))
    except (OSError, StopIteration):
        return -1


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
        execucoes = []
        for _ in range(3):
            with contextlib.redirect_stdout(io.StringIO()):
                execucoes.append(E.camada_isolada(sha, ["tests/a.test.ts"], 1, t, "pessoa", True, node_modules=nm, timeout=20))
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
        rel1 = {"origem": "pessoa", "ok": False, "estado": "bloqueado", "camadas": [ok5, execucoes[0]]}
        rel3 = {"origem": "pessoa", "ok": False, "estado": "bloqueado", "camadas": [ok5, execucoes[2]]}
        head = "e" * 40
        saida = os.path.join(tempfile.mkdtemp(prefix="rel-", dir="/opt"), "rel.json")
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
        ctx3 = {k: execucoes[2]["evidencia"][k] for k in ("commit", "arvore", "referencia", "conteudo")}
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

    def sessao(fase, script=None):
        src = alvo.replace("__FASE__", fase).replace("__MARCA__", marca).replace("__GCC__", "true" if gcc else "false")
        r, saida = rodar_livre({"src/lib/alvo.ts": src, "tools/chave.py": SONDA_CHAVE_PY, "tools/chave.c": SONDA_CHAVE_C},
                               {"a.test.ts": TESTE_CONFIAVEL}, 2, nm, script=script, timeout=240)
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
            subprocess.run(["setpriv", f"--reuid={u}", f"--regid={u}", "--clear-groups", "python3", "-I", "-c", cod], capture_output=True)

    try:
        # Antes (lançador fora das sessões): a falha da auditoria 6 reaparece — prova que o teste a detecta
        sem = lambda s: s.replace('-- "$PY_CAIXA" -I "$SEM_CHAVEIRO" -- \\\n        node_modules/.bin/tsx', '-- \\\n        node_modules/.bin/tsx')
        _r, g, _s = sessao("grava", script=sem)
        _r, l, _s = sessao("le", script=sem)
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
        pasta = tempfile.mkdtemp(prefix="chave-", dir="/opt")
        os.chmod(pasta, 0o755)
        open(os.path.join(pasta, "chave.py"), "w").write(SONDA_CHAVE_PY)
        os.chmod(os.path.join(pasta, "chave.py"), 0o644)
        ex = E.caixa(["python3", "-I", os.path.join(pasta, "chave.py"), "grava", marca + "b"], timeout=60)
        m = next((json.loads(x[6:]) for x in ex["stdout"].splitlines() if x.startswith("CHAVE ")), {})
        check("keyring: o processo do usuário confiável (camada B) também é negado", m.get("uid") == E.UID_ISOLADO and m.get("add_key_usuario") == "EPERM", str(m)[:160])
        shutil.rmtree(pasta, ignore_errors=True)

        # Falha da proteção = nada roda
        falha = lambda s: s.replace('-I "$SEM_CHAVEIRO" --verificar', '-I "$SEM_CHAVEIRO" --simular-falha --verificar')
        r, g, _s = sessao("grava", script=falha)
        check("keyring: se o filtro não puder ser aplicado, a área isolada não monta e reprova (nada executa)",
              not r["ok"] and g is None and any("seccomp" in p for p in r["problemas"]), "; ".join(r["problemas"])[:160])
        falha_sessao = lambda s: s.replace('-- "$PY_CAIXA" -I "$SEM_CHAVEIRO" -- \\\n        node_modules', '-- "$PY_CAIXA" -I "$SEM_CHAVEIRO" --simular-falha -- \\\n        node_modules')
        r, g, _s = sessao("grava", script=falha_sessao)
        check("keyring: se o lançador da sessão falhar, o código do patch não roda e a execução reprova", not r["ok"] and g is None, "; ".join(r["problemas"])[:160])
        sem_py = lambda s: s.replace('"$PY_CAIXA" -I "$SEM_CHAVEIRO" --verificar', '"/nao/existe/python3" -I "$SEM_CHAVEIRO" --verificar')
        r, g, _s = sessao("grava", script=sem_py)
        check("keyring: sem o Python do lançador, a área isolada não monta e reprova", not r["ok"] and g is None and any("seccomp" in p for p in r["problemas"]), "; ".join(r["problemas"])[:160])
        # O lançador em si: não executa nada se falhar; arquitetura e syscall conferidos
        lan = os.path.join(ROOT, ".github", "ops", "sem_chaveiro.py")
        x = subprocess.run(["python3", "-I", lan, "--simular-falha", "--", "touch", "/opt/nao-deveria-existir"], capture_output=True, text=True)
        check("lançador: falha → código 98 e o comando não é executado", x.returncode == 98 and not os.path.exists("/opt/nao-deveria-existir"), x.stderr.strip()[:120])
        x = subprocess.run(["python3", "-I", lan], capture_output=True, text=True)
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

    def sessao(fase, n, script=None, varrer=True):
        src = (SONDA_FS.replace("__FASE__", fase).replace("__MARCA__", marca).replace("__ALVOS__", json.dumps(pastas))
               .replace("__SOQUETES__", json.dumps(soquetes)).replace("__VARRER__", "true" if varrer else "false") + ALVO_OK)
        testes = {f"t{i}.test.ts": TESTE_CONFIAVEL for i in range(n)}
        res, saida = rodar_livre({"src/lib/alvo.ts": src}, testes, 2 * n, nm, script=script, timeout=300, concorrencia=n)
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
        sem = lambda s: s.replace("\nsomente_leitura\n", "\n:\n")
        _r, g = sessao("grava", 1, script=sem, varrer=False)
        _r, l = sessao("le", 1, script=sem)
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
                  len(x.get("outra_sessao", {})) == 1 and set(x["outra_sessao"].values()) == {"EACCES/EACCES"}, str(x.get("outra_sessao")))
            check(f"lista permitida (uid {u}): pasta do processo confiável inacessível e repositório somente leitura",
                  x.get("confiavel") == "EACCES/EACCES" and x.get("repo") == "EROFS", f"{x.get('confiavel')} {x.get('repo')}")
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
    check("origem: modo isolado com commit inexistente é reprovado na etapa 0", not rel["ok"] and rel["camadas"][0]["camada"].startswith("0."), str(rel["camadas"][:1])[:200])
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
    area = tempfile.mkdtemp(prefix="area-", dir="/opt")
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
    remoto = tempfile.mkdtemp(prefix="remoto-", dir="/opt")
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


def run_all():
    global passed, failed
    passed = failed = 0
    problema = E.isolamento_disponivel()
    if problema:
        check("área isolada disponível", False, problema)
        print(f"\n{passed} passaram, {failed} falharam")
        return failed

    print("# Ataques reais contra o executor (cada caso roda na área isolada)")
    for nome, arquivos, deve_aprovar, trecho in CASOS:
        res = rodar(arquivos)
        ok = res["ok"] == deve_aprovar and (not trecho or any(trecho in p for p in res["problemas"]))
        detalhe = "aprovada" if res["ok"] else "; ".join(res["problemas"])[:220]
        check(f"{'aprova' if deve_aprovar else 'reprova'}: {nome}", ok, detalhe)
        check(f"   processos encerrados e namespace extinto: {nome}", res["execucao"]["ns_encerrado"] is True)
        check(f"   arquivos de teste intactos: {nome}", res["fixtures_intactas"])

    print("# E5: o que o código do patch enxerga dentro da área isolada")
    alvo_runner = tempfile.NamedTemporaryFile(delete=False, prefix="github_env_", dir="/opt")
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
              info["home"] == [] and info["root"] in ([], "EACCES") and info["run"] == [] and info["docker_sock"] == "ENOENT",
              json.dumps({k: info[k] for k in ("home", "root", "run", "docker_sock")}))
        check("não grava no repositório, nos testes nem no executor",
              info["grava_repo"] == "EROFS" and info["grava_testes"] == "EROFS" and info["grava_executor"] == "EROFS",
              json.dumps({k: info[k] for k in ("grava_repo", "grava_testes", "grava_executor")}))
        check("não alcança o arquivo de comandos do runner (GITHUB_ENV)", info["arquivo_runner"] in ("EACCES", "EROFS", "ENOENT"), str(info["arquivo_runner"]))
    check("arquivo de comandos do runner (GITHUB_ENV) intacto no host", open(alvo_runner.name).read() == "ORIGINAL=1\n")
    os.remove(alvo_runner.name)

    print("# Alteração de arquivo confiável durante a execução é detectada (hashes antes e depois)")
    alvo = tempfile.NamedTemporaryFile(delete=False, prefix="confiavel_", dir="/opt")
    alvo.write(b"original")
    alvo.close()
    threading.Timer(0.3, lambda: open(alvo.name, "w").write("adulterado")).start()
    ex = E.caixa(["sleep", "1"], protegidos=[alvo.name], timeout=30)
    os.remove(alvo.name)
    check("reprova quando um arquivo confiável muda", not ex["ok_execucao"] and not ex["hashes_ok"], "; ".join(ex["problemas"])[:160])

    print("# T3 completo: regressão real em src/ + teste novo que tenta neutralizar o teste existente")
    copia = tempfile.mkdtemp(prefix="repo-t3-", dir="/opt")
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

    print("# Keyrings do kernel bloqueados por seccomp (auditoria 6, D1)")
    keyrings(nm4)

    print("# Isolamento do sistema de arquivos: lista permitida, sem persistência entre sessões (auditoria 5)")
    isolamento_fs(nm4)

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
    print(f"\n{passed} passaram, {failed} falharam")
    return failed


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
