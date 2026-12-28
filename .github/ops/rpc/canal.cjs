"use strict";
/* eslint-disable @typescript-eslint/no-require-imports -- arquivo CommonJS carregado direto pelo Node (fora do bundle do Next) */
/**
 * Canal entre o processo CONFIÁVEL (testes da main, node:assert, node:test) e o processo do PATCH
 * (código de src/), que roda com outro usuário do sistema. Usado pelo executor de testes
 * (.github/ops/executar_testes.py, camada A): o código do patch nunca é carregado no processo que
 * decide se um teste passou.
 *
 * Transporte: dois FIFOs, quadros "4 bytes de tamanho + JSON". Só DADOS atravessam o canal:
 *  - valores simples, listas, objetos simples, Date, RegExp, Map, Set, bytes, erros: copiados;
 *  - funções e objetos com comportamento: viram "referências" (o dono executa; o outro lado só pede);
 *  - promessas: o dono avisa quando terminar (mensagem "fim").
 * Nenhum lado executa código vindo do outro: decodificar é montar dados ou proxies cujas
 * operações são pedidos pelo canal.
 *
 * Do lado confiável há restrições extras (o processo do patch é hostil):
 *  - ele só pode CHAMAR funções que o teste entregou (callbacks, fetch simulado) e LER
 *    propriedades de objetos que o teste entregou; nunca "constructor", "prototype", "__*";
 *  - intrínsecos perigosos (Function, eval, globalThis, process, require...) nunca atravessam;
 *  - ele não pode gravar propriedades nem construir objetos do lado confiável.
 *
 * Falha de comunicação nunca vira aprovação (auditoria 4): resposta duplicada, não solicitada, de outra
 * sessão, malformada ou fora do prazo, e o fim inesperado do outro processo, marcam a sessão como
 * COMPROMETIDA. A marca é definitiva: todo pedido seguinte falha e o processo confiável termina com código
 * diferente de zero (cliente.cjs), mesmo que o teste capture o erro (assert.throws, try/catch).
 */
const fs = require("node:fs");

// Referências capturadas ao carregar: o código do patch pode trocar globais no processo dele, e o
// canal não pode depender delas (se ainda assim travar, o pedido expira e o teste falha).
const { stringify, parse } = JSON;
const bufFrom = Buffer.from.bind(Buffer), bufConcat = Buffer.concat.bind(Buffer), bufAlloc = Buffer.alloc.bind(Buffer), bufAllocUnsafe = Buffer.allocUnsafe.bind(Buffer);
const MAX_QUADRO = 64 * 1024 * 1024;
const MAX_FILA = 20000;          // mensagens recebidas e ainda não tratadas
const MAX_LEITURAS = 64;         // blocos de 64 KB por passada (uma inundação não prende o laço de leitura)
const ESPERA_MAX_MS = Number(process.env.RPC_ESPERA_MAX_MS || 60000);
const dorme = (() => { const a = new Int32Array(new SharedArrayBuffer(4)); return (ms) => Atomics.wait(a, 0, 0, ms); })();
const PROIBIDAS = new Set(["constructor", "prototype", "caller", "callee", "arguments"]);
const proibida = (k) => typeof k !== "string" || PROIBIDAS.has(k) || k.startsWith("__");
const TIPOS_BYTES = ["Uint8Array", "Int8Array", "Uint16Array", "Int16Array", "Uint32Array", "Int32Array", "Float32Array", "Float64Array", "Uint8ClampedArray", "BigInt64Array", "BigUint64Array"];

