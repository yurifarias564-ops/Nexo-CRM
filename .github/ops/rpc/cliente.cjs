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
 * O que este processo pode carregar é uma LISTA PERMITIDA (auditoria 4), não "tudo que não é src/":
 *   módulos nativos do Node (sempre os verdadeiros, sem passar pelo mapeamento de caminhos do projeto);
 *   testes confiáveis (tests/), dependências (node_modules/) e este canal (.github/ops/rpc/).
 * Arquivo de src/ → cópia remota. Qualquer outro caminho real (inclusive o destino de um link simbólico)
 * é recusado, e a recusa reprova o arquivo de teste mesmo que o erro seja capturado.
 *
 * Variáveis: RPC_DIR (pasta do canal, do root), RPC_SRC (pasta src/), RPC_UID_BASE e RPC_UID_MAX (faixa de
 * usuários das sessões do patch).
 */
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const Module = require("node:module");
const { criarCanal, abrirFifo, esperarAbertura, conferirFifo, conferirPasta } = require("./canal.cjs");

const DIR = process.env.RPC_DIR;
const SRC = process.env.RPC_SRC && fs.realpathSync(process.env.RPC_SRC);
if (!DIR || !SRC) throw new Error("cliente RPC: RPC_DIR e RPC_SRC são obrigatórios");
const NAO_REPASSAR = /^(PATH|HOME|TMPDIR|NODE_OPTIONS|NODE_TEST_CONTEXT|TSX_.*|RPC_.*|PWD|SHLVL|_)$/;
const ENV0 = { ...process.env };
const FETCH0 = globalThis.fetch;

const REPO = path.dirname(SRC);
const PERMITIDOS = ["tests", "node_modules", path.join(".github", "ops", "rpc")].map((d) => path.join(REPO, d));
const dentro = (f, pasta) => f === pasta || f.startsWith(pasta + path.sep);
const nativo = Module.isBuiltin;
const obterNativo = process.getBuiltinModule;
let recusa = null;

// Classifica pelo caminho pedido E pelo caminho real: os dois precisam concordar
function origem(arquivo) {
  const pedido = path.resolve(arquivo);
  let real;
  try { real = fs.realpathSync(pedido); } catch { real = pedido; }
  if (real === pedido) {
    if (dentro(real, SRC)) return "patch";
    if (PERMITIDOS.some((d) => dentro(real, d))) return "confiavel";
  } else if (PERMITIDOS.some((d) => dentro(real, d) && dentro(pedido, d)) && dentro(pedido, PERMITIDOS[1])) {
    return "confiavel"; // links internos de node_modules (.bin)
  }
  return "recusado";
}
function recusar(arquivo) {
  if (!recusa) recusa = `arquivo fora da lista permitida: ${path.relative(REPO, arquivo) || arquivo}`;
  throw new Error(`cliente RPC: o processo confiável não carrega ${recusa}`);
}

