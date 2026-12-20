"use strict";
/* eslint-disable @typescript-eslint/no-require-imports -- arquivo CommonJS carregado direto pelo Node (fora do bundle do Next) */
/**
 * Pré-carregado (--require) no processo CONFIÁVEL de cada arquivo de teste da camada A.
 *
 * Todo módulo cujo arquivo resolvido fica dentro de src/ (o código do patch) é trocado por uma
 * cópia remota: os exports vêm do processo do patch (outro usuário do sistema) e cada chamada vira
 * um pedido pelo canal (canal.cjs). Assim o código do patch nunca roda no processo onde estão
 * node:assert, node:test, o relatório e a contagem de testes — e não consegue trocá-los.
 *
 * Variáveis: RPC_DIR (pasta dos canais, criada pelo PID 1 da área isolada), RPC_SRC (pasta src/).
 */
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const Module = require("node:module");
const { execFileSync } = require("node:child_process");
const { criarCanal, abrirFifo, conferirFifo, conferirPasta } = require("./canal.cjs");

const DIR = process.env.RPC_DIR;
const SRC = process.env.RPC_SRC && fs.realpathSync(process.env.RPC_SRC);
if (!DIR || !SRC) throw new Error("cliente RPC: RPC_DIR e RPC_SRC são obrigatórios");
const NAO_REPASSAR = /^(PATH|HOME|TMPDIR|NODE_OPTIONS|NODE_TEST_CONTEXT|TSX_.*|RPC_.*|PWD|SHLVL|_)$/;
const ENV0 = { ...process.env };
const FETCH0 = globalThis.fetch;

function dentroDeSrc(f) {
  let real;
  try { real = fs.realpathSync(f); } catch { real = path.resolve(f); }
  return real === SRC || real.startsWith(SRC + path.sep);
}

let canal = null;
function abrir() {
  if (canal) return canal;
  // Estrutura criada pelo PID 1 da área isolada; nenhuma destas pastas é gravável pelo processo do patch
  // (UID 65533), então ele não remove, troca nem redireciona FIFOs. Conferida antes do primeiro uso.
  const UID = process.getuid();
  const GID_PATCH = Number(process.env.RPC_GID_PATCH);
  if (!Number.isInteger(GID_PATCH) || GID_PATCH === process.getgid()) throw new Error("cliente RPC: RPC_GID_PATCH inválido");
  conferirPasta(DIR, { uid: 0, modo: 0o711 });
  const SESSOES = path.join(DIR, "sessoes");
  conferirPasta(SESSOES, { uid: UID, modo: 0o711 });
  const sessao = path.join(SESSOES, "s-" + crypto.randomBytes(16).toString("hex"));
  fs.mkdirSync(sessao, { mode: 0o711 }); // falha se já existir (nunca reaproveita um nome)
  fs.chmodSync(sessao, 0o711);
  conferirPasta(sessao, { uid: UID, modo: 0o711 });
  // c2s: o processo do patch lê (abre para leitura e escrita); s2c: o processo do patch só escreve.
  // Os FIFOs são deste usuário, numa pasta deste usuário: o processo do patch só os abre pelo nome.
  execFileSync("mkfifo", ["-m", "0666", path.join(sessao, "c2s")]);
  execFileSync("mkfifo", ["-m", "0622", path.join(sessao, "s2c")]);
  const fdLer = conferirFifo(abrirFifo(path.join(sessao, "s2c"), fs.constants.O_RDWR), "s2c", { uid: UID, modo: 0o622 });
  const fdEscrever = conferirFifo(abrirFifo(path.join(sessao, "c2s"), fs.constants.O_RDWR), "c2s", { uid: UID, modo: 0o666 });
  // Pedidos: FIFO do usuário confiável; o processo do patch só o usa pelo grupo (não pode apagar nem trocar)
  const ped = conferirFifo(abrirFifo(path.join(DIR, "pedidos"), fs.constants.O_WRONLY), "pedidos", { uid: UID, gid: GID_PATCH, modo: 0o660 });
  fs.writeSync(ped, `${sessao} ${process.pid}\n`);
  fs.closeSync(ped);
  canal = criarCanal({
    fdLer, fdEscrever, lado: "c", confiavel: true,
    aoPedir: (corpo) => { corpo.amb = ambiente(); },
  });
  return canal;
}