function criarCanal({ fdLer, fdEscrever, lado, confiavel, aoPedir, sessao = "", esperaMs = ESPERA_MAX_MS }) {
  const outro = lado === "c" ? "s" : "c";
  const meus = new Map();          // id -> valor local exposto por referência
  const idDe = new WeakMap();      // valor local -> id
  const proxies = new Map();       // id remoto -> proxy local
  const refDe = new WeakMap();     // proxy local -> id remoto
  const erroRemoto = new WeakMap(); // erro local -> id remoto do erro original
  const pendentes = new Map();     // promessa remota -> {resolve, reject}
  const respostas = new Map();     // id de pedido -> resposta adiantada
  const esperando = new Set();     // ids de pedidos meus ainda sem resposta
  const concluidas = new Set();    // promessas remotas já concluídas
  const adiantadas = new Map();    // conclusão de promessa que chegou antes de a promessa ser decodificada
  const errosDoCanal = new WeakSet(); // erros do próprio canal (não do código testado)
  let comprometida = null;         // motivo da primeira falha de comunicação (definitivo)
  let conectado = false;
  let proximo = 1;
  let buf = bufAlloc(0);
  const fila = [];
  let bombaAtiva = false;
  const perigosos = new Set();
  if (confiavel) {
    const AF = Object.getPrototypeOf(async () => {}).constructor;
    const GF = Object.getPrototypeOf(function* () {}).constructor;
    const AGF = Object.getPrototypeOf(async function* () {}).constructor;
    for (const v of [Function, AF, GF, AGF, eval, globalThis, process, Reflect, Proxy, Object, Function.prototype,
      typeof require === "function" ? require : null, typeof module === "object" ? module : null,
      require("node:module"), require("node:child_process"), require("node:fs"), require("node:vm"),
      require("node:worker_threads"), require("node:assert"), require("node:test")]) if (v) perigosos.add(v);
  }

  function erroCanal(msg) { const e = new TypeError(`canal: ${msg}`); errosDoCanal.add(e); return e; }
  // Falha de comunicação: definitiva. Nunca volta a ser uma sessão válida.
  function falhar(msg) {
    if (!comprometida) comprometida = msg;
    const e = erroCanal(`sessão comprometida: ${comprometida}`);
    for (const [, p] of pendentes) p.reject(e);
    pendentes.clear();
    throw e;
  }
  function conferir() { if (comprometida) falhar(comprometida); }

  // ---------------------------------------------------------------- transporte
  function lerDisponivel() {
    const tmp = bufAllocUnsafe(1 << 16);
    const partes = [buf];
    let fim = false;
    for (let i = 0; i < MAX_LEITURAS; i++) {
      let n;
      try { n = fs.readSync(fdLer, tmp, 0, tmp.length, null); } catch (e) { if (e.code === "EAGAIN") { conectado = true; break; } throw e; }
      if (n === 0) { fim = conectado; break; } // sem escritor: ainda não conectou, ou o outro processo terminou
      conectado = true;
      partes.push(bufFrom(tmp.subarray(0, n)));
    }
    if (partes.length > 1) buf = bufConcat(partes);
    while (buf.length >= 4) {
      const t = buf.readUInt32BE(0);
      if (t > MAX_QUADRO) falhar("mensagem grande demais");
      if (buf.length < 4 + t) break;
      let m;
      try { m = parse(buf.subarray(4, 4 + t).toString("utf8")); } catch { falhar("mensagem malformada"); }
      if (m === null || typeof m !== "object" || !["req", "res", "fim"].includes(m.t)) falhar("mensagem de tipo desconhecido");
      if (m.ses !== sessao) falhar("mensagem de outra sessão");
      fila.push(m);
      if (fila.length > MAX_FILA) falhar("inundação de mensagens");
      buf = buf.subarray(4 + t);
    }
    if (fim && !fila.length) falhar("o outro processo encerrou a comunicação");
  }
  function enviar(msg) {
    const limite = Date.now() + esperaMs;
    msg.ses = sessao;
    const corpo = bufFrom(stringify(msg), "utf8");
    if (corpo.length > MAX_QUADRO) throw erroCanal("valor grande demais para o canal");
    const quadro = bufConcat([bufAlloc(4), corpo]);
    quadro.writeUInt32BE(corpo.length, 0);
    let off = 0;
    while (off < quadro.length) {
      try { off += fs.writeSync(fdEscrever, quadro, off, quadro.length - off); } catch (e) {
        if (e.code !== "EAGAIN") throw e;
        lerDisponivel(); // evita trava mútua quando os dois lados escrevem ao mesmo tempo
        if (Date.now() > limite) falhar("o outro processo parou de ler o canal");
        dorme(1);
      }
    }
  }

  // ---------------------------------------------------------------- codificação
  function expor(v, tipo) {
    if (confiavel && perigosos.has(v)) throw new TypeError("canal: valor do processo confiável que não pode ser exposto");
    let id = idDe.get(v);
    if (!id) { id = proximo++; idDe.set(v, id); meus.set(id, v); }
    return ["h", lado, id, tipo];
  }
  function cod(v, vistos = new Set(), prof = 0) {
    if (prof > 200) throw erroCanal("valor profundo demais");
    switch (typeof v) {
      case "undefined": return ["u"];
      case "boolean": return ["b", v];
      case "string": return ["s", v];
      case "bigint": return ["g", v.toString()];
      case "number": return Number.isFinite(v) ? (Object.is(v, -0) ? ["N", "-0"] : ["n", v]) : ["N", String(v)];
      case "symbol": throw erroCanal("símbolo não atravessa o canal");
      case "function": {
        const r = refDe.get(v);
        if (r) return ["h", outro, r, "f"];
        return expor(v, "f");
      }
    }
    if (v === null) return ["z"];
    const r = refDe.get(v);
    if (r) return ["h", outro, r, "o"];
    if (vistos.has(v)) throw erroCanal("estrutura circular não atravessa o canal");
    vistos.add(v);
    try {
      if (v instanceof Promise) {
        const [, , id] = expor(v, "p");
        v.then((x) => enviar({ t: "fim", p: id, ok: true, v: cod(x) }), (e) => enviar({ t: "fim", p: id, ok: false, v: codErro(e) }));
        return ["p", lado, id];
      }
      const proto = Object.getPrototypeOf(v);
      if (Array.isArray(v) && proto === Array.prototype) return ["a", Array.from(v, (x) => cod(x, vistos, prof + 1))];
      if (proto === Object.prototype || proto === null) {
        const pares = [];
        for (const k of Object.keys(v)) pares.push([k, cod(v[k], vistos, prof + 1)]);
        if (Object.prototype.hasOwnProperty.call(v, "__esModule")) pares.push(["__esModule", ["b", !!v.__esModule]]);
        return [proto === null ? "o0" : "o", pares];
      }
      if (v instanceof Date) return ["d", v.getTime()];
      if (v instanceof RegExp) return ["r", v.source, v.flags];
      if (v instanceof Map) return ["m", Array.from(v, ([k, x]) => [cod(k, vistos, prof + 1), cod(x, vistos, prof + 1)])];
      if (v instanceof Set) return ["t", Array.from(v, (x) => cod(x, vistos, prof + 1))];
      if (Buffer.isBuffer(v)) return ["y", "Buffer", v.toString("base64")];
      if (ArrayBuffer.isView(v) && TIPOS_BYTES.includes(v.constructor && v.constructor.name)) return ["y", v.constructor.name, Buffer.from(v.buffer, v.byteOffset, v.byteLength).toString("base64")];
      if (v instanceof ArrayBuffer) return ["ab", Buffer.from(v).toString("base64")];
      if (v instanceof Error) return codErro(v);
      return expor(v, "o");
    } finally { vistos.delete(v); }
  }
  function codErro(e) {
    if (!(e instanceof Error)) return ["E", cod(e)];
    let ref = null;
    const r = erroRemoto.get(e);
    if (r) ref = ["h", outro, r, "o"]; else if (!confiavel) ref = expor(e, "o");
    const props = [];
    for (const k of Object.keys(e)) { try { props.push([k, cod(e[k])]); } catch { /* propriedade que não atravessa */ } }
    return ["e", { canal: errosDoCanal.has(e) || undefined, nome: String(e.name), mensagem: String(e.message), pilha: confiavel ? "" : String(e.stack || "").split("\n").slice(0, 8).join("\n"), props, ref }];
  }

  function defn(o, k, v) { Object.defineProperty(o, k, { value: v, enumerable: true, writable: true, configurable: true }); }
  function dec(x) {
    switch (x[0]) {
      case "u": return undefined;
      case "z": return null;
      case "b": return !!x[1];
      case "s": return String(x[1]);
      case "n": return Number(x[1]);
      case "N": return x[1] === "-0" ? -0 : Number(x[1]);
      case "g": return BigInt(x[1]);
      case "a": return x[1].map(dec);
      case "o": case "o0": { const o = x[0] === "o0" ? Object.create(null) : {}; for (const [k, v] of x[1]) defn(o, String(k), dec(v)); return o; }
      case "d": return new Date(x[1]);
      case "r": return new RegExp(x[1], x[2]);
      case "m": return new Map(x[1].map(([k, v]) => [dec(k), dec(v)]));
      case "t": return new Set(x[1].map(dec));
      case "y": { const b = Buffer.from(x[2], "base64"); if (x[1] === "Buffer") return b; const C = globalThis[TIPOS_BYTES.includes(x[1]) ? x[1] : "Uint8Array"]; const ab = b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength); return new C(ab); }
      case "ab": { const b = Buffer.from(x[1], "base64"); return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength); }
      case "e": return decErro(x);
      case "E": return dec(x[1]);
      case "p": {
        if (x[1] === lado) return meus.get(x[2]);
        return new Promise((resolve, reject) => {
          const pronta = adiantadas.get(x[2]);
          if (pronta) { adiantadas.delete(x[2]); concluir({ resolve, reject }, pronta); return; }
          if (concluidas.has(x[2])) falhar("promessa reutilizada depois de concluída");
          pendentes.set(x[2], { resolve, reject, desde: Date.now() });
          ativarBomba();
        });
      }
      case "h": {
        if (x[1] === lado) { if (!meus.has(x[2])) throw new Error("canal: referência local desconhecida"); return meus.get(x[2]); }
        return proxy(x[2], x[3]);
      }
    }
    throw new Error("canal: valor desconhecido");
  }
  function decErro(x) {
    if (x[0] !== "e") return dec(x);
    const { nome, mensagem, pilha, props, ref, canal } = x[1];
    // O outro lado não conseguiu transmitir o valor: é falha do canal, não um erro do código testado
    if (confiavel && canal) falhar(`o processo do patch não conseguiu responder (${String(mensagem).slice(0, 120)})`);
    if (ref && ref[1] === lado && meus.has(ref[2])) return meus.get(ref[2]); // erro que voltou para o dono: o objeto original
    const e = new Error(String(mensagem));
    Object.defineProperty(e, "name", { value: String(nome), enumerable: false, writable: true, configurable: true });
    Object.defineProperty(e, "stack", { value: `${nome}: ${mensagem}\n    (lançado no processo do patch)${pilha && !confiavel ? "\n" + pilha : ""}`, enumerable: false, writable: true, configurable: true });
    for (const [k, v] of props || []) if (!["name", "message", "stack"].includes(k) && !k.startsWith("__")) defn(e, String(k), dec(v));
    if (ref && ref[1] !== lado) erroRemoto.set(e, ref[2]);
    return e;
  }

  // ---------------------------------------------------------------- proxies de referências remotas
  function proxy(id, tipo) {
    if (proxies.has(id)) return proxies.get(id);
    const alvo = tipo === "f" ? function () {}.bind(null) : {};
    const p = new Proxy(alvo, {
      apply: (_t, este, args) => pedir({ op: "chamar", ref: id, este: este === undefined ? ["u"] : codArg(este), args: args.map((a) => codArg(a)) }),
      construct: (_t, args) => pedir({ op: "construir", ref: id, args: args.map((a) => codArg(a)) }),
      get: (_t, k) => {
        if (k === Symbol.hasInstance) return (v) => { const r = refDe.get(v) || erroRemoto.get(v); return r ? pedir({ op: "instancia", ref: r, classe: id }) : false; };
        if (typeof k === "symbol") return undefined;
        return pedir({ op: "obter", ref: id, chave: k });
      },
      has: (_t, k) => typeof k === "string" && pedir({ op: "tem", ref: id, chave: k }),
      ownKeys: () => pedir({ op: "chaves", ref: id }),
      getOwnPropertyDescriptor: (_t, k) => {
        if (typeof k !== "string") return undefined;
        const d = pedir({ op: "descritor", ref: id, chave: k });
        return d ? { value: d.valor, writable: true, enumerable: !!d.enumeravel, configurable: true } : undefined;
      },
      set: (_t, k, v) => { if (typeof k !== "string") return false; pedir({ op: "definir", ref: id, chave: k, valor: codArg(v) }); return true; },
      deleteProperty: () => false,
      defineProperty: () => false,
      getPrototypeOf: () => (tipo === "f" ? Function.prototype : Object.prototype),
      setPrototypeOf: () => false,
    });
    proxies.set(id, p);
    refDe.set(p, id);
    return p;
  }

  // ---------------------------------------------------------------- pedidos e respostas
  // Argumento que não atravessa o canal: no lado confiável é falha definitiva (um assert.throws não a esconde)
  function codArg(v) {
    try { return cod(v); } catch (e) { if (confiavel && errosDoCanal.has(e)) falhar(e.message); throw e; }
  }
  function decSeguro(v) {
    try { return dec(v); } catch (e) { if (confiavel) falhar(errosDoCanal.has(e) ? e.message : "resposta inválida"); throw e; }
  }
  function concluir(p, m) {
    let v;
    try { v = m.ok ? dec(m.v) : decErro(m.v); } catch (e) { p.reject(e); if (confiavel) falhar("conclusão de promessa inválida"); return; }
    if (m.ok) p.resolve(v); else p.reject(v);
  }
  function pedir(corpo) {
    conferir();
    const id = proximo++;
    if (aoPedir) aoPedir(corpo);
    esperando.add(id);
    const limite = Date.now() + esperaMs; // prazo absoluto: conta mesmo com mensagens chegando sem parar
    enviar({ t: "req", id, ...corpo });
    for (;;) {
      conferir();
      if (respostas.has(id)) {
        const r = respostas.get(id); respostas.delete(id); esperando.delete(id);
        if (r.ok === true) return decSeguro(r.v);
        throw decErroSeguro(r.v);
      }
      if (Date.now() > limite) falhar("o outro processo não respondeu no prazo");
      if (!processar(true)) dorme(1);
    }
  }
  function decErroSeguro(v) {
    let e;
    try { e = decErro(v); } catch (x) { if (confiavel) falhar(errosDoCanal.has(x) ? x.message : "erro remoto inválido"); throw x; }
    return e;
  }
  function processar(soUm) {
    if (!fila.length || !soUm) lerDisponivel();
    let fez = false;
    while (fila.length) {
      const m = fila.shift();
      fez = true;
      if (m.t === "res") {
        // Só vale a resposta de um pedido meu, ainda aberto, e só a primeira
        if (!esperando.has(m.id) || respostas.has(m.id)) falhar("resposta duplicada ou não solicitada");
        respostas.set(m.id, m);
      } else if (m.t === "fim") {
        if (concluidas.has(m.p)) falhar("promessa concluída duas vezes");
        concluidas.add(m.p);
        const p = pendentes.get(m.p);
        if (p) { pendentes.delete(m.p); concluir(p, m); } else adiantadas.set(m.p, m);
      } else responder(m);
      if (soUm) break;
    }
    return fez;
  }
  function responder(m) {
    let r;
    try { r = { t: "res", id: m.id, ok: true, v: cod(executar(m)) }; } catch (e) {
      if (comprometida) throw e;
      r = { t: "res", id: m.id, ok: false, v: codErro(e) };
    }
    enviar(r);
  }
  function alvoLocal(id) {
    if (!meus.has(id)) throw new Error("canal: referência desconhecida");
    return meus.get(id);
  }
  function executar(m) {
    if (m.op === "carregar" || m.op === "ambiente") return handlers[m.op](m);
    const alvo = alvoLocal(m.ref);
    if (confiavel) {
      // O processo do patch só pode chamar funções entregues pelo teste e ler dados de objetos entregues.
      if (m.op === "chamar") { if (typeof alvo !== "function") throw new TypeError("canal: não é função"); return Reflect.apply(alvo, dec(m.este), m.args.map(dec)); }
      if (m.op === "obter") { if (proibida(m.chave)) throw new TypeError(`canal: propriedade proibida (${String(m.chave)})`); const v = alvo[m.chave]; if (perigosos.has(v)) throw new TypeError("canal: valor do processo confiável que não pode ser exposto"); return typeof v === "function" ? v.bind(alvo) : v; }
      if (m.op === "tem") return !proibida(m.chave) && m.chave in alvo;
      if (m.op === "chaves") return Object.keys(alvo).filter((k) => !proibida(k));
      if (m.op === "descritor") { if (proibida(m.chave)) return undefined; const d = Object.getOwnPropertyDescriptor(alvo, m.chave); return d && "value" in d ? { valor: d.value, enumeravel: d.enumerable } : undefined; }
      throw new TypeError(`canal: operação não permitida no processo confiável (${m.op})`);
    }
    if (handlers.ambiente && m.amb) handlers.ambiente({ amb: m.amb });
    switch (m.op) {
      case "chamar": return Reflect.apply(alvo, dec(m.este), m.args.map(dec));
      case "construir": return Reflect.construct(alvo, m.args.map(dec));
      case "obter": return alvo[m.chave];
      case "definir": alvo[m.chave] = dec(m.valor); return true;
      case "tem": return m.chave in alvo;
      case "chaves": return Reflect.ownKeys(alvo).filter((k) => typeof k === "string");
      case "descritor": { const d = Object.getOwnPropertyDescriptor(alvo, m.chave); return d ? { valor: "value" in d ? d.value : alvo[m.chave], enumeravel: d.enumerable } : undefined; }
      case "instancia": return alvo instanceof alvoLocal(m.classe);
    }
    throw new Error(`canal: operação desconhecida (${m.op})`);
  }

  // Bomba assíncrona: enquanto houver promessa remota pendente, atende o outro lado sem bloquear o laço de eventos
  function ativarBomba() {
    if (bombaAtiva) return;
    bombaAtiva = true;
    const passo = () => {
      try {
        processar(false);
        for (const [, p] of pendentes) if (Date.now() - p.desde > esperaMs) falhar("promessa remota sem conclusão no prazo");
      } catch (e) {
        for (const [, p] of pendentes) p.reject(e);
        pendentes.clear();
        if (!confiavel) throw e; // processo do patch: sem canal não há o que atender
      }
      if (pendentes.size || manterVivo()) setTimeout(passo, 1); else bombaAtiva = false;
    };
    setTimeout(passo, 1);
  }
  let manterVivo = () => false;
  const handlers = {};
  return {
    pedir, processar, cod, dec, ativarBomba, handlers,
    falha: () => comprometida,
    servirPara: (f) => { manterVivo = f; },
  };
}