let canal = null;
function abrir() {
  if (canal) return canal;
  // Tudo aqui é criado pelo root (PID 1 da área isolada): nem o processo do patch nem este processo apagam,
  // trocam ou mudam permissões. Cada sessão tem usuário, FIFOs e pasta temporária próprios.
  const UID = process.getuid(), GID = process.getgid();
  const BASE = Number(process.env.RPC_UID_BASE), MAX = Number(process.env.RPC_UID_MAX);
  if (!Number.isInteger(BASE) || !Number.isInteger(MAX) || MAX <= BASE || (UID > BASE && UID <= MAX)) throw new Error("cliente RPC: faixa de usuários inválida");
  conferirPasta(DIR, { uid: 0, modo: 0o711 });
  const SESSOES = path.join(DIR, "sessoes");
  conferirPasta(SESSOES, { uid: 0, modo: 0o711 });
  const nome = "s-" + crypto.randomBytes(16).toString("hex");
  const sessao = path.join(SESSOES, nome);
  const ped = conferirFifo(abrirFifo(path.join(DIR, "pedidos"), fs.constants.O_WRONLY), "pedidos", { uid: 0, gid: GID, modo: 0o620 });
  fs.writeSync(ped, `${nome} ${process.pid}\n`);
  fs.closeSync(ped);
  // O root só publica a pasta (rename) quando ela e os FIFOs estão prontos
  esperarAbertura(() => fs.lstatSync(sessao), ["ENOENT"], 30000);
  conferirPasta(sessao, { uid: 0, modo: 0o711 });
  const fdLer = conferirFifo(abrirFifo(path.join(sessao, "s2c"), fs.constants.O_RDONLY), "s2c", { uid: UID, modo: 0o420 });
  const fdEscrever = conferirFifo(abrirFifo(path.join(sessao, "c2s"), fs.constants.O_RDWR), "c2s", { uid: UID, modo: 0o640 });
  const g = fs.fstatSync(fdLer).gid;
  if (g !== fs.fstatSync(fdEscrever).gid || g <= BASE || g > MAX) throw new Error("cliente RPC: FIFOs da sessão com grupo inesperado");
  canal = criarCanal({
    fdLer, fdEscrever, lado: "c", confiavel: true, sessao: nome,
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
  const real = path.resolve(arquivo);
  if (origem(real) !== "patch") recusar(real);
  if (!cache.has(real)) cache.set(real, abrir().pedir({ op: "carregar", caminho: path.relative(SRC, real) }));
  return cache.get(real);
}

const original = Module._load;
Module._load = function (pedido, pai, principal) {
  if (typeof pedido === "string") {
    // Módulos nativos: sempre os do Node. O tsconfig.json é do repositório testado e poderia mapear
    // "assert" ou "node:test" para um arquivo do patch.
    if (nativo(pedido)) return obterNativo(pedido);
    let arquivo = null;
    try { arquivo = Module._resolveFilename(pedido, pai, principal); } catch { /* deixa o carregador original reportar */ }
    if (typeof arquivo === "string" && path.isAbsolute(arquivo)) {
      const o = origem(arquivo);
      if (o === "patch") return moduloRemoto(arquivo);
      if (o !== "confiavel") recusar(arquivo);
    }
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
    resolve(especificador, contexto, proximo) {
      if (nativo(especificador)) return { url: especificador.startsWith("node:") ? especificador : `node:${especificador}`, format: "builtin", shortCircuit: true };
      return proximo(especificador, contexto);
    },
    load(url, contexto, proximo) {
      if (typeof url === "string" && url.startsWith("file:")) {
        const arquivo = require("node:url").fileURLToPath(url);
        const o = origem(arquivo);
        if (o === "recusado") recusar(arquivo);
        if (o === "patch") {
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

// Defesa extra: se algum caminho escapar do _load, compilar aqui um arquivo fora da lista é recusado
// (o tsx compila .ts por Module.prototype._compile neste projeto, que é CommonJS)
const compilar = Module.prototype._compile;
Module.prototype._compile = function (codigo, arquivo) {
  if (typeof arquivo === "string" && path.isAbsolute(arquivo) && origem(arquivo) !== "confiavel") recusar(arquivo);
  return compilar.apply(this, arguments);
};

// Conferência final, que o teste não consegue esconder capturando erros: nada fora da lista foi carregado,
// nada foi recusado e a sessão não foi comprometida. Senão, o processo termina com código diferente de zero
// e o node:test reprova o arquivo.
process.on("exit", () => {
  const vazou = Object.keys(require.cache).filter((f) => path.isAbsolute(f) && origem(f) !== "confiavel");
  const motivo = vazou.length ? `código fora da lista carregado no processo confiável: ${vazou.join(", ")}` : recusa || (canal && canal.falha() ? `sessão comprometida: ${canal.falha()}` : null);
  if (motivo) {
    process.stderr.write(`cliente RPC: ${motivo}\n`);
    process.exitCode = 97;
  }
});

module.exports = { moduloRemoto };
