"use strict";
/* eslint-disable @typescript-eslint/no-require-imports -- arquivo CommonJS carregado direto pelo Node (fora do bundle do Next) */
/**
 * Lado do PATCH do canal (canal.cjs). Roda com outro usuário do sistema (UID_PATCH), dentro da
 * área isolada, com o tsx carregado: é aqui que o código de src/ executa.
 *
 *   servidor.cjs fabrica <dir>   lê pedidos de sessão em <dir>/pedidos e abre um processo novo
 *                                por sessão (estado de módulos limpo para cada arquivo de teste);
 *   servidor.cjs sessao <s> <pid> atende uma sessão até o processo confiável <pid> terminar.
 *
 * Nada aqui é confiável para o veredito: o processo confiável trata tudo que vem daqui como dado.
 */
const fs = require("node:fs");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { criarCanal, abrirFifo } = require("./canal.cjs");

const [modo, a1, a2] = process.argv.slice(2);
const REPO = process.env.RPC_REPO || process.cwd();
const SRC = path.join(REPO, "src");

if (modo === "fabrica") {
  const dir = path.resolve(a1);
  const fd = fs.openSync(path.join(dir, "pedidos"), fs.constants.O_RDWR | fs.constants.O_NOFOLLOW);
  let resto = "";
  const tmp = Buffer.alloc(4096);
  for (;;) {
    const n = fs.readSync(fd, tmp, 0, tmp.length, null);
    resto += tmp.subarray(0, n).toString("utf8");
    let i;
    while ((i = resto.indexOf("\n")) >= 0) {
      const [sessao, pid] = resto.slice(0, i).split(" ");
      resto = resto.slice(i + 1);
      if (path.dirname(sessao) !== path.join(dir, "sessoes") || !/^s-[0-9a-f]{32}$/.test(path.basename(sessao)) || !/^\d+$/.test(pid || "")) continue;
      spawn(process.execPath, [...process.execArgv, __filename, "sessao", sessao, pid], { stdio: ["ignore", "ignore", "inherit"] });
    }
  }
} else if (modo === "sessao") {
  const fdLer = abrirFifo(path.join(a1, "c2s"), fs.constants.O_RDWR);
  const fdEscrever = abrirFifo(path.join(a1, "s2c"), fs.constants.O_WRONLY);
  const ENV0 = { ...process.env };
  const FETCH0 = globalThis.fetch;
  const canal = criarCanal({ fdLer, fdEscrever, lado: "s", confiavel: false });
  canal.handlers.ambiente = ({ amb }) => {
    if (!amb) return;
    for (const k of Object.keys(process.env)) if (!(k in ENV0) && !(k in amb.definir)) delete process.env[k];
    for (const [k, v] of Object.entries(ENV0)) if (!(k in amb.definir)) process.env[k] = v;
    for (const [k, v] of Object.entries(amb.definir)) process.env[k] = v;
    for (const k of amb.apagar) delete process.env[k];
    globalThis.fetch = amb.fetch ? canal.dec(amb.fetch) : FETCH0;
  };
  canal.handlers.carregar = (m) => {
    canal.handlers.ambiente(m);
    const alvo = path.resolve(SRC, m.caminho);
    if (!alvo.startsWith(SRC + path.sep)) throw new Error("servidor RPC: caminho fora de src/");
    return require(alvo);
  };
  let vivo = true;
  setInterval(() => { try { process.kill(Number(a2), 0); } catch (e) { if (e.code === "ESRCH") { vivo = false; process.exit(0); } } }, 500).unref();
  canal.servirPara(() => vivo);
  canal.ativarBomba();
} else {
  process.stderr.write("uso: servidor.cjs fabrica <dir> | sessao <sessao> <pid>\n");
  process.exit(2);
}