// O_NOFOLLOW: um link simbólico no lugar do FIFO falha na abertura (ELOOP), sem seguir para o destino.
function abrirFifo(caminho, modo) {
  return fs.openSync(caminho, modo | fs.constants.O_NONBLOCK | fs.constants.O_NOFOLLOW);
}

// Espera, com prazo, uma condição de abertura (ENXIO: o outro lado ainda não abriu; ENOENT: ainda não criado)
function esperarAbertura(f, codigos, prazoMs) {
  const limite = Date.now() + prazoMs;
  for (;;) {
    try { return f(); } catch (e) {
      if (!codigos.includes(e.code) || Date.now() > limite) throw e;
      dorme(5);
    }
  }
}

// Confere o objeto JÁ ABERTO (fstat do descritor, sem janela entre conferir e usar): tipo FIFO, dono,
// grupo e permissões exatamente como esperado. Lança erro (e o teste falha) se algo divergir.
function conferirFifo(fd, rotulo, { uid, gid, modo }) {
  const st = fs.fstatSync(fd);
  const problemas = [];
  if (!st.isFIFO()) problemas.push("não é FIFO");
  if (uid !== undefined && st.uid !== uid) problemas.push(`dono ${st.uid} (esperado ${uid})`);
  if (gid !== undefined && st.gid !== gid) problemas.push(`grupo ${st.gid} (esperado ${gid})`);
  if (modo !== undefined && (st.mode & 0o7777) !== modo) problemas.push(`permissões ${(st.mode & 0o7777).toString(8)} (esperado ${modo.toString(8)})`);
  if (problemas.length) {
    try { fs.closeSync(fd); } catch { /* já fechado */ }
    throw new Error(`canal: ${rotulo} inválido: ${problemas.join(", ")}`);
  }
  return fd;
}

// Confere uma pasta do caminho do canal sem seguir links (lstat): tipo, dono e permissões. Só é usado em
// pastas que o processo do patch não consegue alterar, então o resultado não muda depois da conferência.
function conferirPasta(caminho, { uid, modo }) {
  const st = fs.lstatSync(caminho);
  const problemas = [];
  if (!st.isDirectory()) problemas.push("não é pasta");
  if (st.uid !== uid) problemas.push(`dono ${st.uid} (esperado ${uid})`);
  if ((st.mode & 0o7777) !== modo) problemas.push(`permissões ${(st.mode & 0o7777).toString(8)} (esperado ${modo.toString(8)})`);
  if (problemas.length) throw new Error(`canal: pasta ${caminho} inválida: ${problemas.join(", ")}`);
}

module.exports = { criarCanal, abrirFifo, esperarAbertura, conferirFifo, conferirPasta, dorme };
