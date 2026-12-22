"use strict";
/* eslint-disable @typescript-eslint/no-require-imports -- arquivo CommonJS carregado direto pelo Node (fora do bundle do Next) */
/**
 * Lado do PATCH do canal (canal.cjs): é aqui que o código de src/ executa, dentro da área isolada.
 *
 *   servidor.cjs sessao <pasta da sessão> <pid do processo confiável>
 *
 * Quem abre cada sessão é o PID 1 da área isolada (root, executar_testes.py), nunca um processo do patch:
 * um usuário do sistema por sessão, FIFOs que só esse usuário e o processo confiável abrem, e uma pasta
 * temporária só dele. Uma sessão não sinaliza, não lê e não responde no lugar de outra.
 *
 * Nada aqui é confiável para o veredito: o processo confiável trata tudo que vem daqui como dado.
 */
const fs = require("node:fs");
const path = require("node:path");
const { criarCanal, abrirFifo, esperarAbertura } = require("./canal.cjs");

const [modo, a1, a2] = process.argv.slice(2);
const REPO = process.env.RPC_REPO || process.cwd();
const SRC = path.join(REPO, "src");

if (modo === "sessao") {
  const fdLer = abrirFifo(path.join(a1, "c2s"), fs.constants.O_RDONLY);
  const fdEscrever = esperarAbertura(() => abrirFifo(path.join(a1, "s2c"), fs.constants.O_WRONLY), ["ENXIO"], 30000);
  const ENV0 = { ...process.env };
  const FETCH0 = globalThis.fetch;
  const canal = criarCanal({ fdLer, fdEscrever, lado: "s", confiavel: false, sessao: path.basename(a1) });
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
  process.stderr.write("uso: servidor.cjs sessao <sessao> <pid>\n");
  process.exit(2);
}