// Variáveis de ambiente e fetch simulado que o teste trocou: repassados a cada pedido, para o código
// do patch enxergar o mesmo ambiente que enxergaria no mesmo processo
function ambiente() {
  const definir = {}, apagar = [];
  for (const [k, v] of Object.entries(process.env)) if (!NAO_REPASSAR.test(k) && ENV0[k] !== v) definir[k] = v;
  for (const k of Object.keys(ENV0)) if (!NAO_REPASSAR.test(k) && !(k in process.env)) apagar.push(k);
  const f = globalThis.fetch;
  return { definir, apagar, fetch: f && f !== FETCH0 ? canal.cod(f) : null };
}

const cache = new Map();
function moduloRemoto(arquivo) {
  const real = fs.realpathSync(arquivo);
  if (!cache.has(real)) cache.set(real, abrir().pedir({ op: "carregar", caminho: path.relative(SRC, real) }));
  return cache.get(real);
}

const original = Module._load;
Module._load = function (pedido, pai, principal) {
  if (typeof pedido === "string" && !pedido.startsWith("node:")) {
    let arquivo = null;
    try { arquivo = Module._resolveFilename(pedido, pai, principal); } catch { /* deixa o carregador original reportar */ }
    if (typeof arquivo === "string" && path.isAbsolute(arquivo) && dentroDeSrc(arquivo)) return moduloRemoto(arquivo);
  }
  return original.apply(this, arguments);
};

// import() de src/: o carregador ESM montaria os nomes lendo o código-fonte (que nunca vem para cá).
// Um módulo ESM sintético reexporta a cópia remota com os mesmos nomes (default = module.exports,
// como o Node faz com CommonJS). Só o carregamento é trocado; a resolução de caminhos fica com o tsx.
if (typeof Module.registerHooks === "function") {
  const CHAVE = Symbol.for("nexo.rpc.modulo");
  Object.defineProperty(globalThis, CHAVE, { value: moduloRemoto, enumerable: false, writable: false, configurable: false });
  Module.registerHooks({
    load(url, contexto, proximo) {
      if (typeof url === "string" && url.startsWith("file:")) {
        const arquivo = require("node:url").fileURLToPath(url);
        if (dentroDeSrc(arquivo)) {
          const m = moduloRemoto(arquivo);
          const nomes = Object.keys(m).filter((k) => k !== "default" && k !== "__esModule");
          const linhas = [`const m = globalThis[Symbol.for("nexo.rpc.modulo")](${JSON.stringify(arquivo)});`, "export default m;"];
          nomes.forEach((k, i) => linhas.push(`const v${i} = m[${JSON.stringify(k)}];`, `export { v${i} as ${JSON.stringify(k)} };`));
          return { format: "module", source: linhas.join("\n"), shortCircuit: true };
        }
      }
      return proximo(url, contexto);
    },
  });
}

// Defesa extra: se algum caminho escapar do _load, compilar um arquivo de src/ aqui é recusado
// (o tsx compila .ts por Module.prototype._compile neste projeto, que é CommonJS)
const compilar = Module.prototype._compile;
Module.prototype._compile = function (codigo, arquivo) {
  if (typeof arquivo === "string" && dentroDeSrc(arquivo)) throw new Error(`cliente RPC: código do patch não pode rodar no processo confiável (${arquivo})`);
  return compilar.apply(this, arguments);
};

// Conferência final: nenhum arquivo de src/ pode ter sido carregado neste processo
process.on("exit", () => {
  const vazou = Object.keys(require.cache).filter(dentroDeSrc);
  if (vazou.length) {
    process.stderr.write(`cliente RPC: código do patch carregado no processo confiável: ${vazou.join(", ")}\n`);
    process.exitCode = 97;
  }
});

module.exports = { moduloRemoto };
