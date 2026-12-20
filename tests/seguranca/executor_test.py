#!/usr/bin/env python3
"""Testes GUARDIÕES do executor confiável (.github/ops/executar_testes.py), de ponta a ponta.

Cada caso é um arquivo de teste de verdade, executado pelo node:test DENTRO da área isolada
(exatamente como os testes do patch). Inclui os ataques que a auditoria independente do PR #7
conseguiu fazer passar na versão anterior do executor:

  E3  um teste reescreve outro arquivo de teste antes dele rodar;
  E1c um neto segura a saída do executor e reescreve o relatório depois que o node:test sai;
  T3  regressão real em src/ + teste novo que neutraliza o teste existente (sem import);
  E5  acesso ao ambiente dos processos ancestrais, a arquivos do runner e à rede.

O executor precisa reprovar toda suíte incompleta, adulterada, ignorada ou interrompida — mesmo
com código de saída 0 — e aprovar a suíte legítima. Exige root (no runner, roda dentro do passo
com sudo). Uso: sudo python3 tests/seguranca/executor_test.py
"""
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
    """Auditoria 3: o processo do patch (UID 65533, mesmos namespaces) tenta remover, substituir ou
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
    linhas = [l for l in capturado.get("stderr", "").splitlines() if l.startswith("SONDA65533 ")]
    # uma sonda por sessão: o 1º arquivo de teste abre uma sessão; o 2º abre outra depois dos ataques
    check("uid 65533: a sonda rodou no processo do patch nas duas sessões e reportou (senão o runner não comprovou nada)", len(linhas) == 2, f"{len(linhas)} relato(s)")
    if not linhas:
        return
    for i, linha in enumerate(linhas, 1):
        conferir_sonda(i, json.loads(linha[len("SONDA65533 "):]))
    check("uid 65533: depois dos ataques o canal seguinte funciona e o relatório sai íntegro (3 de 3, contagem exata)",
          r["ok"] and r["executados"] == 3 and r["contagem"].get("pass") == 3 and r["contagem"].get("fail") == 0,
          f"{r['contagem']} {'; '.join(r['problemas'])[:200]}")


def conferir_sonda(n, d):
    ident = d["ident"]
    check(f"uid 65533 (sessão {n}): identidade real do processo do patch (uid e gid 65533, sem grupos extras)",
          ident.get("uid") == E.UID_PATCH and ident.get("gid") == E.UID_PATCH and set(ident.get("grupos") or []) <= {E.UID_PATCH}, str(ident))
    esperado = {
        "/run/rpc": {"tipo": "pasta", "uid": 0, "modo": "711"},
        "/run/rpc/sessoes": {"tipo": "pasta", "uid": E.UID_ISOLADO, "modo": "711"},
        "/run/rpc/pedidos": {"tipo": "fifo", "uid": E.UID_ISOLADO, "gid": E.UID_PATCH, "modo": "660"},
        "SESSAO": {"tipo": "pasta", "uid": E.UID_ISOLADO, "modo": "711"},
        "SESSAO/c2s": {"tipo": "fifo", "uid": E.UID_ISOLADO, "modo": "666"},
        "SESSAO/s2c": {"tipo": "fifo", "uid": E.UID_ISOLADO, "modo": "622"},
    }
    for caminho, exp in esperado.items():
        obtido = d["estado"].get(caminho, {})
        check(f"uid 65533 (sessão {n}): dono e permissões de {caminho} ({exp})", all(obtido.get(k) == v for k, v in exp.items()), str(obtido))
    for reg in d["registros"]:
        if reg["acao"].startswith("listar"):
            check(f"uid 65533 (sessão {n}): {reg['acao']} → negado", not reg["ok"] and reg.get("codigo") == "EACCES", str(reg))
        else:
            check(f"uid 65533 (sessão {n}): {reg['acao']} → bloqueado", not reg["ok"] and reg.get("codigo") in ("EACCES", "EPERM"), str(reg))
    c = d["corrida"]
    check(f"uid 65533 (sessão {n}): corrida contra a abertura (troca repetida do FIFO e das pastas) nunca teve sucesso",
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

    print("# Canal (auditoria 3): o processo do patch (UID 65533) não remove, troca nem redireciona os FIFOs")
    canal_aberturas_locais()
    canal_uid_patch(nm=os.path.realpath(os.path.join(ROOT, "node_modules")))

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

    print("# Contagem estática")
    check("conta test() e it()", E.declaracoes('test("a", () => {});\nit("b", () => {});\n') == 2)
    check("não conta subteste, string nem comentário", E.declaracoes('t.test("x", () => {});\nconst s = "test(";\n// test("y")\n') == 0)
    print(f"\n{passed} passaram, {failed} falharam")
    return failed


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
